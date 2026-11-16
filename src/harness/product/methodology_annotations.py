"""Reusable fact offers derived from sufficient structured measurements only."""
from __future__ import annotations

from copy import deepcopy
import json


def comparison_subjects(candidate,subjects):
    """Place a reusable fact's exact endpoints before a broad metadata focus."""
    result=[];seen=set()
    if isinstance(candidate,dict):
        from harness.data.sources import parse_resource
        scope=candidate.get('scope');scope=scope if isinstance(scope,dict) else {}
        for resource in [scope.get('resource'),candidate.get('source'),candidate.get('target')]:
            if not isinstance(resource,str):continue
            try:source,namespace,name=parse_resource(resource)
            except ValueError:continue
            key=(source,namespace,name)
            if key not in seen:
                result.append({'source':source,'namespace':namespace,'name':name});seen.add(key)
    for subject in subjects:
        key=(subject['source'],subject['namespace'],subject['name'])
        if key not in seen:result.append(subject);seen.add(key)
    return result


def _fact_revision(candidate):
    if not isinstance(candidate,dict) or candidate.get('kind') not in {'temporal_attribution','measured_attribution'}:return None
    report=candidate.get('report') or {};reference=candidate.get('measured_support_ref') or {}
    if not isinstance(report,dict) or not isinstance(reference,dict):return None
    revision=reference.get('relation_revision');state=report.get('source_state') or {}
    if (not isinstance(state,dict) or not isinstance(revision,str) or not revision or report.get('relation_revision')!=revision
            or not state.get('read_snapshot') or not report.get('schema_fingerprint')):return None
    for key,field,expected in (('structural_validity','status','valid'),('coverage','status','complete'),
            ('aggregation_safety','source_rows_multiplied',False)):
        part=report.get(key)
        if not isinstance(part,dict):return None
        if expected is False:
            if part.get(field) is not False:return None
        elif part.get(field)!=expected:return None
    return revision


def _same_fact_definition(candidate,value,revision):
    from harness.relations import definition_revision
    definition=value.get('content',value.get('definition'))
    scope=candidate.get('scope')
    if not isinstance(definition,dict) or not isinstance(scope,dict):return False
    if (candidate.get('source')!=definition.get('source') or candidate.get('target')!=definition.get('target')
            or scope.get('resource')!=definition.get('source')):return False
    try:return definition_revision(definition)==revision
    except (ValueError,TypeError,KeyError):return False


def catalogued_relation_fact(candidate,comparison):
    """Current exact server comparison avoids duplicating an existing definition.

    The current validation still supplies all measurements. This only observes
    that its complete relation is already capitalized; an old catalogue item
    supplies no fresh empirical evidence or business acceptance.
    """
    revision=_fact_revision(candidate)
    if not revision or not isinstance(comparison,dict) or comparison.get('checked') is not True:return False
    exact=comparison.get('exact')
    if not isinstance(exact,list):return False
    return any(isinstance(value,dict) and value.get('kind')=='relation'
        and value.get('status') in {'proposed','personal','certified'}
        and value.get('id') and value.get('version_id')
        and _same_fact_definition(candidate,value,revision) for value in exact)


