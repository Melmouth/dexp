"""Explicit offline KM adoption, with exact retained authorization receipts."""
from __future__ import annotations

import json
import re

from harness.core.store import digest
from harness.knowledge import KnowledgeContext,knowledge_scope
from .config import ProductConfig
from .runtime_bridge import RuntimeBridge
from .store import ProductError,ProductStore


def _annotation_scope(scope):
    from harness.data.sources import parse_resource
    # Historical acceptance receipts never carried population predicates.
    # They cannot attest a newly narrowed or widened data-scope annotation.
    if scope.get('scope')=='data':
        return None,None
    if scope.get('scope')=='schema':
        return ('schema',scope.get('source'),scope.get('namespace')),scope.get('source')
    if scope.get('scope')=='source':
        return ('source',scope.get('source')),scope.get('source')
    resource=scope.get('resource')
    try:source=parse_resource(resource)[0]
    except (ValueError,TypeError):return None,None
    return ('column' if scope.get('column') else 'table',resource,scope.get('column','')),source


def _retained_annotation(record,content,category,scope):
    retained,source=_annotation_scope(record.get('scope',{}))
    candidate,candidate_source=_annotation_scope(scope)
    return (record.get('kind')=='annotation' and record.get('content')==content
        and record.get('category')==category and retained is not None and retained==candidate
        and source==candidate_source and set(record.get('sources',[]))=={source})


def _acceptance_verifier(runtime,actor_map,receipts):
    def verify(record):
        entry=receipts.get(record['legacy_kind']+':'+record['legacy_id'])
        if entry is None:return None
        if (not isinstance(entry,dict) or set(entry)!={'call_id','actor_id'}
                or not isinstance(entry['call_id'],str) or not re.fullmatch(r'[a-f0-9]{32}',entry['call_id'])
                or not isinstance(entry['actor_id'],str) or not entry['actor_id']):
            raise ValueError('Invalid exact acceptance receipt reference')
        actor=entry['actor_id']
        mapped=(actor_map.get(record['legacy_kind']+':'+record['legacy_id']) or actor_map.get(actor))
        if not mapped:raise ValueError('The recorded requester requires an explicit identity mapping')
        with runtime.store._lock:
            call=runtime.store._connection.execute('SELECT * FROM calls WHERE id=?',(entry['call_id'],)).fetchone()
            grant=runtime.store._connection.execute('SELECT * FROM action_authorizations WHERE claimed_call_id=?',(entry['call_id'],)).fetchone()
        if call is None or grant is None:raise ValueError('The historical authorization receipt is missing')
        call,grant=dict(call),dict(grant)
        arguments=json.loads(call['arguments']);result=json.loads(call['result'] or '{}')
        if (call['status']!='completed' or result.get('ok') is not True
                or grant['actor_hash']!=digest(actor) or grant['approved_by_hash']!=digest(actor)
                or grant['capability']!=call['capability']
                or grant['mutation_class']!='knowledge'
                or grant['request_hash']!=digest({'capability':call['capability'],'arguments':arguments})
                or grant['claimed_at'] is None or not grant['created_at']<=grant['claimed_at']<grant['expires_at']
                or grant['revoked_at'] is not None and grant['revoked_at']<=grant['claimed_at']):
            raise ValueError('The recorded action was not exactly authorized by its requester')
        snapshots=record['snapshots'];matching=False
        for snapshot in snapshots:
            row=snapshot['row'];table=snapshot['table']
            if table=='data_annotations' and call['capability']=='legacy.doc_add':
                fields={'scope':'scope','db':'db','schema_name':'schema_name','table_name':'table_name',
                        'column_name':'column_name','category':'category','content':'content'}
                matching=all(arguments.get(arg,'')==row.get(field,'') for arg,field in fields.items())
                from harness.data.sources import resource_id
                scope={'scope':row['scope'],'source':row['db'],'namespace':row['schema_name']}
                if row['scope']!='schema':
                    scope['resource']=resource_id(row['db'],row['schema_name'],row['table_name'])
                    if row.get('column_name'):scope['column']=row['column_name']
                matching=matching and _retained_annotation(record,row['content'],row['category'],scope)
            elif table=='annotations' and call['capability']=='data.annotate':
                matching=(arguments.get('resource')==row['resource'] and arguments.get('kind','tip')==row['kind']
                          and arguments.get('text')==row['text'])
                matching=matching and _retained_annotation(record,row['text'],row['kind'],{'resource':row['resource']})
            elif table=='join_catalog' and call['capability']=='legacy.km_add' and not row.get('is_scd2'):
                fields=('source_db','source_schema','source_table','source_column','target_db','target_schema',
                        'target_table','target_column','cardinality')
                matching=all(arguments.get(field,'dwh' if field.endswith('_db') else '')==row.get(field,'') for field in fields)
                matching=matching and all(arguments.get(field,'')==row.get(field,'') for field in ('context','notes'))
                definition=record['content']
                from harness.relations import validate_definition
                simple=validate_definition({'schema_version':1,'name':definition['name'],
                    'source':definition['source'],'target':definition['target'],
                    'keys':[{'source':row['source_column'],'target':row['target_column']}],
                    'cardinality':row['cardinality'],'description':'\n'.join(str(row.get(field,'')) for field in ('context','notes') if row.get(field)),
                    'provenance':{'ref':'legacy.join:'+str(row['id']),'method':'declared'}})
                matching=matching and simple==definition
            elif call['capability']=='legacy.km_add' and 'definition' in arguments and record['complete']:
                from harness.relations import validate_definition
                matching=validate_definition(arguments['definition'])==record['content']
            if matching:break
        if not matching:raise ValueError('The receipt does not prove the retained content and complete scope')
        return {'actor_id':mapped,'original_hash':record['original_hash'],'receipt_id':call['id'],
            'authority':'runtime.action_authorizations','recorded_actor_id':actor,
            'receipt_sha256':digest({'call':call,'authorization':grant})}
    return verify


