"""Immutable technical offers from observed tools, distinct from business KM."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from uuid import uuid4

from .context import KnowledgeError


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def catalog_fingerprint(db, definition, *, source_resources=()):
    resources = []
    for identifier in sorted({definition['source'], definition['target'],*source_resources}):
        row = db.execute('SELECT id,source,namespace,name,columns_json,status FROM resources WHERE id=?',
                         (identifier,)).fetchone()
        if row is None or row['status'] != 'active':
            raise KnowledgeError('knowledge_assistance_schema_changed', 'Un objet du rapprochement est indisponible.', 409)
        resources.append(dict(row))
    return _hash(resources)


def transformation_sources(service,context,ctx):
    """Resolve every context dependency through the authorized catalogue port."""
    if context is None:return [],[]
    from harness.relations.models import resource
    if (not isinstance(context,dict) or type(context.get('schema_version')) is not int or context['schema_version']!=1
            or context.get('source_resolution_complete') is not True
            or not isinstance(context.get('source_resources'),list) or not context['source_resources']
            or len(context['source_resources'])>128 or service.resource_resolver is None):
        raise KnowledgeError('knowledge_assistance_context_invalid','Les dépendances du périmètre doivent être vérifiées.',409)
    resources,sources=set(),set()
    for identifier in context['source_resources']:
        try:
            resource(identifier)
            resolved=service.resource_resolver(identifier)
            row=resolved[3] if isinstance(resolved,tuple) else resolved
        except (ValueError,TypeError,KeyError):
            raise KnowledgeError('knowledge_assistance_context_invalid','Une dépendance du périmètre est indisponible.',409) from None
        if row.get('kind')!='dataset' or row.get('status')!='active' or not row.get('source'):
            raise KnowledgeError('knowledge_assistance_context_invalid','Une dépendance du périmètre est indisponible.',409)
        resources.add(identifier);sources.add(row['source'])
    if not sources<=ctx.sources:
        raise KnowledgeError('knowledge_source_denied','Le périmètre dépasse vos sources autorisées.',403)
    if sorted(sources)!=context.get('sources'):
        raise KnowledgeError('knowledge_assistance_context_invalid','Les sources du périmètre ne correspondent pas au catalogue.',409)
    return sorted(resources),sorted(sources)


def _normalization_state(service,resources):
    resolver=getattr(service,'temporal_normalization_resolver',None)
    if resolver is None:
        return None
    from harness.data.sources import temporal_timezone
    try:
        return {identifier:temporal_timezone(resolver(identifier)) for identifier in sorted(set(resources))}
    except (ValueError,TypeError,KeyError):
        raise KnowledgeError('knowledge_assistance_normalization_unavailable',
            'La normalisation temporelle des sources ne peut pas être vérifiée.',409) from None


def _check_normalization(service,resources,state,*,field='temporal_normalization'):
    current=_normalization_state(service,resources)
    if current is None:
        return
    measured=state.get(field)
    # An old unnormalized offer remains compatible only while every current
    # declaration is also absent. Adding a zone requires a new measurement.
    if measured is None and all(zone is None for zone in current.values()):
        return
    if measured!=current:
        raise KnowledgeError('knowledge_assistance_normalization_changed',
            'La normalisation temporelle a changé depuis la mesure ; réévaluez la relation.',409)


def prepare(service, report, *, call_id, context, ttl_seconds=900):
    """Prepare an exact observed definition. This never creates a KM object."""
    ctx = service._context(context)
    service._require(ctx, 'knowledge.propose', caller='model')
    if not call_id or not ctx.session_id or not ctx.task_id or not 1 <= ttl_seconds <= 900:
        raise KnowledgeError('knowledge_assistance_invalid', 'Le contrôle doit appartenir à une exécution authentifiée.')
    from harness.relations import validate_definition
    from harness.relations.models import definition_revision
    definition = validate_definition(report['definition'])
    if report.get('relation_revision') != definition_revision(definition):
        raise KnowledgeError('knowledge_assistance_integrity_failed', 'La définition et le contrôle ne correspondent pas.', 409)
    if report.get('structural_validity', {}).get('status') != 'valid':
        raise KnowledgeError('knowledge_assistance_incomplete', 'Complétez les contrôles structurels avant proposition.', 409)
    from harness.data.sources import parse_resource
    sources = sorted({parse_resource(definition[side])[0] for side in ('source', 'target')})
    transformation_context=report.get('source_state',{}).get('transformation_context')
    context_resources,context_sources=transformation_sources(service,transformation_context,ctx)
    sources=sorted(set(sources)|set(context_sources))
    if not set(sources) <= ctx.sources:
        raise KnowledgeError('knowledge_source_denied', 'Ce rapprochement dépasse vos sources autorisées.', 403)
    if ctx.shared and any(item.get('personal') for item in report.get('knowledge_dependencies', []) if isinstance(item, dict)):
        raise KnowledgeError('knowledge_assistance_private_dependency', 'Ce contrôle dépend de connaissances personnelles.', 403)
    evidence = {key: report[key] for key in ('relation_revision', 'schema_fingerprint', 'source_state',
        'measurements', 'coverage', 'structural_validity', 'aggregation_safety', 'violations',
        'incomplete_checks', 'limits', 'status', 'observed_cardinality', 'expected_cardinality',
        'scope', 'freshness') if key in report}
    evidence['business_approval'] = False
    measured_state = report.get('source_state')
    if not isinstance(measured_state, dict) or not measured_state.get('read_snapshot'):
        raise KnowledgeError('knowledge_assistance_unmeasured', 'Une observation source est nécessaire pour cette assistance.')
    if service.execution_domain_resolver is not None and any(
            service.execution_domain_resolver(definition[side]) != measured_state.get('execution_domain')
            for side in ('source','target')):
        raise KnowledgeError('knowledge_assistance_source_changed','La liaison source a changé depuis la mesure.',409)
    _check_normalization(service,[definition[side] for side in ('source','target')],measured_state)
    with service._db(ctx, write=True) as db:
        measured_fingerprint=measured_state.get('catalog_fingerprint')
        if not measured_fingerprint or catalog_fingerprint(db,definition)!=measured_fingerprint:
            raise KnowledgeError('knowledge_assistance_schema_changed','Le catalogue a changé depuis la mesure ; réévaluez la relation.',409)
        source_state = dict(measured_state)
        if context_resources:
            source_state['context_catalog_fingerprint']=catalog_fingerprint(db,definition,source_resources=context_resources)
            normalization=_normalization_state(service,context_resources)
            if normalization is not None:
                source_state['context_temporal_normalization']=normalization
            evidence['source_state']=source_state
            from .business_text import MAX_SUPPORT_BYTES
            if len(json.dumps(evidence,ensure_ascii=False,allow_nan=False).encode())>MAX_SUPPORT_BYTES:
                raise KnowledgeError('knowledge_assistance_context_too_large',
                    'Le périmètre complet reste dans les preuves ; aucune proposition tronquée n’est préparée.',409)
        payload_hash = _hash([definition, evidence, source_state, sources, ctx.session_id])
        existing = db.execute('''SELECT * FROM knowledge_assistance WHERE tenant_id=? AND workspace_id=?
            AND actor_id=? AND call_id=?''', (ctx.tenant_id, ctx.workspace_id, ctx.actor_id, call_id)).fetchone()
        if existing:
            if existing['payload_hash'] != payload_hash:
                raise KnowledgeError('knowledge_assistance_conflict', 'Ce contrôle a déjà une autre définition.', 409)
            identifier, expires = existing['id'], existing['expires_at']
        else:
            created = datetime.now(timezone.utc)
            expires = (created + timedelta(seconds=ttl_seconds)).isoformat()
            identifier = uuid4().hex
            db.execute('''INSERT INTO knowledge_assistance
                (id,tenant_id,workspace_id,actor_id,session_id,task_id,call_id,kind,definition_json,
                 validation_json,source_state_json,sources_json,payload_hash,created_at,expires_at)
                VALUES(?,?,?,?,?,?,?,'relation',?,?,?,?,?,?,?)''',
                (identifier, ctx.tenant_id, ctx.workspace_id, ctx.actor_id, ctx.session_id, ctx.task_id, call_id,
                 _canonical(definition), _canonical(evidence), _canonical(source_state), _canonical(sources),
                 payload_hash, created.isoformat(), expires))
    return {'schema_version': 1, 'assistance_id': identifier, 'expires_at': expires,
        'definition_revision': report['relation_revision'], 'business_acceptance': False,
        'next_action': {'name': 'km_add', 'arguments': {'assistance_id': identifier},
            'performed_by_tool': False, 'permission': 'knowledge.propose', 'human_review_required': True,
            'execution_policy':'proactive_proposal_if_useful','new_user_request_required':False}}


def resolve(service, db, identifier, ctx):
    if not isinstance(identifier, str) or not identifier or len(identifier) > 128:
        raise KnowledgeError('knowledge_assistance_invalid', 'Référence de contrôle invalide.')
    row = db.execute('''SELECT * FROM knowledge_assistance WHERE id=? AND tenant_id=? AND workspace_id=?
        AND actor_id=? AND session_id=?''',
        (identifier, ctx.tenant_id, ctx.workspace_id, ctx.actor_id, ctx.session_id)).fetchone()
    if row is None:
        raise KnowledgeError('knowledge_assistance_not_found', 'Ce contrôle préparé n’est pas accessible.', 404)
    if datetime.fromisoformat(row['expires_at']) <= datetime.now(timezone.utc):
        raise KnowledgeError('knowledge_assistance_expired', 'Le contrôle préparé a expiré ; réévaluez la relation.', 409)
    definition, validation, state, sources = (json.loads(row[key]) for key in
        ('definition_json', 'validation_json', 'source_state_json', 'sources_json'))
    if not set(sources) <= ctx.sources:
        raise KnowledgeError('knowledge_source_denied', 'Vos accès source ont changé.', 403)
    expected = _hash([definition, validation, state, sources, row['session_id']])
    if expected != row['payload_hash']:
        raise KnowledgeError('knowledge_assistance_integrity_failed', 'Le contrôle préparé ne peut pas être vérifié.', 409)
    if catalog_fingerprint(db, definition) != state.get('catalog_fingerprint'):
        raise KnowledgeError('knowledge_assistance_schema_changed', 'Le schéma a changé depuis le contrôle ; réévaluez la relation.', 409)
    context_resources,context_sources=transformation_sources(service,state.get('transformation_context'),ctx)
    if context_resources and (not set(context_sources)<=set(sources) or
            catalog_fingerprint(db,definition,source_resources=context_resources)!=state.get('context_catalog_fingerprint')):
        raise KnowledgeError('knowledge_assistance_schema_changed','Le périmètre a changé depuis le contrôle ; réévaluez la relation.',409)
    _check_normalization(service,[definition[side] for side in ('source','target')],state)
    if context_resources:
        _check_normalization(service,context_resources,state,field='context_temporal_normalization')
    if service.execution_domain_resolver is not None and any(
            service.execution_domain_resolver(definition[side]) != state.get('execution_domain')
            for side in ('source','target')):
        raise KnowledgeError('knowledge_assistance_source_changed','La liaison source a changé depuis la mesure.',409)
    return {'definition': definition, 'validation': validation, 'source_state': state,'sources':sources,
            'id': row['id'], 'original_call_id': row['call_id']}


def check_proposal(service, db, value, ctx):
    identifier = value['provenance'].get('_harness_assistance')
    if not identifier:
        return
    saved = resolve(service, db, identifier, ctx)
    if value['kind'] != 'relation' or value['content'] != saved['definition']:
        raise KnowledgeError('knowledge_assistance_definition_changed', 'Conservez la définition exacte du contrôle préparé.', 409)