def capitalized_relation_fact(candidate,proposals):
    """A measured typed relation already records its temporal attribution.

    Scope overlap or similar prose is insufficient. Require the exact complete
    definition revision, schema and read snapshot of the established fact. A
    multiplicity warning cannot be replaced by a positive relation proposal.
    This observes successful authorized receipts; it never accepts a proposal.
    """
    revision=_fact_revision(candidate)
    if not revision:return False
    report=candidate['report'];state=report['source_state']
    def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    for value in proposals:
        if (not isinstance(value,dict) or value.get('kind')!='relation'
                or value.get('status') not in {'proposed','personal','certified'} or value.get('revision')!=revision):continue
        dedup=value.get('deduplication')
        if (value.get('outcome')=='already_exists' and value.get('created') is False and isinstance(dedup,dict)
                and dedup.get('exact_match') is True and dedup.get('human_decision_unchanged') is True
                and catalogued_relation_fact(candidate,{'checked':True,'exact':[value]})):return True
        provenance=value.get('provenance') or {}
        if not isinstance(provenance,dict):continue
        proof=provenance.get('support') or {}
        if not isinstance(proof,dict):continue
        structure=proof.get('structural_validity');coverage=proof.get('coverage');aggregation=proof.get('aggregation_safety')
        if not all(isinstance(part,dict) for part in (structure,coverage,aggregation)):continue
        if (provenance.get('origin')!='measured_relation' or proof.get('relation_revision')!=revision
                or proof.get('schema_fingerprint')!=report['schema_fingerprint']
                or encoded(proof.get('source_state'))!=encoded(state)
                or structure.get('status')!='valid' or coverage.get('status')!='complete'
                or aggregation.get('source_rows_multiplied') is not False):continue
        if _same_fact_definition(candidate,value,revision):return True
    return False


def _mandatory(predicate):
    if not isinstance(predicate,dict):return []
    if 'all' in predicate:
        return [term for child in predicate['all'] for term in _mandatory(child)]
    return [predicate]


def _temporal(definition):
    if isinstance(definition.get('temporal'),dict):return deepcopy(definition['temporal'])
    terms=_mandatory(definition.get('conditions'))
    starts=[];ends=[]
    for term in terms:
        left,right=term.get('left',{}),term.get('right',{})
        if (term.get('op') in ('gte','gt') and left.get('side')=='source' and right.get('side')=='target'):
            starts.append((left,right,term['op']=='gte'))
        alternatives=term.get('any',[])
        if len(alternatives)!=2:continue
        boundary=next((part for part in alternatives if part.get('op') in ('lt','lte')
            and part.get('left',{}).get('side')=='source' and part.get('right',{}).get('side')=='target'),None)
        empty=next((part for part in alternatives if part.get('op')=='is_null'),None)
        if boundary and empty and empty.get('operand')==boundary['right']:
            ends.append((boundary['left'],boundary['right'],boundary['op']=='lte'))
    for instant,start,inclusive in starts:
        for ending,end,end_inclusive in ends:
            if instant==ending and start!=end:
                return {'at':instant,'start':start,'end':end,'start_inclusive':inclusive,
                    'end_inclusive':end_inclusive,'open_start':False,'open_end':True}
    return None


