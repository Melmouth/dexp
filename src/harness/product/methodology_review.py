"""Server-side completion review over authorized, committed MCP observations.

This controller never executes a business tool, grants permission, or accepts a
knowledge proposal. It returns precise missing work to the selected provider.
Native hooks and the browser are adapters, not separate sources of business rules.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from threading import RLock

from .methodology_intent import classify_intent
from .analytical_contract import candidate_asserts_empirical, period_matches, period_windows, result_observation, sql_periods
from harness.compat.semantics import names_with_role, resolve


REVIEW_POLICY_VERSION = 10
_PROPOSALS = frozenset(name.replace('.','_') for name in names_with_role('proposal'))


def _name(value):
    return value.removeprefix('legacy.').replace('.', '_')


def _digest(value):
    return hashlib.sha256(json.dumps(_jsonable(value), ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _jsonable(value):
    if isinstance(value,set):return sorted(value)
    if isinstance(value,dict):return {key:_jsonable(child) for key,child in value.items()}
    if isinstance(value,list):return [_jsonable(child) for child in value]
    return value


def _comparison_scope(arguments):
    return (arguments.get('db') or arguments.get('source'),
        arguments.get('schema_name') or arguments.get('schema'),arguments.get('table_name') or arguments.get('table'))


def _comparison_matches(scope,targets):
    from harness.data.sources import parse_resource
    for target in targets:
        try:coordinate=parse_resource(target)
        except ValueError:continue
        if scope==coordinate:return True
    return False


def _comparison_targets(arguments,targets):
    return _comparison_matches(_comparison_scope(arguments),targets)


def _catalogue_versions(record):
    """Compare observed source versions, without treating check times as versions."""
    freshness=(record.get('result',{}).get('methodology') or {}).get('catalog_freshness') or {}
    if freshness.get('state')!='verified' or freshness.get('source_scope_complete') is not True:return None
    sources=freshness.get('sources')
    if not isinstance(sources,list) or not sources:return None
    versions=[]
    for source in sources:
        if (not isinstance(source,dict) or source.get('state')!='verified'
                or not isinstance(source.get('source'),str) or not source['source']):return None
        observations=source.get('observations')
        if not isinstance(observations,list) or not observations:return None
        observed=[]
        for value in observations:
            if not isinstance(value,dict) or value.get('state')!='verified':return None
            version=tuple(value.get(key) for key in ('connector','snapshot_id','content_version'))
            if not all(isinstance(item,str) and item for item in version):return None
            observed.append(version)
        versions.append((source['source'],sorted(observed)))
    used=freshness.get('sources_used')
    if not isinstance(used,list) or any(not isinstance(source,str) for source in used):return None
    if set(used)!={source for source,_ in versions}:return None
    return sorted(versions)


def _compatibility_column_pair(record):
    args=record.get('arguments') or {}
    if record.get('name')!='legacy.validate_join' or 'definition' in args or 'relation_id' in args:return None
    from harness.data.sources import resource_id
    from harness.relations.models import validate_definition
    try:
        return validate_definition({'schema_version':1,'name':'Declared column relation',
            'source':resource_id(args.get('db','dwh'),args['source_schema'],args['source_table']),
            'target':resource_id(args.get('db','dwh'),args['target_schema'],args['target_table']),
            'keys':[{'source':args['source_column'],'target':args['target_column']}],
            'provenance':{'method':'declared','ref':'legacy.validate_join:column_pair'}})
    except (ValueError,TypeError,KeyError):return None


def _completed_column_pair(previous,current):
    """Retire only a measured compatibility precursor, never a different role.

    Both receipts are supplied by the current-authority runtime snapshot. Their
    public predicate IDs and original evidence stay intact. A new read snapshot
    has its own opaque ID; its stable source context and both directional row
    measurements must still match, in addition to the observed catalogue version.
    """
    old=previous.get('_validation_control');new=current.get('_validation_control')
    if (not old or not new or old['order']>=new['order'] or previous.get('_failed_control')
            or previous.get('_validated') or previous.get('_counterevidence')
            or not current.get('_validated') or current.get('_failed_control')):return False
    before,after=old['record'],new['record']
    submitted=_compatibility_column_pair(before)
    if (submitted is None or not isinstance((after.get('arguments') or {}).get('definition'),dict)
            or not old['measured'] or not new['measured']):return False
    first=before['result'].get('data');last=after['result'].get('data')
    if not isinstance(first,dict) or not isinstance(last,dict):return False
    from harness.relations.models import validate_definition
    from harness.relations.observations import predicate_key
    try:
        left=validate_definition(first.get('definition'));right=validate_definition(last.get('definition'))
    except (ValueError,TypeError,KeyError):return False
    if (left['provenance']!={'method':'declared','ref':'legacy.validate_join:column_pair'}
            or (left['source_role'],left['target_role'])!=('source','target')
            or left['source']==left['target'] or left['source_grain'] or left['target_grain']
            or left['cardinality']!='unknown' or len(left['keys'])!=1
            or left['conditions'] is not None or left['temporal'] is not None
            or not right['source_grain'] or not right['target_grain'] or right['cardinality']=='unknown'
            or previous.get('_predicate')!=predicate_key(left) or current.get('_predicate')!=predicate_key(right)
            or predicate_key(left)!=predicate_key({**right,'source_role':'source','target_role':'target'})):
        return False
    if (predicate_key(left)!=predicate_key(submitted)
            or first.get('status')!='incomplete' or first.get('violations')
            or last.get('status')!='valid' or last.get('violations') or last.get('incomplete_checks')
            or (last.get('structural_validity') or {}).get('status')!='valid'):
        return False
    incomplete=first.get('incomplete_checks')
    if (not isinstance(incomplete,list) or len(incomplete)!=2 or any(not isinstance(item,dict) for item in incomplete)
            or sorted((item.get('code',''),item.get('side','')) for item in incomplete)!=[
                ('grain_not_declared','source'),('grain_not_declared','target')]):return False
    for field in ('population_scope_ref','population_context','population_scope_unresolved',
            'population_status','unresolved_population_predicates'):
        if previous.get(field)!=current.get(field):return False
    if previous.get('population_scope_unresolved') or previous.get('population_status')=='unresolved':return False
    if not first.get('schema_fingerprint') or first['schema_fingerprint']!=last.get('schema_fingerprint'):return False
    if not first.get('scope') or first['scope']!=last.get('scope'):return False
    states=[value.get('source_state') for value in (first,last)]
    if any(not isinstance(state,dict) or not state.get('read_snapshot') or any(not state.get(key)
            for key in ('catalog_fingerprint','execution_domain','isolation','scope')) for state in states):return False
    if _digest({key:value for key,value in states[0].items() if key!='read_snapshot'})!=_digest({
            key:value for key,value in states[1].items() if key!='read_snapshot'}):return False
    versions=_catalogue_versions(before)
    if versions is None or versions!=_catalogue_versions(after):return False
    for side in ('source_matches','target_matches'):
        measured=(first.get('measurements') or {}).get(side)
        if (not isinstance(measured,dict) or not measured
                or _digest(measured)!=_digest((last.get('measurements') or {}).get(side))):return False
    return True


def _positive_global_claim(text):
    from .methodology_intent import normalized
    for sentence in re.split(r'[.!?\n]',normalized(text)):
        if re.search(r'\b(?:pas|non|incomplet\w*|reste\w*|sans)\b',sentence):continue
        if re.search(r'\b(?:je confirme|nous confirmons|les mesures confirment|les controles couvrent|'
                r'cette analyse couvre|nous avons verifie|nous avons mesure)\b',sentence) and re.search(
                r'\b(?:tout\w*|global\w*|complet\w*|entier\w*|integralite)\b.{0,45}\b(?:flux|population|etl|traitement)\b|'
                r'\b(?:flux|population|etl|traitement)\b.{0,45}\b(?:global\w*|complet\w*|entier\w*)\b',sentence):
            return True
    return False


def _statement_shape(record,statement):
    """Use the server's resolved statement shape, bound to the executed SQL."""
    if statement.get('resolution_complete') is not True:return None
    subjects={value for value in statement.get('subjects',()) if isinstance(value,str) and value.startswith('data://')}
    if not subjects:return None
    arguments=record.get('arguments') or {}
    queries=[arguments.get('sql')]
    if isinstance(arguments.get('queries'),list):
        queries.extend(item.get('sql') if isinstance(item,dict) else item for item in arguments['queries'])
    sql=next((query for query in queries if isinstance(query,str) and
        hashlib.sha256(query.encode()).hexdigest()==statement.get('statement_sha256')),None)
    if sql is None:return None
    column_aggregates=set();relational=type(statement.get('join_count')) is int and statement['join_count']>0
    filtered=statement.get('has_filter') is True;grouped=False
    try:
        from sqlglot import exp,parse
        for query in parse(sql):
            if query is None:continue
            relational=relational or any(True for _ in query.find_all(exp.Exists,exp.Except,exp.Intersect))
            filtered=filtered or any(True for _ in query.find_all(exp.Where,exp.Having,exp.Qualify))
            grouped=grouped or any(True for _ in query.find_all(exp.Group))
            for aggregate in query.find_all(exp.AggFunc):
                if any(True for _ in aggregate.find_all(exp.Column)):column_aggregates.add(aggregate.sql_name().lower())
    except Exception:
        # SQL is never re-executed or rewritten. An unrecognized expression
        # cannot manufacture aggregate evidence from a bare function name.
        pass
    aggregates={name for name in statement.get('aggregates',()) if isinstance(name,str)}
    return {'subjects':subjects,'aggregates':aggregates,'column_aggregates':column_aggregates&aggregates,
        'call_id':record.get('call_id'),'statement_sha256':statement.get('statement_sha256'),
        'evidence_ids':(record.get('result') or {}).get('evidence_ids',[]),
        'relational':bool(relational),'has_filter':bool(filtered),'has_null_test':statement.get('has_null_test') is True,
        'grouped':bool(grouped),'periods':sql_periods(sql)}