def migrate_knowledge(config_path,workspace_id,*,operator_id,idempotency_key='',quiescent=False,
                      source_map=None,actor_map=None,receipts=None,inventory_only=False,
                      include_observed_relations=False,connector_registry=None):
    if not operator_id or not inventory_only and (not quiescent or not idempotency_key):
        raise ProductError('maintenance_required','Arrêtez les writers et fournissez une clé de reprise explicite.',409)
    config=ProductConfig.load(config_path)
    settings=config.persistence.scoped(config.tenant_id) if config.persistence else None
    store=ProductStore(config.state,persistence=settings);bridge=RuntimeBridge(config,store,connector_registry=connector_registry)
    try:
        from .workspace_resolution import resolve_workspace
        workspace=resolve_workspace(config,store,workspace_id,connector_registry=bridge.connector_registry)
        if workspace is None:raise ProductError('workspace_not_found','Espace inconnu.',404)
        with store.read_db() as db:
            active=db.execute("SELECT 1 FROM tasks WHERE status IN ('queued','running','waiting','finalizing') LIMIT 1").fetchone()
        if active:raise ProductError('maintenance_required','Des traitements sont encore actifs.',409)
        runtime=bridge.runtime(workspace)
        context=KnowledgeContext(config.tenant_id,workspace.id,operator_id,frozenset(workspace.sources),
            frozenset({'knowledge.migrate'}),caller='operator')
        with knowledge_scope(context):
            service=runtime.data_service.knowledge
            if inventory_only:result=service.legacy_inventory(include_observed_relations=include_observed_relations,context=context)
            else:
                actor_map=actor_map or {}
                result=service.import_legacy(idempotency_key=idempotency_key,source_map=source_map or {},
                    actor_map=actor_map,proof_verifier=_acceptance_verifier(runtime,actor_map,receipts or {}),
                    include_observed_relations=include_observed_relations,context=context)
        return {'workspace_id':workspace.id,'result':result,'sources_contacted':False,'models_called':0,
                'steward_certifications_created':0}
    finally:bridge.close();store.close()