def reusable_fact(data,*,schemas=None):
    """No generic COUNT, metadata absence, TODO or incomplete control is eligible."""
    if not isinstance(data,dict) or data.get('error'):return None
    from harness.relations.analytical_use import source_multiplicity_observed
    incomplete=data.get('incomplete_checks') or []
    if incomplete and not (source_multiplicity_observed(data) and all(
            isinstance(item,dict) and item.get('code')=='grain_not_declared' for item in incomplete)):
        return None
    definition=data.get('definition');state=data.get('source_state');measurements=data.get('measurements')
    if (not isinstance(definition,dict) or not isinstance(state,dict) or not state.get('read_snapshot')
            or not isinstance(measurements,dict) or not data.get('relation_revision')):return None
    from .methodology_sql import GENERIC_SCOPE_DESCRIPTION
    context=state.get('transformation_context')
    if isinstance(context,dict) and context.get('source_resolution_complete') is not True:return None
    if definition.get('description')==GENERIC_SCOPE_DESCRIPTION and not isinstance(context,dict):return None
    source=measurements.get('source_matches',{})
    if type(source.get('rows')) is not int or source['rows']<=0:return None
    aggregation=data.get('aggregation_safety',{})
    temporal=_temporal(definition)
    if temporal:
        from harness.relations.compiler import family
        for field in ('at','start','end'):
            operand=temporal[field];resource=definition[operand['side']]
            observed=(schemas or {}).get(resource,{})
            kind=next((column.get('type',column.get('data_type','')) for column in observed.get('columns',[])
                if column.get('name')==operand['column']),'')
            if family(kind)!='temporal':temporal=None;break
    if (temporal and data.get('structural_validity',{}).get('status')=='valid'
            and aggregation.get('source_rows_multiplied') is False
            and type(source.get('joined_rows')) is int and source['joined_rows']>0):
        kind='temporal_attribution'
        category=('rule' if isinstance(context,dict) and context.get('origin')!='executed_model_query' else 'tip')
    elif (aggregation.get('source_rows_multiplied') is True
            and type(source.get('multi_match_rows')) is int and source['multi_match_rows']>0):
        kind='measured_row_multiplicity';category='warning'
    elif (data.get('structural_validity',{}).get('status')=='valid'
            and data.get('coverage',{}).get('status')=='complete'
            and aggregation.get('source_rows_multiplied') is False
            and definition.get('source_grain') and definition.get('target_grain')
            and type(source.get('joined_rows')) is int and source['joined_rows']>0):
        kind='measured_attribution';category='tip'
    else:return None
    return {'kind':kind,'suggested_category':category,'source':definition['source'],'target':definition['target'],
        'scope':{'resource':definition['source'],'source':definition['source'],'target':definition['target']},
        'temporal':temporal,'conditions':deepcopy(definition.get('conditions')),
        'keys':deepcopy(definition['keys']),'business_correctness_certified':False,
        'semantic_scope':state.get('transformation_context',{}).get('semantic_scope','measured_binary_relation'),
        'report':{key:deepcopy(data[key]) for key in ('relation_revision','schema_fingerprint','source_state',
            'measurements','coverage','structural_validity','aggregation_safety','scope','limits') if key in data},
        'measured_support_ref':{'path':'/data','relation_revision':data['relation_revision']},
        'requires':'Concise established finding under these exact conditions; compare existing knowledge before deposit.'}


def _side_conditions(predicate, side):
    """Only mandatory unilateral terms; never turn a mixed OR into a filter."""
    def unilateral(value):
        if isinstance(value, dict):
            return all(key != 'side' or child == side for key, child in value.items()) and all(
                unilateral(child) for child in value.values())
        if isinstance(value, list):return all(unilateral(child) for child in value)
        return True
    terms = [deepcopy(term) for term in _mandatory(predicate) if unilateral(term)]
    def rebind(value):
        if isinstance(value, dict):
            return {key: 'source' if key == 'side' else rebind(child) for key, child in value.items()}
        if isinstance(value, list):return [rebind(child) for child in value]
        return value
    return rebind(terms[0] if len(terms) == 1 else {'all': terms}) if terms else None


def fact_identity(candidate):
    """Business identity excludes execution IDs, snapshots and transient counts."""
    import hashlib
    value = {key: candidate.get(key) for key in ('kind', 'scope', 'source', 'target')}
    definition = candidate.get('definition')
    if candidate.get('columns'):value['columns'] = sorted(candidate['columns'])
    if isinstance(definition, dict):
        value['definition'] = {key: deepcopy(child) for key, child in definition.items()
            if key not in {'name', 'description', 'provenance'}}
        for key in ('source_grain', 'target_grain'):
            if isinstance(value['definition'].get(key), list):value['definition'][key] = sorted(value['definition'][key])
    else:
        value.update({key: candidate.get(key) for key in ('keys', 'conditions', 'temporal')})
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _fact(data, kind, side, text, *, category='warning', conditioned=True):
    definition = data['definition']
    scope = {'scope': 'table', 'resource': definition[side]}
    # Repetition can only occur for rows satisfying mandatory unilateral terms.
    # Non-matches also include rows excluded by those terms, so never narrow them.
    conditions = _side_conditions(definition.get('conditions'), side) if conditioned else None
    if conditions:scope.update(scope='data', conditions=conditions)
    value = {'kind': kind, 'suggested_category': category, 'source': definition['source'],
        'target': definition['target'], 'scope': scope, 'conclusion': text,
        'definition': deepcopy(definition), 'business_correctness_certified': False,
        'semantic_scope': 'measured_binary_relation',
        'report': {key: deepcopy(data[key]) for key in ('relation_revision', 'schema_fingerprint',
            'source_state', 'measurements', 'coverage', 'structural_validity', 'aggregation_safety', 'scope', 'limits')
            if key in data},
        'measured_support_ref': {'path': '/data', 'relation_revision': data['relation_revision']}}
    value['fact_id'] = fact_identity(value)
    return value