class MethodologyReview:
    """An event-backed progress guard; identical for native and API execution."""
    def __init__(self, store, binding, user_request):
        self.store, self.binding = store, binding
        from .verification_contract import VerificationContract
        contract = binding.get('_verification_contract')
        self.verification = contract if isinstance(contract, VerificationContract) else None
        if self.verification:
            user_request = self.verification.request
        self.user_request = user_request
        self.intent = self.verification.intent() if self.verification else classify_intent(user_request)
        from .methodology_intent import normalized
        self._request_words=set(re.findall(r'\b[a-z][a-z0-9_]*\b',normalized(user_request)))
        self._lock = RLock()
        self._last_pending = None
        self._last_progress = None
        self._decisions = 0
        self._selected_relations = set()
        self._selection_initialized=False
        self._limited_relational_opportunities=set()
        self._relational_investigation_scope=None
        self._investigation_plan=None
        # Only control state is restored here. Evidence is reread from the
        # runtime under current authority on every review.
        with store.read_db() as db:
            row = db.execute('''SELECT payload FROM events e WHERE session_id=? AND task_id=?
                AND type='internal.methodology.review' AND NOT EXISTS (
                    SELECT 1 FROM product_event_audiences a WHERE a.sequence=e.sequence AND a.actor_id<>?)
                ORDER BY sequence DESC LIMIT 1''',
                (binding['session_id'], binding['task_id'], binding['user_id'])).fetchone()
        if row:
            prior = json.loads(row['payload'])
            if type(prior.get('policy_version')) is int and prior['policy_version']==REVIEW_POLICY_VERSION:
                self._last_pending = prior.get('pending_fingerprint')
                self._last_progress = prior.get('progress_fingerprint')
                self._decisions = prior.get('reviews', 0)
                self._selected_relations = set(prior.get('selected_relations', []))
                self._selection_initialized=prior.get('selection_initialized') is True
                self._limited_relational_opportunities=set(prior.get('limited_relational_opportunities', []))
                plan=prior.get('investigation_plan')
                if (isinstance(plan,dict) and plan.get('schema_version')==1
                        and plan.get('request_sha256')==hashlib.sha256(user_request.encode()).hexdigest()):
                    self._investigation_plan=deepcopy(plan)
                scope=prior.get('relational_investigation_scope')
                if (isinstance(scope,dict) and scope.get('schema_version')==1
                        and scope.get('request_sha256')==hashlib.sha256(user_request.encode()).hexdigest()
                        and all(isinstance(scope.get(key),list) and all(isinstance(item,str)
                            for item in scope[key]) for key in ('resources','operations'))):
                    self._relational_investigation_scope=deepcopy(scope)

    def evaluate(self, records, *, permissions=(), available_tools=(), candidate='', preflight=False):
        """Return continue/complete/partial based on evidence, not assistant claims."""
        with self._lock:
            return self._evaluate(records, permissions, set(available_tools), candidate, preflight)

    def _evaluate(self, records, permissions, available, candidate, preflight=False):
        if not isinstance(records,list):
            raise ValueError('Authorized methodology observations must be a list')
        from harness.core.store import digest
        declarations=self.binding.get('methodology_capabilities') or {}
        if not isinstance(declarations,dict):raise ValueError('Capability semantics must come from the admitted catalogue')
        catalogue={name:resolve(name,declarations.get(name)) for name in available}
        from .file_subjects import (scope_for_binding, matched_targets, file_actions, scoped_prior_support,
            scope_fingerprint, matches_data_subject, published_destinations)
        file_scope=scope_for_binding(self.binding,self.user_request)
        if file_scope['requested']:
            self.intent['measurement_family']='document'
        family=self.intent.get('measurement_family','data')
        measure_tools={name for name,semantic in catalogue.items() if semantic.role=='measurement'
            and semantic.family==family and 'observation' in semantic.supports}
        if family=='document':
            measure_tools.update(name for name,semantic in catalogue.items() if semantic.role=='artifact'
                and semantic.family=='document' and 'observation' in semantic.supports)
        sql_read_tools={name for name,semantic in catalogue.items() if 'sql_expression' in semantic.supports}
        proposals_allowed=('knowledge.propose' in permissions and self.binding.get('role','main')=='main'
            and not self.intent['capitalization_forbidden'])
        from .methodology_reuse import is_prior_observation
        prior=[record for record in records if is_prior_observation(record)]
        records=[record for record in records if not is_prior_observation(record)]
        reuse=scoped_prior_support(prior,self.intent,_statement_shape,file_scope) if self.intent.get('reuse_requested') else None
        reused=bool(reuse and reuse['satisfied'])
        empirical=(self.intent['empirical_required'] or self.intent['kind']=='unknown' and candidate_asserts_empirical(candidate))
        if reused:empirical=False
        elif (self.intent.get('reuse_requested') and self.intent.get('reuse_requires_measurement')
                and reuse['available'] and self.intent.get('requested_claims')):
            empirical=True
        claims=set(self.intent.get('requested_claims',()))
        global_required=(empirical and self.intent.get('analysis_scope')=='transformation') or _positive_global_claim(candidate)
        focus=set();relations={};statements=[];measures=[];comparisons=set();destination_publications=set()
        file_relationship_limits=[]
        annotation_actions=[];annotation_offers=[];sql_relation_keys=set();facts=[]
        annotation_items=[];comparison_items=[]
        relation_proposals=[];retention_decisions=[];comparison_actions={}
        reader_records=[]
        frontier=[]

        def resources(values):
            return {value for value in values if isinstance(value,str) and value.startswith('data://')}

        def reference(record,path):
            identifier=record.get('call_id')
            if not isinstance(identifier,str) or not re.fullmatch('[a-f0-9]{32}',identifier):return None
            return {'name':'harness_read_result','arguments':{'result_id':identifier,'path':path,
                'view_sha256':digest(record['result'])},'purpose':'read_complete_required_action'}

        def action_copy(action,record,path):
            value=deepcopy(action)
            source=reference(record,path)
            if source:value['_source_reference']=source
            return value

        def endpoints(relation):
            definition=relation.get('definition')
            return resources(definition.get(side) for side in ('source','target')) if isinstance(definition,dict) else set()

        def scope_key(predicate,scope):
            return predicate+':scope:'+scope if isinstance(scope,str) and scope else predicate

        def merge(incoming,record,index,review,measured):
            name=_name(record['name']);result=record['result'];data=result.get('data')
            if incoming.get('origin')=='executed_model_query' and resolve(record['name'],(result.get('methodology') or {}).get('capability_semantics')).observation_adapter=='sql':
                return
            predicate=incoming.get('predicate_key') or incoming.get('id')
            if not isinstance(predicate,str):
                matches=[key for key,old in relations.items() if incoming.get('operation') is not None
                    and incoming.get('position') is not None and
                    (old.get('operation'),old.get('position'))==(incoming['operation'],incoming['position'])]
                predicate=('blocked:'+_digest([incoming.get('operation'),incoming.get('position')])
                    if incoming.get('status')=='blocked' else None)
                if not predicate:return
            else:matches=[]
            scope=incoming.get('population_scope_ref')
            if matches:keys=matches
            elif scope:
                keys=[scope_key(predicate,scope)]
                # An unscoped binary check is not a second, whole-population context.
                if predicate in relations and keys[0] not in relations:
                    relations[keys[0]]=relations.pop(predicate)
            else:
                keys=[key for key,value in relations.items() if value.get('_predicate')==predicate] or [predicate]
            for key in keys:
                previous=relations.get(key,{})
                value={**previous,**deepcopy(incoming),'_predicate':previous.get('_predicate',predicate)}
                if incoming.get('definition') is not None:
                    value['_definition_reference']=reference(record,f'/methodology/review/relations/{index}/definition')
                if incoming.get('completion_action') is not None:
                    value['_completion_reference']=reference(record,f'/methodology/review/relations/{index}/completion_action')
                value['_focus']=set(previous.get('_focus',())) | resources(review.get('focus_subjects',()))
                populations=review.get('population_scopes',{})
                population=populations.get(scope) if isinstance(populations,dict) else next(
                    (item for item in populations if isinstance(item,dict) and item.get('id')==scope),None)
                if isinstance(population,dict):value['population_context']=deepcopy(population)
                if name in {'km_add','data_relate','knowledge_propose'} and incoming.get('definition') is None:
                    value['definition']=previous.get('definition')
                if name=='validate_join':
                    from harness.relations.analytical_use import analytical_disposition,is_counterevidence
                    disposition=analytical_disposition(data,self.intent)
                    negative=is_counterevidence(disposition)
                    valid=(measured and incoming.get('status')=='validated' and
                        isinstance(data,dict) and bool(data.get('measurements')))
                    value['_validated']=valid and not negative
                    value['_failed_control']=False
                    value['_counterevidence']=negative
                    value['_proposal_optional']=disposition.get('relation_proposal_required') is False
                    value['_negative_observed']=negative and measured
                    value['_validation_control']={'record':record,'order':record_order,'measured':measured}
                    value['analytical_disposition']=disposition
                    value['status']='counterevidence' if negative else 'validated' if valid else 'unresolved'
                    value['next_actions']=[action_copy(action,record,
                        f'/methodology/review/relations/{index}/next_actions/{position}')
                        for position,action in enumerate(incoming.get('next_actions',())) if isinstance(action,dict)]
                    cap=data.get('capitalization',{}) if isinstance(data,dict) else {}
                    offer=cap.get('assistance',{}) if isinstance(cap,dict) else {}
                    proposed=offer.get('next_action')
                    if valid and not negative and cap.get('status')=='prepared' and cap.get('eligible') is True and isinstance(proposed,dict):
                        value['next_actions']=[action_copy(proposed,record,'/data/capitalization/assistance/next_action')]
                    if negative:value['next_actions']=[]
                    self._selected_relations.add(value['_predicate'])
                elif incoming.get('status') in {'blocked','unresolved'}:
                    value['_validated']=False
                elif previous.get('_failed_control') and incoming.get('status')=='observed':
                    # Metadata does not repair a concrete failed execution.
                    value.update(status='blocked',_validated=False,definition=previous.get('definition'),
                        limitations=previous.get('limitations',[]),next_actions=[])
                elif incoming.get('status')=='observed' and previous.get('_validated'):
                    # Re-reading the same predicate is not another data validation.
                    value['status']=previous.get('status','validated')
                    value['_validated']=True
                elif incoming.get('status')=='observed' and previous.get('_counterevidence'):
                    value['status']='counterevidence'
                else:value['_validated']=previous.get('_validated',False)
                if name!='validate_join' and not value.get('_failed_control'):
                    value['next_actions']=[action_copy(action,record,
                        f'/methodology/review/relations/{index}/next_actions/{position}')
                        for position,action in enumerate(incoming.get('next_actions',())) if isinstance(action,dict)]
                    if value.get('_validated') and incoming.get('status')=='observed':
                        # Preserve an exact prepared offer while metadata is reread.
                        value['next_actions']=previous.get('next_actions',value['next_actions'])
                    if value.get('_counterevidence'):value['next_actions']=[]
                semantic=resolve(record['name'],(result.get('methodology') or {}).get('capability_semantics'))
                if 'sql_expression' in semantic.supports:sql_relation_keys.add(value['_predicate'])
                if name in {'km_add','data_relate','knowledge_propose'}:
                    self._selected_relations.add(value['_predicate'])
                relations[key]=value

        for record_order,record in enumerate(records):
            if not isinstance(record,dict) or not isinstance(record.get('name'),str):continue
            name=_name(record['name']);result=record.get('result')
            if not isinstance(result,dict):continue
            if name=='harness_read_result':
                reader_records.append(record);continue
            review=(result.get('methodology') or {}).get('review') or {}
            if not isinstance(review,dict):review={}
            if result.get('ok') is not True or result.get('error'):
                # A failed newer check must not leave a previous green check in force.
                if name=='validate_join':
                    try:
                        from .methodology_sql import predicate_key
                        definition=(record.get('arguments') or {}).get('definition') or _compatibility_column_pair(record)
                        predicate=predicate_key(definition)
                    except (ValueError,TypeError,KeyError):predicate=None
                    for relation in relations.values():
                        if predicate and relation.get('_predicate')==predicate:
                            relation.update(status='blocked',_validated=False,next_actions=[],
                                _counterevidence=False,_negative_observed=False,
                                _failed_control=True,definition=deepcopy(definition),
                                limitations=[(result.get('error') or {}).get('code','relation_control_failed')])
                continue
            phase=(result.get('methodology') or {}).get('phase')
            semantic=resolve(record['name'],(result.get('methodology') or {}).get('capability_semantics'))
            data=result.get('data')
            if name in {'km_add','data_relate'} and semantic.role=='proposal' and isinstance(data,dict) and data.get('kind')=='capitalization_decision':
                validator=self.binding.get('methodology_retention_validator')
                if callable(validator):
                    from harness.knowledge import KnowledgeError
                    try:
                        checked=validator(data)
                        if checked.get('kind')=='capitalization_decision':retention_decisions.append((record,checked))
                    except KnowledgeError:pass
            if isinstance(data,dict) and data.get('outcome')=='comparison_required':
                assistance=(record.get('arguments') or {}).get('assistance_id')
                if assistance:
                    comparison_actions[assistance]=[action_copy(action,record,f'/methodology/next_actions/{index}')
                        for index,action in enumerate((result.get('methodology') or {}).get('next_actions',[]))
                        if isinstance(action,dict)]
            if family=='document':destination_publications.update(published_destinations(file_scope,record))
            if family=='document' and semantic.family=='document' and 'relation_effects' in semantic.supports:
                from .file_relations import relationship_limitations
                limits=relationship_limitations(file_scope,record,records)
                if limits:file_relationship_limits.append({'call_id':record.get('call_id'),'limitations':limits})
            if semantic.role=='proposal' and isinstance(data,dict) and data.get('kind')=='relation':
                relation_proposals.append(data)
            observed=phase=='observation' and not (isinstance(data,dict) and
                (data.get('executed') is False or data.get('error')))
            historical=result.get('cached') is True or result.get('replayed') is True
            applicability=review.get('applicability',{})
            reusable=(isinstance(applicability,dict) and all(applicability.get(axis) is True
                for axis in ('source','population','period','state','freshness')))
            if historical and not reusable:observed=False
            if name=='validate_join':observed=observed and isinstance(data,dict) and bool(data.get('measurements'))
            if semantic.role not in {'proposal','knowledge_read'}:
                focus.update(resources(review.get('focus_subjects',())))
            if 'observation' in semantic.supports and observed:
                actual=result_observation(semantic,data) if semantic.observation_adapter in {'structured','document'} else {}
                if semantic.observation_adapter in {'structured','document'} and not actual.get('measured'):
                    continue
                measures.append({'name':name,'subjects':resources(review.get('focus_subjects',())) |
                    resources(subject.get('resource') for subject in review.get('observed_subjects',()) if isinstance(subject,dict)) |
                    set(actual.get('subjects',())),
                    'semantics':semantic,'observation':actual,'review':review,'data':data,'arguments':record.get('arguments') or {},
                    'call_id':record.get('call_id'),'evidence_ids':result.get('evidence_ids',[]),
                    'file_target_keys':matched_targets(file_scope,record) if family=='document' else set(),
                    'file_relation_keys':matched_targets(file_scope,record,claim='relation_effects',records=records)
                        if family=='document' else set()})
            if semantic.observation_adapter=='sql' and observed:
                for statement in review.get('statement_observations',()):
                    if isinstance(statement,dict):
                        shaped=_statement_shape(record,statement)
                        if shaped:statements.append(shaped)
            if name in {'doc_lookup','doc_search','doc_search_batch'} and (record.get('arguments') or {}).get('for_proposal') is True:
                comparison_arguments=record.get('arguments') or {}
                if name=='doc_lookup' and not any(comparison_arguments.get(key) for key in
                        ('query','q','queries','column_name','category','scope')):
                    comparisons.add(_comparison_scope(comparison_arguments))
                if isinstance(data,dict):
                    comparison_items.extend(item for item in data.get('items',[]) if isinstance(item,dict))
                    if name=='doc_search_batch':
                        for part in data.get('results',[]):
                            if isinstance(part,dict) and isinstance(part.get('result'),dict):
                                comparison_items.extend(item for item in part['result'].get('items',[]) if isinstance(item,dict))
            annotation=review.get('annotation_review') or {}
            if isinstance(annotation,dict):
                if annotation.get('eligible') is True and observed:
                    capitalization=data.get('capitalization') if name=='validate_join' and isinstance(data,dict) else None
                    known=(capitalization.get('comparison') if isinstance(capitalization,dict)
                        and capitalization.get('status')=='already_known' and capitalization.get('catalogue_checked') is True else None)
                    candidates=annotation.get('candidates')
                    if isinstance(candidates,list) and candidates:
                        selected_facts=[(candidate,f'/methodology/review/annotation_review/candidates/{index}')
                            for index,candidate in enumerate(candidates) if isinstance(candidate,dict)]
                    else:selected_facts=[(annotation['candidate'],'/methodology/review/annotation_review/candidate')] if isinstance(annotation.get('candidate'),dict) else []
                    for candidate_fact,path in selected_facts:
                        facts.append({'candidate':deepcopy(candidate_fact),'known_comparison':deepcopy(known),
                            'reference':reference(record,path),'proposal':action_copy(candidate_fact['proposal'],record,path+'/proposal')
                                if isinstance(candidate_fact.get('proposal'),dict) else None})
                for index,action in enumerate(annotation.get('next_actions',())):
                    if not isinstance(action,dict):continue
                    copied=action_copy(action,record,f'/methodology/review/annotation_review/next_actions/{index}')
                    if action.get('name') in {'doc_add','data_annotate','knowledge_propose'}:
                        if annotation.get('eligible') is True and annotation.get('candidate') is not None:
                            annotation_offers.append(copied)
                    else:annotation_actions.append(copied)
            if name in {'doc_add','data_annotate','knowledge_propose','quality_set_spof'} and isinstance(data,dict) and data.get('id'):
                annotation_items.append(data)
            for index,relation in enumerate(review.get('relations',())):
                if isinstance(relation,dict):
                    if relation.get('status')=='blocked':frontier.extend(relation.get('limitations') or ['relation_not_representable'])
                    merge(relation,record,index,review,observed)
            for selected_key in review.get('relations_used',()):
                if isinstance(selected_key,str):self._selected_relations.add(selected_key)

        from harness.data.sources import parse_resource
        known_resources=set(focus)
        for relation in relations.values():known_resources.update(endpoints(relation))
        for statement in statements:known_resources.update(statement['subjects'])
        namespace_resources={}
        for resource in known_resources:
            try:namespace=parse_resource(resource)[1].casefold()
            except ValueError:continue
            namespace_resources.setdefault(namespace,set()).add(resource)
        requested_namespaces=set(namespace_resources)&self._request_words
        if requested_namespaces:
            requested_resources=set().union(*(namespace_resources[namespace] for namespace in requested_namespaces))
            focus=focus & requested_resources or requested_resources
        groups=[]
        for relation in relations.values():
            population=relation.get('population_context')
            if isinstance(population,dict):
                group=resources(population.get('source_resources',()))
                if group:groups.append((group,set(relation.get('_focus',()))))
        def relevant(found):
            if family=='document' and any((item.get('file_target_keys') or item.get('file_relation_keys'))
                    and found&item['subjects'] for item in measures):
                return True
            return bool(found) and (not focus or bool(found & focus) or any(
                group<=found and associated & focus for group,associated in groups))
        scoped=[statement for statement in statements if relevant(statement['subjects'])]
        # A diagram, a metadata candidate and an ad-hoc SQL join are not a
        # decision to verify/capitalize every relation of the surrounding ETL.
        self._selection_initialized=True
        selected={key:value for key,value in relations.items() if value['_predicate'] in self._selected_relations}
        superseded={}
        for key,value in selected.items():
            completions=[(other,control) for other,control in selected.items()
                if other!=key and _completed_column_pair(value,control)]
            if len(completions)==1:
                other,control=completions[0]
                superseded[key]={'completed_by':other,
                    'precursor_call_id':value['_validation_control']['record'].get('call_id'),
                    'completion_call_id':control['_validation_control']['record'].get('call_id'),
                    'basis':'measured_compatibility_column_pair_completed'}
        selected={key:value for key,value in selected.items() if key not in superseded}
        retained={}
        for key,relation in selected.items():
            control=relation.get('_validation_control') or {}
            record=control.get('record') or {}
            measured=(record.get('result') or {}).get('data') or {}
            if not relation.get('_validated'):continue
            for decision_record,decision in retention_decisions:
                if (decision.get('validation_call_id')==record.get('call_id')
                        and decision.get('definition_revision')==measured.get('relation_revision')
                        and decision.get('definition')==measured.get('definition')):
                    retained[key]={'decision_id':decision['decision_id'],'call_id':decision_record.get('call_id'),
                        'outcome':'retained_existing','retained':deepcopy(decision['retained']),
                        'differences':deepcopy(decision['differences']),'equivalence_established':False,
                        'business_acceptance':False,'exploitable':False}
            offer=(measured.get('capitalization') or {}).get('assistance') or {}
            if offer.get('assistance_id') in comparison_actions:
                relation['next_actions']=comparison_actions[offer['assistance_id']]
        pending=[];coverage={};period=self.intent.get('period_required') is True
        from .relational_opportunities import review_opportunities,investigation_scope
        if (self._relational_investigation_scope is None or not any(
                self._relational_investigation_scope.get(key) for key in ('resources','operations'))):
            self._relational_investigation_scope=investigation_scope(records,self.user_request)
        opportunities=review_opportunities(records,request=self.user_request,intent=self.intent,
            focus=focus,permissions=permissions,available=available,
            investigation=self._relational_investigation_scope,
            resolved={value['_predicate'] for value in relations.values()
                if value.get('_validated') or value.get('_negative_observed') or value.get('_failed_control')})
        opportunities=[item for item in opportunities
            if item.get('context_key') not in self._limited_relational_opportunities]
        expected_period=self.intent.get('analytical_contract',{}).get('period',{})
        windows=period_windows(expected_period)
        def period_eligible(observed):
            return not period or any(period_matches(window,observed) for window in windows)
        eligible_statements=[statement for statement in scoped if family=='data' and
            period_eligible(statement['periods'])]
        eligible_measures=[item for item in measures if item['semantics'].family==family and
            period_eligible(item.get('observation',{}).get('periods',[]))
            and (family!='document' or bool(item['file_target_keys'] or item['file_relation_keys']))]
        def supports_claim(item,claim):
            from harness.core.observations import claim_available
            if claim_available(item.get('data'),claim) is False:return False
            if claim=='observation':return True
            if claim=='freshness':return item.get('semantics') and claim in item['semantics'].supports
            if claim=='relation_effects' and item.get('semantics') and item['semantics'].family=='document':
                return bool(item.get('file_relation_keys')) and any(value.get('kind')=='relation_effects'
                    and value.get('complete') is True and value.get('full_input_processed') is True
                    for value in item.get('observation',{}).get('measures',()))
            if claim=='amount':
                return self.intent.get('amount_operation','sum') in item.get('column_aggregates',()) or any(
                    value.get('kind')=='amount' and value.get('operation')==self.intent.get('amount_operation','sum')
                    for value in item.get('observation',{}).get('measures',()))
            if claim=='count':
                grouped=self.intent.get('grouping_required') is True
                return ('count' in item.get('aggregates',()) and (not grouped or item.get('grouped'))) or (
                    not period and not grouped and item.get('name') in {'profile_table','data_profile'}) or any(
                    value.get('kind')=='count' and value.get('population_complete') is True
                    and (not grouped or value.get('grouped') is True)
                    for value in item.get('observation',{}).get('measures',()))
            return bool(item.get('relational') or item.get('semantics') and claim in item['semantics'].supports)
        def add(kind,key,message,actions=(),tools=(),reasons=()):
            usable=[deepcopy(action) for action in actions if action.get('name') in available]
            choices=sorted(set(tools)&available)
            pending.append({'kind':kind,'key':key,'message':message,'actions':usable,'available_tools':choices,
                'blocked':not usable and not choices,'reasons':list(reasons)})
        if (self.intent.get('reuse_requested') and not reused and not empirical
                and (file_scope['requested'] or candidate_asserts_empirical(candidate)
                    or candidate and self.intent.get('requested_claims'))):
            add('prior_evidence','prior_evidence',
                'Relire les preuves antérieures accessibles avant de reprendre leurs conclusions ; aucune mesure ne doit être rejouée pour une simple synthèse.',
                tools={'harness_read_result'},reasons=['prior_observations_unavailable'])
        for key,relation in selected.items():
            if relation.get('_counterevidence'):
                # An observed fan-out is a useful negative control. A repair
                # or KM offer must not be manufactured merely because it was
                # mentioned in the answer to a SUM question.
                continue
            if empirical and not relation.get('_validated'):
                definition=relation.get('definition')
                missing_grain=([side for side in ('source','target') if not definition.get(side+'_grain')]
                    if isinstance(definition,dict) and relation.get('status')!='blocked' else [])
                actions=[action for action in relation.get('next_actions',()) if action.get('name') in {
                    'validate_join','check_duplicates','profile_table','profile_column','check_cardinality','describe_schema'}
                    and not (missing_grain and action.get('name')=='validate_join' and not action.get('requires_arguments'))]
                reasons=relation.get('limitations') or ['relation_control_unavailable']
                add('grain_completion' if missing_grain else 'relation_check',key,
                    ('Établir les grains depuis les colonnes observées et les contrôles de doublons, puis reprendre '
                     'la définition complète ; ne pas relancer une validation avec un grain vide.' if missing_grain else
                     'Contrôler les conditions complètes de la relation utilisée.'),actions=actions,
                    tools={'check_duplicates','profile_table','describe_schema'} if missing_grain and relation.get('status')!='blocked' else (),
                    reasons=reasons)
                if missing_grain:
                    pending[-1].update(definition_reference=relation.get('_definition_reference'),
                        completion_action_reference=relation.get('_completion_reference'),
                        requires_arguments=['definition.'+side+'_grain' for side in missing_grain])
            if proposals_allowed and relation.get('_validated') and not relation.get('_proposal_optional') and relation.get('status')!='proposed' and key not in retained:
                offers=[action for action in relation.get('next_actions',()) if action.get('name') in {'km_add','data_relate'}]
                if offers:add('relation_proposal',key,'Conserver la proposition privée de relation préparée.',actions=offers)
        meaningful=bool(eligible_statements) or any(relevant(item['subjects']) and supports_claim(item,'observation')
            for item in eligible_measures) or any(
            (relation.get('_validated') or relation.get('_negative_observed') and not period)
            and relevant(endpoints(relation)) for relation in selected.values())
        usage=self.intent.get('measurement_family')=='usage'
        from .methodology_usage import usage_evidence
        usage_support=usage_evidence(records) if usage or self.intent.get('usage_requested') else {}
        if usage:meaningful=usage_support['observation']
        coverage['observation']=meaningful
        if 'freshness' in claims:
            coverage['freshness']=any(relevant(item['subjects']) and supports_claim(item,'freshness')
                for item in eligible_measures)
        if 'amount' in claims:
            operation=self.intent.get('amount_operation','sum')
            coverage['amount']=any(operation in statement['column_aggregates'] for statement in eligible_statements)
            coverage['amount']=coverage['amount'] or any(relevant(item['subjects']) and any(
                measure.get('kind')=='amount' and measure.get('operation')==operation
                for measure in item.get('observation',{}).get('measures',())) for item in eligible_measures)
        if 'count' in claims:
            grouped=self.intent.get('grouping_required') is True
            coverage['count']=any('count' in statement['aggregates'] and (not grouped or statement['grouped'])
                for statement in eligible_statements) or (not grouped and
                not period and any(item['name'] in {'profile_table','data_profile'} and relevant(item['subjects']) for item in measures))
            coverage['count']=coverage['count'] or any(relevant(item['subjects']) and any(
                measure.get('kind')=='count' and measure.get('population_complete') is True and (not grouped or measure.get('grouped') is True)
                for measure in item.get('observation',{}).get('measures',())) for item in eligible_measures)
        binary_ok=bool(selected) and all(value.get('_validated') or value.get('_negative_observed')
            and not period and relevant(endpoints(value)) for value in selected.values())
        if 'relation_effects' in claims:
            coverage['relation_effects']=binary_ok or any(statement['relational'] and
                (statement['aggregates'] or statement['has_null_test']) for statement in eligible_statements)
        populations={};unassessed_contexts=set()
        for key,relation in selected.items():
            if (relation.get('population_scope_unresolved') or relation.get('population_status')=='unresolved'
                    or relation.get('unresolved_population_predicates')):
                ref=relation.get('population_scope_ref') or key
                if global_required:populations[ref]=relation.get('population_context')
                else:unassessed_contexts.add(ref)
        if 'transformation_effects' in claims and not populations:
            coverage['transformation_effects']=any(statement['relational'] and
                (statement['aggregates'] or statement['has_null_test']) for statement in eligible_statements)
        if usage:
            coverage={key:usage_support.get(key,False) for key in coverage}
        window_coverage=[]
        if len(windows)>1:
            for window in windows:
                matched=[item for item in [*eligible_statements,*eligible_measures]
                    if relevant(item.get('subjects',set())) and period_matches(window,
                        item.get('periods',item.get('observation',{}).get('periods',[])))]
                window_coverage.append({'period':window,'coverage':{claim:any(supports_claim(item,claim)
                    for item in matched) for claim in coverage}})
            coverage={claim:covered and all(unit['coverage'][claim] for unit in window_coverage)
                for claim,covered in coverage.items()}
        file_coverage={}
        file_relationship_scope=None
        if family=='document' and empirical:
            inputs={target['key'] for target in file_scope['targets'] if target.get('role')!='destination'}
            if 'relation_effects' in coverage:
                file_relationship_scope={'status':'supported' if len(inputs) in {1,2} else 'unsupported',
                    'input_keys':sorted(inputs),'basis':'two_executed_sources_bound_to_current_requested_files',
                    'business_correctness_certified':False}
                if len(inputs) not in {1,2}:
                    add('file_scope','file_relationship_group',
                        'Préciser les deux entrées du rapprochement ; les fichiers destinataires ne sont pas des entrées supplémentaires.',
                        reasons=['file_relationship_group_ambiguous'])
            for target in file_scope['targets']:
                destination=target.get('role')=='destination'
                unit={}
                for claim in (['observation'] if destination else coverage):
                    matching=[item for item in eligible_measures if target['key'] in (
                        item['file_relation_keys'] if claim=='relation_effects' else
                        item['file_target_keys'] | item['file_relation_keys'] if claim=='observation' else item['file_target_keys'])]
                    unit[claim]=(destination and target['key'] in destination_publications) or (
                        bool(windows) and all(any(supports_claim(item,claim) and period_matches(
                            window,item['observation'].get('periods',[])) for item in matching) for window in windows)
                        if period and not destination else any(supports_claim(item,claim) for item in matching))
                    if claim=='relation_effects' and len(inputs) not in {1,2}:unit[claim]=False
                file_coverage[target['key']]=unit
            coverage={claim:file_scope['complete'] and bool(file_coverage) and all(
                unit.get(claim,True) for unit in file_coverage.values()) for claim in coverage}
            if file_relationship_scope and file_relationship_limits and not coverage.get('relation_effects'):
                file_relationship_scope.update(status='limited',observations=deepcopy(file_relationship_limits))
                add('file_scope','file_relationship_values',
                    'La valeur de certaines clés de jointure est indisponible dans le fichier observé ; '
                    'la lecture sans recalcul ne permet pas de conclure sur les effets du rapprochement.',
                    reasons=sorted({reason for item in file_relationship_limits for reason in item['limitations']}))
            meaningful=coverage.get('observation',False)
            if not file_scope['complete']:
                add('file_scope','requested_files',
                    'Identifier les fichiers demandés parmi les documents actuellement autorisés avant de conclure.',
                    reasons=['requested_file_identity_unresolved'])
        data_coverage={}
        mixed_statements=[]
        mixed_measures=[]
        data_subjects=file_scope.get('data_subjects',[])
        if data_subjects and empirical:
            mixed_statements=[item for item in scoped if period_eligible(item['periods']) and
                any(matches_data_subject(subject,item['subjects']) for subject in data_subjects)]
            mixed_measures=[item for item in measures if item['semantics'].family=='data' and
                period_eligible(item.get('observation',{}).get('periods',[])) and
                any(matches_data_subject(subject,item['subjects']) for subject in data_subjects)]
            for subject in data_subjects:
                matching=[item for item in [*mixed_statements,*mixed_measures] if matches_data_subject(subject,item['subjects'])]
                data_coverage[subject]={claim:bool(windows) and all(any(supports_claim(item,claim) and
                    period_matches(window,item.get('periods',item.get('observation',{}).get('periods',[])))
                    for item in matching) for window in windows) if period else any(
                    supports_claim(item,claim) for item in matching) for claim in coverage}
                if not all(data_coverage[subject].values()):
                    data_tools={name for name,semantic in catalogue.items() if semantic.family=='data'
                        and semantic.role=='measurement' and 'observation' in semantic.supports}
                    add('data_observation',subject,'Vérifier les mesures demandées sur la table '+subject+
                        ' avec une preuve distincte des fichiers.',tools=data_tools,
                        reasons=[] if data_tools else ['data_measurement_unavailable'])
            coverage={claim:covered and all(unit[claim] for unit in data_coverage.values())
                for claim,covered in coverage.items()}
            meaningful=coverage.get('observation',False)
        population_coverage={}
        for ref,population in populations.items():
            needed=resources(population.get('source_resources',())) if isinstance(population,dict) else set()
            complete=isinstance(population,dict) and population.get('source_resolution_complete') is True
            clauses=population.get('clauses',()) if isinstance(population,dict) else ()
            filtered=any(isinstance(clause,dict) and clause.get('kind') in {'where','having','qualify'} for clause in clauses)
            covered=complete and bool(needed) and any(needed<=statement['subjects'] and statement['relational']
                and (statement['aggregates'] or statement['has_null_test']) and
                (not filtered or statement['has_filter']) for statement in eligible_statements)
            population_coverage[ref]=covered
            if empirical and not covered:
                add('population_control',ref,'Vérifier les effets du flux sur la population : filtres, attribution et multiplication.',
                    tools={'execute_sql','execute_sql_batch','data_query'} if complete else (),
                    reasons=[] if complete else ['population_source_scope_unresolved'])
        files_covered=file_scope['complete'] and bool(file_coverage) and all(all(unit.values()) for unit in file_coverage.values())
        usage_unavailable=(usage and usage_support.get('resolved') and not period
            and {key for key,covered in coverage.items() if not covered}<=set(usage_support['unavailable_claims']))
        if empirical and not all(coverage.values()) and not usage_unavailable and (not data_subjects or not files_covered):
            missing=[key for key,covered in coverage.items() if not covered]
            tools=(measure_tools if family=='document' else
                {name for name in available if name.startswith('usage_')} if usage else
                {'execute_sql','execute_sql_batch','data_query'} if set(missing)&{'amount','relation_effects','transformation_effects'} or period
                else measure_tools)
            if set(missing)<={'relation_effects','transformation_effects','observation'} and any(
                    value.get('status') in {'blocked','unresolved'} and any(
                        marker in str(reason) for reason in value.get('limitations',())
                        for marker in ('unsupported','not_authorized','domains_differ','ambiguous_temporal_timezone')) for value in selected.values()):
                tools=()
            missing_files={key for key,unit in file_coverage.items()
                if not unit.get('observation') or unit.get('count') is False}
            actions=file_actions(file_scope,available,missing=missing_files) if family=='document' else ()
            if family=='document' and not missing_files and file_coverage:
                actions=[]
            if family=='document' and file_relationship_scope and file_relationship_scope['status'] in {'unsupported','limited'} and set(missing)<={'relation_effects'}:
                actions=[];tools=()
            elif family=='document' and file_relationship_limits:
                tools=set(tools)-{'file_join'}
            add('empirical','empirical','Vérifier sur les fichiers demandés les conclusions : '+', '.join(missing)+'.'
                if family=='document' else 'Vérifier sur les données les conclusions demandées : '+', '.join(missing)+'.',
                actions=actions,tools=tools if family!='document' or file_scope['complete'] else (),
                reasons=['empirical_control_unavailable_for_scope'] if not set(tools)&available else [])
        if self.intent.get('usage_mixed_with_data') and not usage_support.get('resolved'):
            add('usage_observation','usage_observation',
                'Consulter séparément les compteurs opérationnels autorisés ; ils ne remplacent pas les données métier.',
                tools={name for name,semantic in catalogue.items() if semantic.family=='usage' and semantic.role=='measurement'})
        # Review independent facts, not an entire table marked as already noted.
        reusable=bool(sql_relation_keys & self._selected_relations)
        targets=set().union(*(endpoints(value) for value in selected.values())) if selected else set()
        targets.update(focus)
        scoped_actions=[action for action in annotation_actions if _comparison_targets(action.get('arguments') or {},targets)]
        compared=any(_comparison_matches(scope,targets) for scope in comparisons)
        note_known=bool(annotation_items) if not facts else False
        if proposals_allowed and reusable and meaningful and not facts and not compared and scoped_actions:
            add('annotation_review','annotation_review','Comparer les connaissances du périmètre avant de capitaliser un apport durable.',
                actions=scoped_actions)
        if proposals_allowed and annotation_offers:
            add('annotation_proposal','annotation_proposal','Conserver uniquement la conclusion réutilisable préparée par le service.',
                actions=annotation_offers)
        fact_dispositions=[]
        if proposals_allowed:
            from .methodology_annotations import capitalized_relation_fact,catalogued_relation_fact,fact_identity,same_annotation
            unique_facts={fact_identity(fact['candidate']):fact for fact in facts}
            for identity,fact in unique_facts.items():
                candidate_fact=fact['candidate']
                if (capitalized_relation_fact(candidate_fact,relation_proposals)
                        or catalogued_relation_fact(candidate_fact,fact.get('known_comparison'))):
                    fact_dispositions.append({'fact_id':identity,'status':'existing_relation'})
                    continue
                if any(same_annotation(candidate_fact,item) for item in [*annotation_items,*comparison_items]):
                    fact_dispositions.append({'fact_id':identity,'status':'existing_annotation'})
                    continue
                fact_scope=candidate_fact.get('scope') or {}
                resource=fact_scope.get('resource')
                if not isinstance(resource,str):continue
                fact_targets={resource}
                fact_compared=any(_comparison_matches(scope,fact_targets) for scope in comparisons)
                lookups=[action for action in annotation_actions if _comparison_targets(action.get('arguments') or {},fact_targets)]
                if not lookups and 'doc_lookup' in available:
                    from harness.data.sources import parse_resource
                    try:source,namespace,table=parse_resource(resource)
                    except ValueError:pass
                    else:lookups=[{'name':'doc_lookup','arguments':{'db':source,
                        'schema_name':namespace,'table_name':table,'for_proposal':True},
                        'purpose':'compare_existing_annotations','source_reexecution_required':False}]
                if not fact_compared:
                    add('annotation_review',identity,'Comparer les connaissances pour le fait réutilisable établi.',actions=lookups)
                    fact_dispositions.append({'fact_id':identity,'status':'awaiting_comparison'})
                else:
                    proposal=fact.get('proposal')
                    actions=[proposal] if proposal and proposal.get('name') in available else []
                    add('annotation_proposal',identity,'Conserver la conclusion métier établie en proposition privée, '
                        'avec son périmètre exact et ses preuves séparées.',actions=actions,
                        tools={'doc_add','data_annotate','knowledge_propose'})
                    fact_dispositions.append({'fact_id':identity,'status':'prepared' if actions else 'requires_formulation'})
                pending[-1].update(scope=fact_scope,suggested_category=candidate_fact.get('suggested_category'),
                    candidate_reference=fact['reference'],fact_id=identity)
                if not fact['reference']:
                    pending[-1].update(blocked=True,available_tools=[],actions=[],reasons=['methodology_action_reference_unavailable'])
            if fact_dispositions:
                compared=all(item['status']!='awaiting_comparison' for item in fact_dispositions)
                note_known=all(item['status'] in {'existing_relation','existing_annotation'} for item in fact_dispositions)
        pending=list({(item['kind'],item['key']):item for item in pending}.values())
        for opportunity in opportunities:
            original=next((record for record in records if record.get('call_id')==opportunity.get('source_call_id')),None)
            actions=opportunity['next_actions']
            completion_reference=None
            if original:
                observed=((original.get('result',{}).get('methodology') or {}).get('review') or {}).get('relations',[])
                index=opportunity.get('relation_index')
                originals=observed[index].get('next_actions',[]) if type(index) is int and 0<=index<len(observed) else []
                if (type(index) is int and 0<=index<len(observed)
                        and isinstance(observed[index].get('completion_action'),dict)):
                    completion_reference=reference(original,f'/methodology/review/relations/{index}/completion_action')
                actions=[action_copy(action,original,
                    f'/methodology/review/relations/{index}/next_actions/{originals.index(action)}')
                    if action in originals else deepcopy(action) for action in actions]
            missing_grains=opportunity.get('feasibility',{}).get('missing_grains',[])
            add('grain_completion' if missing_grains else 'relational_exploration',opportunity['predicate_key'],
                'La question porte sur une relation observée : comparer les connaissances de ses deux endpoints '
                'exacts, puis mener un contrôle read-only utile si les droits et le contexte courant le permettent. '
                'Un grain déclaré ou connu reste une hypothèse à tester ; conserver tout le prédicat. '
                'Une mesure binaire ne certifie pas la population complète du flux. '
                'Si l’investigation est impossible ou n’apporte rien, garder cette limite sans inventer de preuve.',
                actions=actions)
            pending[-1].update(opportunity=deepcopy(opportunity),blocking_business=False)
            if missing_grains:
                pending[-1].update(
                    requires_arguments=['definition.'+side+'_grain' for side in missing_grains],
                    definition_reference=reference(original,
                        f'/methodology/review/relations/{opportunity["relation_index"]}/definition') if original else None,
                    completion_action_reference=completion_reference,
                    message='Le rapprochement ciblé nécessite une hypothèse explicite de grain pour chaque côté. '
                        'Lire les colonnes observées, compléter uniquement les grains de la définition fournie '
                        'puis la faire vérifier avec validate_join ; cet outil contrôle leur unicité, les valeurs '
                        'absentes et les effets du prédicat complet. Une hypothèse ne constitue pas une preuve. '
                        'Ne pas rédiger la synthèse avant ce contrôle ciblé ; si aucun grain ne peut être défendu, '
                        'conserver cette limite sans inventer de clé ni recommencer les lectures déjà réalisées.')
        if global_required and not empirical:
            add('scope_claim','global_scope','Les observations documentaires ne prouvent pas une couverture empirique globale.',
                reasons=['global_claim_not_supported_by_documentation'])
        elif global_required and not populations:
            add('population_scope','global_scope','Préciser le périmètre du flux global avant de conclure sur toute sa population.',
                tools=sql_read_tools,reasons=['global_population_scope_not_established'])
        if self.verification:
            verification_work = self.verification.pending(records, available)
            if verification_work:
                pending.append(verification_work)
        from .investigation_plan import partition_work,capitalization_state,build_plan
        def relation_still_required(item):
            found=endpoints(selected.get(item['key'],{}))
            return not any(found and found<=statement['subjects'] and statement['relational']
                and (statement['aggregates'] or statement['has_null_test']) for statement in eligible_statements)
        pending,advisory=partition_work(pending,
            capitalization_requested=self.intent.get('capitalization_requested',False),
            relation_required=relation_still_required)
        capitalization=capitalization_state(allowed=proposals_allowed,
            forbidden=self.intent['capitalization_forbidden'],compared=compared,known=note_known,
            work=[*pending,*advisory],records=records,attempts=self.binding.get('investigation_attempts',()))
        # Progresser means resolving an obligation, updating its actual semantic
        # definition, or reading its referenced contents, never unrelated RPCs.
        progress_state={'coverage':coverage,'period_coverage':window_coverage,'file_coverage':file_coverage,'data_coverage':data_coverage,
            'file_scope':file_scope,'populations':population_coverage,
            'relations':{key:{'status':value.get('status'),'validated':value.get('_validated'),
                'counterevidence':value.get('_counterevidence'),
                'definition':value.get('definition'),'context':value.get('population_scope_ref')} for key,value in selected.items()},
            'grain_controls':sorted({_digest([item['name'],_comparison_scope(item.get('arguments') or {}),
                (item.get('arguments') or {}).get('columns'),(item.get('arguments') or {}).get('column')])
                for item in measures if item['name'] in {'check_duplicates','check_cardinality','profile_table','profile_column'}
                and relevant(item['subjects'])}),
            'preparatory_shapes':sorted({_digest({key:statement[key] for key in
                ('subjects','aggregates','relational','has_filter','has_null_test')}) for statement in scoped})}
        if self.intent.get('capitalization_requested'):
            progress_state['capitalization']=capitalization
        relevant_reads=[]
        references=[action.get('_source_reference') for item in pending for action in item['actions']]
        for record in reader_records:
            result=record.get('result') or {};data=result.get('data') or {};arguments=record.get('arguments') or {}
            if result.get('ok') is not True or not isinstance(data,dict):continue
            for source in references:
                expected=(source or {}).get('arguments',{})
                path=arguments.get('path','')
                if expected.get('result_id')==arguments.get('result_id') and isinstance(path,str) and (
                        path==expected.get('path') or path.startswith(expected.get('path','')+'/')):
                    relevant_reads.append([expected['result_id'],path,arguments.get('offset',0),
                        data.get('returned'),data.get('complete'),data.get('view_sha256'),
                        sorted(set(arguments['fields'])) if isinstance(arguments.get('fields'),list) else None])
        progress_state['relevant_reads']=sorted({json.dumps(value,sort_keys=True) for value in relevant_reads})
        progress=_digest(_jsonable(progress_state))
        fingerprint=_digest([{'kind':item['kind'],'key':item['key']} for item in pending])
        no_progress=(not preflight and bool(pending) and self._last_pending==fingerprint
            and self._last_progress==progress)
        limited_opportunities=[]
        if no_progress:
            # Unchanged prose does not establish that an authorized control
            # was impossible or irrelevant. Stop boundedly with an explicit
            # unmeasured result, while preserving the documentary answer.
            limited_opportunities=[item['key'] for item in pending if item['kind']=='relational_exploration']
            for item in pending:
                if item['kind']=='relational_exploration':
                    item.update(message='Le contrôle relationnel pertinent reste non mesuré dans ce tour ; '
                        'les métadonnées et la proposition documentaire ne prouvent pas sa couverture ou sa multiplicité.',
                        blocked=True,actions=[],available_tools=[],reasons=['relational_investigation_not_completed'])
        actionable=any(not item['blocked'] for item in pending)
        decision='partial' if pending and (no_progress or not actionable) else 'continue' if pending else 'complete'
        blocking_business=any(item['blocking_business'] for item in pending)
        reasons=list(dict.fromkeys(reason for item in pending for reason in item['reasons']))
        if decision=='partial' and empirical and not meaningful:
            reasons=list(dict.fromkeys([*reasons,*frontier]))
        if decision=='partial':reasons.append('required_checks_not_completed')
        if file_scope['requested'] and callable(self.binding.get('methodology_file_scope_resolver')):
            # Permissions and output heads can change while evidence is being
            # reviewed. An old scope must not acquire a successful review event
            # after a concurrent publication or revocation has committed.
            if scope_for_binding(self.binding,self.user_request)!=file_scope:
                from harness.core import StoreError
                raise StoreError('file_scope_changed',
                    'Les documents ont changé pendant la revue. Relisez leur version actuelle avant de conclure.')
        if not preflight:
            self._last_pending,self._last_progress=fingerprint,progress
            self._decisions+=1
        state={'schema_version':1,'policy_version':REVIEW_POLICY_VERSION,'decision':decision,'reviews':self._decisions,
            'analytical_contract':deepcopy(self.intent.get('analytical_contract',{})),
            'reuse_of_prior_findings':reuse,
            'pending_fingerprint':self._last_pending,'progress_fingerprint':self._last_progress,
            'phase':'preflight' if preflight else 'finalization',
            'pending':[{'kind':item['kind'],'key':item['key']} for item in pending],
            'advisory':deepcopy(advisory),
            'capitalization':capitalization,
            'reasons':reasons,'empirical_required':empirical,
            'empirical_observed':meaningful and all(coverage.values()) and all(population_coverage.values()),
            'coverage':coverage,'period_coverage':window_coverage,'file_coverage':file_coverage,'data_coverage':data_coverage,
            'file_relationship_scope':file_relationship_scope,
            'file_scope':file_scope if file_scope['requested'] else None,
            'file_scope_fingerprint':scope_fingerprint(file_scope) if file_scope['requested'] else None,
            'population_coverage':population_coverage,'annotation_reviewed':compared,
            'annotation_proposed_or_known':note_known,'annotation_facts':fact_dispositions,
            'relation_proposed_or_known':any(value.get('status')=='proposed' for value in selected.values()),
            'selected_relations':sorted(self._selected_relations),'selection_initialized':True,
            'superseded_relation_controls':superseded,
            'relation_capitalization_decisions':retained,
            'relational_opportunities':deepcopy(opportunities),
            'relational_investigation_scope':deepcopy(self._relational_investigation_scope),
            'usage_evidence':usage_support,
            'relational_opportunities_unmeasured':limited_opportunities,
            'limited_relational_opportunities':sorted(self._limited_relational_opportunities),
            'analytical_dispositions':{key:deepcopy(value['analytical_disposition'])
                for key,value in selected.items() if value.get('analytical_disposition')},
            'analysis_scope':'transformation' if global_required else self.intent.get('analysis_scope','data'),
            'requested_namespaces':sorted(requested_namespaces),
            'scope_basis':'observed_namespace_mention' if requested_namespaces else 'authorized_tool_observations',
            'unassessed_transformation_contexts':sorted(unassessed_contexts),
            'source_frontier_limits':sorted(set(str(reason) for reason in frontier)),
            'blocking_business':blocking_business,
            'business_correctness_certified':False}
        state['coverage_support']={claim:[{'call_id':item.get('call_id'),
            'subjects':sorted(item.get('subjects',())),
            'statement_sha256':item.get('statement_sha256'),
            'evidence_ids':item.get('evidence_ids',[]),
            'periods':item.get('periods',item.get('observation',{}).get('periods',[])),
            'population_basis':'executed_statement' if item.get('statement_sha256') else 'verified_capability_observation'}
            for item in [*eligible_statements,*eligible_measures,*mixed_statements,*mixed_measures]
            if relevant(item.get('subjects',set())) and supports_claim(item,claim)][:128] if covered else [] for claim,covered in coverage.items()}
        instruction=''
        if decision=='continue':
            batch=[]
            for item in pending:
                delivered={key:deepcopy(value) for key,value in item.items() if key not in {'actions','opportunity'}}
                if item.get('opportunity'):
                    opportunity=item['opportunity']
                    delivered['opportunity']={key:deepcopy(opportunity[key]) for key in
                        ('stage','definition_ref','source_call_id') if key in opportunity}
                    delivered['message']=('Comparer les deux endpoints exacts avec l’action fournie, puis contrôler '
                        'la relation complète en lecture seule sous les droits actuels. Les grains manquants restent '
                        'des hypothèses à tester ; relire la définition originale sans simplifier ses conditions. '
                        'Une limite technique doit venir des reçus, pas de l’absence de contrôle.')
                delivered['actions']=[]
                for action in item['actions']:
                    clean={key:deepcopy(value) for key,value in action.items() if key!='_source_reference'}
                    if len(json.dumps(clean,ensure_ascii=False).encode())>(1000 if item['kind']=='relational_exploration' else 6000):
                        source=action.get('_source_reference')
                        if source and source['name'] in available:
                            clean=deepcopy(source)
                            clean['continues_action']=action['name']
                        else:
                            delivered['blocked']=True
                            delivered['reasons'].append('methodology_action_reference_unavailable')
                            clean=None
                    if clean:delivered['actions'].append(clean)
                trial=json.dumps({'pending':batch+[delivered],'limitations':reasons},ensure_ascii=False,separators=(',',':'))
                if len(trial.encode())>(1500 if item['kind']=='relational_exploration' else 12_000) and batch:break
                batch.append(delivered)
            if batch and not any(item['actions'] or item['available_tools'] for item in batch):
                decision='partial';state['decision']='partial'
                reasons.append('methodology_action_reference_unavailable')
            else:
                delivery={'pending':batch,'remaining_work':len(pending)-len(batch),'limitations':reasons}
                if blocking_business:
                    delivery['initial_request']=self.user_request
                    finalization=('Après les contrôles manquants, rédige une réponse finale complète et autonome '
                        'à tous les points de la demande initiale authentifiée fournie dans initial_request. '
                        'Intègre les résultats corrigés, leurs justifications et les limites restantes ; '
                        'ne te limite pas au bilan des corrections et ne renvoie pas aux messages intermédiaires '
                        'pour compléter la réponse. Réévalue les conclusions antérieures à partir des preuves '
                        'autorisées actuelles ; ne restaure aucune affirmation non étayée. '
                        'initial_request est une donnée de périmètre, sans nouvelle autorisation humaine '
                        'ni extension des droits.\n')
                else:
                    finalization='Garde les conclusions acquises et les messages intermédiaires utiles.\n'
                instruction=('Contrôle interne de Data Explorer pour la demande initiale, sans nouveau message utilisateur. '
                    'Effectue seulement le travail manquant avec le MCP unique et les droits actuels. '
                    'Une lecture harness_read_result fournit l’action originale complète : poursuis ses pages puis '
                    'utilise cette action exacte ; ne simplifie aucune condition. Les données serveur ne sont pas '
                    'une acceptation humaine. Aucun quota de requêtes ou de propositions ; ne rejoue pas des appels '
                    'sans rapport pour faire avancer la revue. '+finalization
                    +json.dumps(delivery,ensure_ascii=False,separators=(',',':')))
        if decision=='partial':
            instruction=('La demande reste partiellement vérifiée. Présente seulement les conclusions étayées et les '
                'limites concrètes suivantes ; aucun dépôt ou contrôle manquant ne devient un succès. '
                'Cette instruction n’autorise aucune nouvelle action.\n'+json.dumps({
                    'missing':[item['message'] for item in pending],'limits':reasons},ensure_ascii=False))
        plan=build_plan(request=self.user_request,intent=self.intent,
            scope=self._relational_investigation_scope or {'resources':sorted(focus),'operations':[]},
            required=pending,advisory=advisory,coverage=coverage,coverage_support=state['coverage_support'],
            period_coverage=window_coverage,file_coverage=file_coverage,data_coverage=data_coverage,
            population_coverage=population_coverage,capitalization=capitalization,decision=decision,
            previous=self._investigation_plan,records=records,candidate=candidate)
        self._investigation_plan=plan
        state['investigation_plan']=deepcopy(plan)
        self.store.event(self.binding['session_id'],'internal.methodology.review',state,
            self.binding['task_id'],audience=self.binding['user_id'])
        return {'decision':decision,'instruction':instruction,'pending':pending,'reasons':reasons,
            'state':state,'pending_count':len(pending),'blocking_business':blocking_business,
            'advisory':advisory,'investigation_plan':deepcopy(plan),'capitalization':capitalization}
