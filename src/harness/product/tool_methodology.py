"""Executable tool follow-ups; shared by native and API through the same MCP."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import sqlite3

from harness.core import Result, StoreError
from harness.knowledge import KnowledgeError, knowledge_scope
from harness.compat.semantics import from_context


def _quality_criticality(authority, binding, name, value):
    """Use only exploitable KM criticality; never write the historical registry."""
    if name not in {'legacy.quality_score', 'legacy.quality_overview', 'legacy.audit_table'}:
        return value
    result = value if isinstance(value, Result) else Result(data=value)
    if not result.ok or not isinstance(result.data, dict):return result
    ctx = authority.context(binding['user_id'], binding['workspace_id'], binding['session_id'],
        binding.get('task_id', ''), 'model')
    if 'knowledge.consult' not in ctx.permissions:return result
    data = deepcopy(result.data)
    reports = (data.get('data') or {}).get('reports', [])
    if data.get('format') == 'connector_measurement':
        report = (data.get('measurements') or {}).get('quality')
        reports = [report] if isinstance(report, dict) else []
    service = authority.service(ctx.workspace_id)
    dependencies = list(data.get('knowledge_dependencies', []))
    from harness.data.sources import resource_id
    for report in reports:
        if not isinstance(report, dict) or not all(report.get(key) for key in ('db', 'schema', 'table')):continue
        resource = resource_id(report['db'], report['schema'], report['table'])
        selected, cursor = [], ''
        while True:
            page = service.list(kind='annotation', category='warning', purpose='exploit', source=report['db'],
                scope=resource, limit=200, cursor=cursor, context=ctx)
            with service._db(ctx) as db:
                import json
                for item in page['items']:
                    if item['scope'].get('resource') != resource:continue
                    version = service._version(db, item['version_id'])
                    provenance = json.loads(version['provenance_json'])
                    if not isinstance(provenance, dict) or provenance.get('origin') != 'legacy.quality_set_spof':continue
                    selected.append(item)
            cursor = page['next_cursor']
            if not cursor:break
        if selected:
            report['is_spof'] = True
            impacts = [report.get('spof_impact', ''), *(item['content'] for item in selected)]
            report['spof_impact'] = ' ; '.join(dict.fromkeys(value for value in impacts if value))
            note = '⚠ TABLE SPOF — ' + report['spof_impact']
            report['anomalies'] = list(dict.fromkeys([*report.get('anomalies', []), note]))
            dependencies.extend(item['dependency'] for item in selected)
    if dependencies:
        data['knowledge_dependencies'] = dependencies
    return replace(result, data=data)


def _annotation_actions(arguments, data):
    from harness.data.sources import parse_resource
    resource = data.get('resource') if isinstance(data,dict) else None
    if not resource and isinstance(data,dict) and isinstance(data.get('definition'),dict):
        resource=data['definition'].get('source')
    if isinstance(resource,str) and resource.startswith('data://'):
        source,namespace,table=parse_resource(resource)
    else:
        source=arguments.get('db') or arguments.get('source')
        namespace=arguments.get('schema') or arguments.get('schema_name')
        table=arguments.get('table') or arguments.get('table_name')
    if not all(isinstance(value,str) and value for value in (source,namespace,table)):
        return []
    return [{'name':'doc_lookup','arguments':{'db':source,'schema_name':namespace,'table_name':table,
        'for_proposal':True},'purpose':'compare_existing_knowledge','automatic':False}]


def _freshness(authority,binding,name,arguments,data,ctx):
    """Bound metadata provenance; unrestricted SQL conservatively covers its domain."""
    from harness.data.catalog_freshness import catalog_freshness,catalog_source_scope
    source_scope=catalog_source_scope(arguments,data,allowed_sources=ctx.sources)
    sources=set(source_scope['sources'])
    config=authority.config
    workspace=config.workspace(binding['workspace_id'])
    runtime=authority.bridge.runtime(workspace)
    scope='result_source_references';unknown_domain=False
    if name in ('legacy.execute_sql','legacy.execute_sql_batch','data.query'):
        from .sql_scope import connection_domain
        scope='connection_domain_conservative'
        requested=arguments.get('source' if name=='data.query' else 'db')
        source=runtime.data_service.sources.get(requested)
        domain=connection_domain(source) if source else None
        if domain is None:unknown_domain=True
        else:
            for alias,configured in runtime.data_service.sources.items():
                if alias in ctx.sources and connection_domain(configured)==domain:sources.add(alias)
    refresh=config.catalog_refresh
    policies=[item for item in refresh.policies if item.workspace_id==workspace.id]
    proof=catalog_freshness(runtime.data_service,sources=sources,policies=policies,
        maintenance_enabled=bool(refresh.interval_seconds))
    proof['source_scope']=scope
    proof['source_scope_complete']=source_scope['complete']
    if unknown_domain:
        proof.update(state='unknown',reason='sql_connection_domain_unconfirmed')
    if not source_scope['complete']:
        proof.update(state='unknown',reason='catalog_source_scope_truncated')
    return proof


def _enrich(authority, binding, name, arguments, value, execution_context):
    """No additional model endpoint, hidden business write or model evaluator."""
    semantic=from_context(name,execution_context)
    if semantic.role not in {'metadata','measurement','knowledge_read','proposal','artifact'}:
        return value
    result=value if isinstance(value,Result) else Result(data=value)
    if not result.ok:
        return result
    data=result.data
    measured='observation' in semantic.supports and semantic.role=='measurement'
    if semantic.observation_adapter=='sql' and semantic.role=='artifact' and isinstance(data,dict):
        import hashlib
        meta=data.get('meta') or {}
        measured=(data.get('format')=='file_result' and isinstance(arguments.get('sql'),str)
            and meta.get('statement_sha256')==hashlib.sha256(arguments['sql'].encode()).hexdigest())
    if semantic.observation_adapter in {'document','structured'}:
        from .analytical_contract import result_observation
        measured=result_observation(semantic,data).get('measured') is True
    if name=='data.investigate':
        measured=isinstance(data,dict) and isinstance(data.get('profile'),dict) and data['profile'].get('status')=='measured'
    from harness.core.observations import claim_availability
    availability = claim_availability(data)
    if availability is not None:
        measured = measured and availability['claims'].get('observation') is True
    if isinstance(data,dict) and data.get('executed') is False:
        measured=False
    methodology={'schema_version':1,'capability_semantics':semantic.describe(),'phase': 'proposal' if semantic.role=='proposal' else
        'knowledge_discovery' if semantic.role=='knowledge_read' else 'observation' if measured else 'metadata',
        'claims_supported':'reported_measurements_only' if measured else 'declared_or_recorded_context',
        'business_correctness_certified':False,'human_decisions_unchanged':True,'next_actions':[]}
    ctx=authority.context(binding['user_id'],binding['workspace_id'],binding['session_id'],
        binding.get('task_id',''),'model')
    request_policy=binding.get('methodology_intent') or {}
    can_propose=('knowledge.propose' in ctx.permissions and binding.get('role','main')=='main'
        and not binding.get('knowledge_proposals_forbidden_by_request')
        and request_policy.get('capitalization_forbidden') is not True)
    methodology['capitalization_permission']=can_propose
    if semantic.family=='data' and semantic.role in {'metadata','measurement'} and semantic.observation_adapter!='structured':
        methodology['catalog_freshness']=_freshness(authority,binding,name,arguments,data,ctx)
        if not measured and methodology['catalog_freshness']['state']!='verified':
            methodology['metadata_use']='historical_or_unconfirmed_context'
            methodology['claims_supported']='recorded_context_without_current_freshness_assurance'
    if semantic.role=='proposal':
        if isinstance(data,dict) and data.get('kind')=='capitalization_decision':
            methodology.update(phase='capitalization_decision',business_correctness_certified=False,
                requester_acceptance_required=False,steward_certification_required=False,
                human_decisions_unchanged=True,next_actions=[])
            return replace(result,methodology=methodology)
        if isinstance(data,dict) and data.get('outcome')=='comparison_required':
            actions=[]
            if can_propose and arguments.get('assistance_id'):
                from harness.knowledge.assistance import resolve
                from harness.knowledge.retention import role_only_equal
                service=authority.service(ctx.workspace_id)
                try:
                    with service._db(ctx) as db:prepared=resolve(service,db,arguments['assistance_id'],ctx)
                    for item in data.get('candidates',[]):
                        if role_only_equal(prepared['definition'],item.get('definition')):
                            actions.append({'name':name.removeprefix('legacy.'),'arguments':{
                                'assistance_id':arguments['assistance_id'],'retain_existing':{
                                    'id':item['id'],'version_id':item['version_id']}},
                                'requires_arguments':['retain_existing.reason'],'new_idempotency_key_required':True,
                                'purpose':'retain_existing_without_new_object','business_acceptance':False})
                except KnowledgeError:pass
            methodology.update(phase='comparison_required',comparison_enforced_by_server=True,
                requester_acceptance_required=False,next_actions=[*actions,{'name':name.removeprefix('legacy.'),
                    'arguments':{**arguments,'compared_versions':data['compared_versions']},
                    'requires_arguments':['novelty_reason'],'new_idempotency_key_required':True,
                    'purpose':'distinguish_from_current_candidates','business_acceptance':False}])
            return replace(result,methodology=methodology)
        methodology.update(phase='existing_knowledge' if isinstance(data,dict) and data.get('outcome')=='already_exists'
            else 'private_proposal',business_correctness_certified=False,
            requester_acceptance_required=True,steward_certification_required=True,
            comparison_enforced_by_server=True)
        return replace(result,methodology=methodology)
    if can_propose:
        methodology['proactive_proposals_allowed']=True
        methodology['new_user_request_required']=False
        methodology['capitalization']={'annotation':{'state':'reusable_conclusion_required',
            'proposal_tool':'doc_add','comparison_required':True},
            'relation':{'state':'complete_definition_and_controls_required','proposal_tool':'km_add'},
            'create_when':'established_reusable_finding','automatic_business_write':False}
        methodology['next_actions']=_annotation_actions(arguments,data)
    if name=='legacy.validate_join' and isinstance(data,dict):
        data=deepcopy(data)
        from harness.relations.analytical_use import analytical_disposition,is_counterevidence
        from .methodology_intent import classify_intent
        intent=request_policy or classify_intent(binding.get('current_user_request',''))
        disposition=analytical_disposition(data,intent)
        counterevidence=is_counterevidence(disposition)
        if counterevidence:
            data['analytical_disposition']=disposition
            methodology['analytical_disposition']=disposition
        observed_context=binding.get('methodology_relation_context')
        if callable(observed_context) and isinstance(data.get('definition'),dict):
            from .methodology_sql import predicate_key
            transformation_context=observed_context(predicate_key(data['definition']))
            if transformation_context is not None:
                if not isinstance(transformation_context,dict):
                    raise StoreError('methodology_context_invalid','Le périmètre du contrôle ne peut pas être vérifié.')
                # The resolver reads committed, actor-scoped runtime evidence.
                # Source state is already retained and integrity-bound by the
                # assistance service, including the complete population context.
                data['source_state']={**data.get('source_state',{}),
                    'transformation_context':deepcopy(transformation_context)}
        relation_follow_up={'eligible':False,'proposal_recommended_when_used_in_answer':False,
            'assistance_bound_to_validation':False,
            'independent_of_annotation':True,'eligibility_basis':'structural_validity',
            'legacy_status':data.get('status'),'coverage_status':data.get('coverage',{}).get('status'),
            'legacy_coverage_not_structure':data.get('structural_validity',{}).get('status')=='valid'
                and data.get('coverage',{}).get('status')=='partial',
            'decision':'agent_choice','skip_if':['not_reusable_or_not_used_in_answer','already_known','not_authorized']}
        methodology.update(measurement_status=data.get('status'),
            structural_status=data.get('structural_validity',{}).get('status'),
            coverage=data.get('coverage'),next_actions=data.get('methodology',{}).get('next_actions',[]))
        from .methodology_sql import GENERIC_SCOPE_DESCRIPTION
        unbound_population=(data.get('definition',{}).get('description')==GENERIC_SCOPE_DESCRIPTION
            and not data.get('source_state',{}).get('transformation_context'))
        if counterevidence:
            # A control can disprove row preservation without declaring an
            # entity grain. Completing that grain must not turn the negative
            # control into an automatically recommended KM relationship.
            actions=_annotation_actions(arguments,data) if can_propose else []
            from .methodology_observations import _tools
            available=_tools(authority.bridge.runtime(authority.config.workspace(binding['workspace_id'])))
            actions=[action for action in actions if action['name'] in available]
            data['capitalization']={'schema_version':1,'status':'analytically_ineligible' if can_propose else 'not_authorized',
                'catalogue_checked':False,'next_actions':[],'candidate':None,**relation_follow_up,
                'eligibility_basis':'current_analytical_disposition',
                'issue':{'code':'source_sum_row_multiplicity','measurement_preserved':True}}
            methodology['next_actions']=actions
            if isinstance(data.get('methodology'),dict):
                data['methodology']={**data['methodology'],'next_actions':actions}
        elif unbound_population:
            data['capitalization']={'schema_version':1,'status':'ineligible','catalogue_checked':False,
                'next_actions':[],'candidate':None,**relation_follow_up,
                'issue':{'code':'transformation_context_required','measurement_preserved':True}}
        elif can_propose and data.get('structural_validity',{}).get('status')=='valid' and data.get('error') is None:
            service=authority.service(binding['workspace_id'])
            with knowledge_scope(ctx):
                comparison=service.proposal_candidates(kind='relation',content=data['definition'],scope={},context=ctx)
                capitalization=dict(data.get('capitalization',{}),catalogue_checked=True,comparison=comparison)
                if comparison['exact'] and not ctx.verification_origin:
                    capitalization.update(status='already_known',next_actions=[],candidate=None)
                else:
                    from harness.knowledge.assistance import prepare
                    try:
                        offer=prepare(service,data,call_id=execution_context.call_id,context=ctx)
                    except KnowledgeError as error:
                        # Permission or identity changes remain blocking.
                        if error.code not in {'knowledge_assistance_context_invalid','knowledge_assistance_context_too_large'}:
                            raise
                        capitalization.update(status='assistance_unavailable',next_actions=[],candidate=None,
                            issue={'code':error.code,'measurement_preserved':True})
                    except sqlite3.Error:
                        capitalization.update(status='assistance_unavailable',next_actions=[],
                            issue={'code':'knowledge_assistance_unavailable','measurement_preserved':True})
                    else:
                        capitalization.update(status='prepared',assistance=offer,
                            next_actions=[offer['next_action']])
                capitalization.update(relation_follow_up)
                if capitalization.get('status')=='prepared':
                    capitalization.update(eligible=True,proposal_recommended_when_used_in_answer=True,
                        assistance_bound_to_validation=True)
                    if disposition.get('relation_proposal_required') is False:
                        capitalization['proposal_recommended_when_used_in_answer']=False
                data['capitalization']=capitalization
                methodology['capitalization']['relation']=capitalization
                methodology['next_actions']=capitalization.get('next_actions',[])
        elif not can_propose:
            data['capitalization']={'schema_version':1,'status':'not_authorized','catalogue_checked':False,
                                    'next_actions':[],'candidate':None,**relation_follow_up}
        else:
            data['capitalization']={**data.get('capitalization',{}),**relation_follow_up}
            if data.get('error') is not None:
                data['capitalization'].update(status='ineligible',candidate=None,next_actions=[])
        if can_propose:methodology['capitalization']['relation']=data['capitalization']
        return replace(result,data=data,methodology=methodology)
    return replace(result,methodology=methodology)


def enrich(authority,binding,name,arguments,value,execution_context):
    """Attach actionable, typed review; observation is journalled by the runtime."""
    value = _quality_criticality(authority, binding, name, value)
    result=_enrich(authority,binding,name,arguments,value,execution_context)
    semantic=from_context(name,execution_context)
    if semantic.role not in {'metadata','measurement','knowledge_read','proposal','artifact'}:return result
    if not isinstance(result,Result) or not result.ok:return result
    from .methodology_observations import build_review
    ctx=authority.context(binding['user_id'],binding['workspace_id'],binding['session_id'],
        binding.get('task_id',''),'model')
    methodology=dict(result.methodology or {})
    review=build_review(authority,binding,name,arguments,result,ctx,
        can_propose=methodology.get('capitalization_permission') is True,
        measured=methodology.get('phase')=='observation',phase=methodology.get('phase','metadata'),
        source_call_id=getattr(execution_context,'call_id',None))
    review['source_call_id']=getattr(execution_context,'call_id',None)
    review['runtime_run_id']=getattr(execution_context,'run_id',None)
    annotation = review.get('annotation_review', {})
    candidates = annotation.get('candidates', [])
    if not candidates and isinstance(annotation.get('candidate'), dict):candidates = [annotation['candidate']]
    from .methodology_annotations import prepared_annotation
    for candidate in candidates:
        candidate['measured_support_ref'].update(call_id=review['source_call_id'],run_id=review['runtime_run_id'])
        proposal = prepared_annotation(candidate, call_id=review['source_call_id'], run_id=review['runtime_run_id'])
        if proposal:candidate['proposal'] = proposal
    from .methodology_limits import bound_review,encoded_size
    from .methodology_observations import _tools
    runtime=authority.bridge.runtime(authority.config.workspace(binding['workspace_id']))
    maximum=getattr(runtime,'max_stored_result_bytes',getattr(runtime,'max_result_bytes',1_000_000))
    # The canonical review belongs to the retained receipt. Token projection
    # bounds its model delivery separately; an inline byte cap must not erase
    # the only complete operation before the orchestrator can inspect it.
    budget=max(0,maximum-encoded_size(result.to_dict())-4096)
    review=bound_review(review,budget,available=_tools(runtime))
    methodology['review']=review
    # A baseline already at the storage ceiling must keep its business data.
    # Compact only our generated methodology, with a visible deferred state.
    if encoded_size(replace(result,methodology=methodology).to_dict())>maximum:
        methodology={'schema_version':1,'phase':methodology.get('phase'),
            'capability_semantics':semantic.describe(),
            'review':bound_review(review,0,available=set())}
        if isinstance(result.data,dict) and isinstance(result.data.get('analytical_disposition'),dict):
            methodology['analytical_disposition']={key:value for key,value in
                result.data['analytical_disposition'].items() if key!='interpretation'}
    return replace(result,methodology=methodology)


def wrap(authority,binding,name,handler):
    def execute(arguments,context):
        value=handler(arguments,context)
        try:
            return enrich(authority,binding,name,arguments,value,context)
        except KnowledgeError as error:
            raise StoreError(error.code,str(error)) from None
    return execute