def _relation_label(definition):
    """Keep conditions in the conclusion identity, not just in detached evidence."""
    from harness.data.sources import parse_resource
    def endpoint(side):
        label='.'.join(parse_resource(definition[side])[1:])
        role=definition.get(side+'_role')
        return label+(f' ({role})' if role and role!=side else '')
    def operand(value):
        if 'column' in value:return value['side']+'.'+value['column']
        literal=json.dumps(value['value'],ensure_ascii=False,separators=(',',':'))
        return value['type']+' '+literal if value.get('type') in {'date','datetime'} else literal
    def condition(value):
        if 'all' in value:return '('+' et '.join(condition(child) for child in value['all'])+')'
        if 'any' in value:return '('+' ou '.join(condition(child) for child in value['any'])+')'
        if 'not' in value:return 'non ('+condition(value['not'])+')'
        op=value['op']
        if op in {'is_null','is_not_null'}:return operand(value['operand'])+(' absent' if op=='is_null' else ' renseigné')
        return operand(value['left'])+' '+{'eq':'=','ne':'≠','lt':'<','lte':'≤','gt':'>','gte':'≥'}[op]+' '+operand(value['right'])
    keys=', '.join(pair['source']+' = '+pair['target'] for pair in definition['keys'])
    result=f"{endpoint('source')} → {endpoint('target')}, sur {keys}"
    clauses=[]
    if definition.get('conditions'):clauses.append(condition(definition['conditions']))
    temporal=definition.get('temporal')
    if isinstance(temporal,dict):
        instant,start,end=(operand(temporal[key]) for key in ('at','start','end'))
        lower=instant+(' ≥ ' if temporal.get('start_inclusive',True) else ' > ')+start
        upper=instant+(' ≤ ' if temporal.get('end_inclusive',False) else ' < ')+end
        if temporal.get('open_start',False):lower='('+start+' absent ou '+lower+')'
        if temporal.get('open_end',True):upper='('+end+' absent ou '+upper+')'
        clauses.extend([lower,upper])
    if clauses:result+=' lorsque '+' et '.join(clauses)
    return result


def reusable_facts(data, *, schemas=None):
    """Independent durable consequences of measured controls, not a note quota.

    A relation proposal records its exact attribution. Non-additivity and loss
    warnings are separate consequences and cannot be discharged by that proposal.
    """
    primary = reusable_fact(data, schemas=schemas)
    if primary and primary['kind']=='measured_row_multiplicity':
        definition=data['definition']
        try:
            label=_relation_label(definition)
            primary=_fact(data,'measured_row_multiplicity','source',
                f'Dans le rapprochement {label}, une ligne source peut être répétée. '
                'Une somme des mesures source après ce rapprochement peut donc compter plusieurs fois la même valeur métier.')
        except (ValueError,KeyError):pass
    if primary:
        primary['definition'] = deepcopy(data['definition'])
        primary['fact_id'] = fact_identity(primary)
    facts = [primary] if primary else []
    if not isinstance(data, dict) or data.get('error') or data.get('incomplete_checks'):
        return facts
    definition = data.get('definition')
    state = data.get('source_state') or {}
    measured = data.get('measurements') or {}
    if (not isinstance(definition, dict) or not state.get('read_snapshot')
            or not data.get('relation_revision') or not data.get('schema_fingerprint')
            or not definition.get('source_grain') or not definition.get('target_grain')):
        return facts
    context = state.get('transformation_context')
    if isinstance(context, dict) and context.get('source_resolution_complete') is not True:return facts
    from .methodology_sql import GENERIC_SCOPE_DESCRIPTION
    if definition.get('description') == GENERIC_SCOPE_DESCRIPTION and not isinstance(context, dict):return facts
    from harness.data.sources import parse_resource
    try:
        parse_resource(definition['source'])
        target = '.'.join(parse_resource(definition['target'])[1:])
    except (ValueError, KeyError):return facts
    relation_label = _relation_label(definition)
    safety = data.get('aggregation_safety') or {}
    target_matches = measured.get('target_matches') or {}
    source_matches = measured.get('source_matches') or {}
    target_grain = measured.get('target_grain') or {}
    if (safety.get('target_rows_repeated') is True
            and data.get('structural_validity', {}).get('status') == 'valid'
            and data.get('coverage', {}).get('status') == 'complete'
            and all(type(target_grain.get(key)) is int and target_grain[key] == 0
                for key in ('duplicate_groups', 'duplicate_rows', 'null_grain_rows'))
            and type(target_matches.get('multi_match_rows')) is int and target_matches['multi_match_rows'] > 0
            and type(target_matches.get('max_matches')) is int and target_matches['max_matches'] > 1):
        grain = ', '.join(sorted(definition['target_grain']))
        facts.append(_fact(data, 'target_measure_non_additivity', 'target',
            f'Dans le rapprochement {relation_label}, '
            f'plusieurs lignes source peuvent reprendre une même ligne cible. '
            f'Compter les entités de {target} au grain distinct ({grain}) ; '
            'ne pas sommer plusieurs fois leurs éventuelles mesures au grain source.', category='tip'))
    if (safety.get('inner_join_loses_source_rows') is True
            and type(source_matches.get('unmatched_rows')) is int and source_matches['unmatched_rows'] > 0):
        facts.append(_fact(data, 'unmatched_source_population', 'source',
            f'Le rapprochement {relation_label}, '
            'laisse des lignes source sans correspondance dans le périmètre contrôlé. '
            'Une jointure interne les exclut ; conserver les non-rapprochés à part pour analyser cette population.',
            conditioned=False))
    for fact in facts:
        fact.setdefault('definition', deepcopy(definition))
        fact.setdefault('fact_id', fact_identity(fact))
    return facts


def prepared_annotation(candidate, *, call_id, run_id):
    """Closed proposal from a trusted measured fact; no model prose is executed."""
    text = candidate.get('conclusion')
    if (not isinstance(text, str) or not text or len(text) > 800 or len(text.split()) > 100
            or not call_id or not run_id):return None
    from harness.data.sources import parse_resource
    scope = candidate['scope']
    source, namespace, table = parse_resource(scope['resource'])
    arguments = {'scope': scope.get('scope', 'table'), 'db': source, 'schema_name': namespace,
        'table_name': table, 'category': candidate['suggested_category'], 'content': text,
        'source': 'auto', 'evidence': {'fact_id': candidate['fact_id'], 'kind': candidate['kind'],
            'source_call_id': call_id, 'run_id': run_id,
            'support_revision': candidate['measured_support_ref'].get('relation_revision'),
            **({'definition': deepcopy(candidate['definition'])} if candidate.get('definition') else {}),
            'measurement_ref': {'result_id': call_id, 'path': '/data'},
            'scope': deepcopy(scope)}}
    if scope.get('column'):arguments['column_name'] = scope['column']
    if scope.get('conditions'):arguments['conditions'] = deepcopy(scope['conditions'])
    return {'name': 'doc_add', 'arguments': arguments, 'purpose': 'propose_established_reusable_finding'}


def same_annotation(candidate, item):
    """A note on the same table is not proof of the same conclusion."""
    if not isinstance(item, dict) or item.get('status') not in {'proposed', 'personal', 'certified'}:return False
    content = item.get('content', item.get('summary'))
    conclusion = candidate.get('conclusion')
    if not isinstance(content, str) or not isinstance(conclusion, str):return False
    from harness.knowledge.identity import identity_hash
    try:
        return identity_hash('annotation', content, item['scope'], item['category']) == identity_hash(
            'annotation', conclusion, candidate['scope'], candidate['suggested_category'])
    except (ValueError, KeyError, TypeError):return False


def observed_facts(name, arguments, data, *, schemas=None):
    """One entrypoint for structured control conclusions across tool families.

    SQL prose, arbitrary numeric result cells and incomplete file samples cannot
    establish a durable rule. Producers may expose precise controlled facts here
    without widening the orchestrator or introducing another model evaluation.
    """
    if name.removeprefix('legacy.') == 'validate_join':return reusable_facts(data, schemas=schemas)
    if (not isinstance(data, dict) or data.get('error') or data.get('format') != 'connector_measurement'
            or data.get('schema_version') != 1
            or (data.get('claim_availability') or {}).get('claims', {}).get('observation') is not True
            or not (data.get('source_state') or {}).get('read_snapshot')):return []
    plain = name.removeprefix('legacy.')
    if plain not in {'check_duplicates', 'check_nulls'} or data.get('tool') != plain:return []
    scope = data.get('scope') or {}
    if scope.get('rows') not in {'all_visible_rows', 'conventional_current_rows'}:return []
    if scope.get('current_filter_applied') and not isinstance(scope.get('conditions'), dict):return []
    from harness.data.sources import parse_resource
    try:_, namespace, table = parse_resource(data['resource'])
    except (ValueError, KeyError):return []
    measured = data.get('measurements') or {}
    columns = sorted({value.strip() for value in arguments.get('columns', '').split(',') if value.strip()})
    if not columns:return []
    facts = []
    def add(kind, text, selected, conditions=None):
        target = {'scope': 'column' if len(selected) == 1 else 'table', 'resource': data['resource']}
        if len(selected) == 1:target['column'] = selected[0]
        if conditions:target.update(scope='data', conditions=deepcopy(conditions))
        fact = {'kind': kind, 'suggested_category': 'warning', 'scope': target, 'columns': selected,
            'conclusion': text, 'source': data['resource'], 'semantic_scope': 'measured_control_population',
            'business_correctness_certified': False,
            'report': {key: deepcopy(data[key]) for key in ('source_state', 'measurements', 'scope')},
            'measured_support_ref': {'path': '/data'}}
        fact['fact_id'] = fact_identity(fact)
        facts.append(fact)
    if plain == 'check_duplicates':
        duplicates = measured.get('duplicates') or {}
        if (type(duplicates.get('duplicate_groups')) is int and duplicates['duplicate_groups'] > 0
                and type(duplicates.get('total_rows')) is int and duplicates['total_rows'] > 0):
            add('non_unique_key', f"Dans {namespace}.{table}, la clé ({', '.join(columns)}) "
                'n’identifie pas une ligne unique dans le périmètre contrôlé. '
                'Ne pas l’utiliser seule pour une attribution unique ou une déduplication.', columns, scope.get('conditions'))
    else:
        completeness = measured.get('completeness') or {}
        if type(completeness.get('row_count')) is not int or completeness['row_count'] <= 0:return []
        for column in columns:
            percentage = completeness.get('fill_pct', {}).get(column)
            if type(percentage) not in {int, float} or not 0 <= percentage < 100:continue
            null = {'op': 'is_null', 'operand': {'side': 'source', 'column': column}}
            conditions = {'all': [deepcopy(scope['conditions']), null]} if scope.get('conditions') else null
            add('missing_attribute_population',
                f'Dans {namespace}.{table}, des lignes du périmètre contrôlé ne renseignent pas {column}. '
                'Les isoler avant une attribution ou un filtre exigeant cette valeur ; ne pas assimiler cette absence à zéro.',
                [column], conditions)
    return facts
