"""Bounded model views of immutable runtime receipts, with authorized random access.

An excerpt is never a replacement for its evidence. The journal retains the
original JSON. Reading a section checks current authority and never executes the
source capability. Paths follow RFC 6901; offsets are stable within a view hash.
"""
from __future__ import annotations

from copy import deepcopy
from contextvars import ContextVar
from dataclasses import replace
import json
import hashlib
import re
from threading import RLock
from typing import Any
from uuid import uuid4

from harness.core import Failure, Result, StoreError
from harness.core.store import digest


CONTROLS = frozenset({'harness.capabilities', 'harness.read_result'})
_ACTIVE_DELIVERY = ContextVar('harness_model_delivery_reservation',default=None)
_SECTION_PREVIEWS = ContextVar('harness_generated_section_previews',default=True)
MINIMUM_DELIVERY_TOKENS = 4096
_IMPORTANT = ('ok', 'error', 'format', 'schema_version', 'tool', 'family', 'status', 'phase', 'limitations', 'warnings', 'coverage',
              'structural_validity', 'aggregation_safety', 'conditions', 'grain',
              'definition', 'methodology', 'investigation', 'capitalization', 'next_actions')
_METHOD_HEADERS=('investigation','error','analytical_disposition','capitalization','structural_validity','coverage','aggregation_safety',
                 'assistance','next_action','next_actions','review','catalog_freshness')
_CONTENT_FIELDS=('sql','code','language','expression','value','name','status','id')


def _pointer(path: str, key: str | int) -> str:
    return path + '/' + str(key).replace('~', '~0').replace('/', '~1')


def _unprojected_read_action(arguments: dict, path: str) -> dict:
    """Retry navigation within the caller's exact view, never another root.

    Error delivery does not run successful-result reauthorization. Reuse only
    references already supplied by the caller, not newly observed source fields
    or hashes. In particular, an observation pointer requires its evidence ID.
    """
    selected = {key: arguments[key] for key in ('result_id', 'evidence_id', 'view_sha256')
                if key in arguments}
    return {'name': 'harness_read_result', 'arguments': {**selected, 'path': path, 'limit': 1}}


def _field_preview(fields):
    """Prefer actual content keys over pagination/provenance bookkeeping.

    Only names are exposed: source strings and SQL are never duplicated in the
    descriptor. Missing keys are never manufactured for heterogeneous arrays.
    """
    selected = []
    priority={field:index for index,field in enumerate(_CONTENT_FIELDS)}
    for field in sorted(fields,key=lambda name:(priority.get(name,len(priority)),name)):
        candidate = selected + [field]
        if len(candidate) > 32 or len(json.dumps(candidate, ensure_ascii=False)) > 192:
            break
        selected = candidate
    return selected


def _section(value: Any, path: str, *, describe_fields=False) -> dict:
    kind = ('object' if isinstance(value, dict) else 'array' if isinstance(value, list)
            else 'string' if isinstance(value, str) else 'scalar')
    result = {'path': path, 'kind': kind}
    if isinstance(value, (dict, list, str)):
        result['size'] = len(value)
        result['unit'] = 'unicode_codepoints' if kind == 'string' else 'entries'
    if isinstance(value, list) and _SECTION_PREVIEWS.get():
        for index, item in enumerate(value[:8]):
            if isinstance(item, dict):
                fields = _field_preview(item)[:8]
                result['item_fields_preview'] = {
                    'scope': 'first_object', 'index': index, 'fields': fields,
                    'complete_for_object': len(fields) == len(item),
                    'represents_entire_array': False,
                }
                break
    if isinstance(value, dict) and (_SECTION_PREVIEWS.get() or describe_fields):
        fields = _field_preview(value)[:32 if describe_fields else 8]
        result.update(available_fields=fields, available_fields_complete=len(fields)==len(value))
    if describe_fields and isinstance(value, dict):
        paths = {}
        for field in fields:
            candidate = {**paths, field: _pointer(path, field)}
            if len(json.dumps(candidate, ensure_ascii=False)) > 384:
                break
            paths = candidate
        result.update(available_fields=fields, available_fields_complete=len(fields) == len(value),
                      field_paths=paths, field_paths_complete=len(paths) == len(value))
    return result


def _array_field_coverage(value):
    """Describe heterogeneous row fields without claiming a rectangular table."""
    available, common, object_rows = set(), None, 0
    for item in value:
        if not isinstance(item, dict):
            continue
        object_rows += 1
        available.update(item)
        common = set(item) if common is None else common.intersection(item)
    common = common or set()
    if object_rows != len(value):
        common = set()

    listed, shared = _field_preview(available), _field_preview(common)
    return available, {
        'scope': 'entire_array', 'available_fields': listed, 'common_fields': shared,
        'available_fields_complete': len(listed) == len(available),
        'common_fields_complete': len(shared) == len(common),
        'object_rows': object_rows, 'total_rows': len(value),
        'missing_field_policy': 'omit_and_report_absolute_index',
    }


def _review_action(value,path,*,argument_limit):
    if not isinstance(value,dict):return {'section':_section(value,path),'complete':False}
    action={key:deepcopy(item) for key,item in value.items()
            if not isinstance(item,(dict,list)) and len(str(item))<=160}
    action['section']=_section(value,path)
    for key in ('requires_arguments','required_controls'):
        if key in value:
            if len(json.dumps(value[key],ensure_ascii=False))<=256:action[key]=deepcopy(value[key])
            else:action[key+'_section']=_section(value[key],_pointer(path,key))
    if 'arguments' in value:
        arguments=value['arguments']
        if isinstance(arguments,dict) and len(json.dumps(arguments,ensure_ascii=False))<=argument_limit:
            action['arguments']=deepcopy(arguments)
        else:
            action['arguments_section']=_section(arguments,_pointer(path,'arguments'))
            action['requires_read_before_execution']=True
    return action


def _guidance_fields(value, path, fields, *, limit=1024):
    """Copy only complete bounded fields; every deferred value keeps its address."""
    result={}
    for field in fields:
        if field not in value:continue
        item=value[field]
        if len(json.dumps(item,ensure_ascii=False))<=limit:result[field]=deepcopy(item)
        else:result[field+'_section']=_section(item,_pointer(path,field))
    return result


def _measurement_excerpt(value,path,*,compact=False):
    """Measured controls and their bound offer precede ancillary review context."""
    if not isinstance(value,dict) or not any(key in value for key in
            ('structural_validity','aggregation_safety','analytical_disposition')):
        return None
    result={'section':{'path':path},'complete':False}
    fields=('ok','status','format','relation_revision')
    disposition=value.get('analytical_disposition')
    if compact and isinstance(disposition,dict) and disposition.get('relation_proposal_eligible') is False:
        # This negative control offers no proposal to bind. Its exact revision
        # stays available in /data; keep the counterevidence visible first.
        fields=('ok','status','format')
    result.update(_guidance_fields(value,path,fields,limit=256))
    # A source error must still suppress client-side proposal routing.
    if 'error' in value:
        result['error']=deepcopy(value['error']) if len(json.dumps(value['error']))<=256 else {
            'section':{'path':_pointer(path,'error')}}
    for key in ('structural_validity','coverage','aggregation_safety','analytical_disposition','capitalization'):
        if not isinstance(value.get(key),dict):continue
        field_path=_pointer(path,key)
        if not compact:
            result[key]=_routing(value[key],field_path,width=0)
        else:
            # /data remains the exact full section address; avoid repeating
            # that long prefix for each tiny state at the minimum allowance.
            result[key]=_guidance_fields(value[key],field_path,('status','eligible','source_rows_multiplied'),limit=256)
            if key=='analytical_disposition':
                result[key].update(_guidance_fields(value[key],field_path,('kind','relation_proposal_eligible',
                    'amount_or_requested_period_verified'),limit=256))
            if key=='capitalization' and 'assistance' in value[key]:
                result[key]['assistance_section']={'path':_pointer(field_path,'assistance')}
    return result


def _capitalization_excerpt(value,path):
    """Do not repeat an offer already retained in the measured data summary."""
    result={'section':{'path':path},'complete':False}
    for key in ('relation','annotation'):
        part=value.get(key)
        if isinstance(part,dict):
            part_path=_pointer(path,key)
            result[key]={'section':{'path':part_path},'complete':False,
                **{name:deepcopy(item) for name,item in part.items()
                    if not isinstance(item,(dict,list)) and len(str(item))<=160}}
    return result


def _freshness_excerpt(value,path,*,width):
    if not isinstance(value,dict):return {'section':_section(value,path),'complete':False}
    result={'section':{'path':path},'complete':False}
    result.update(_guidance_fields(value,path,('state','reason','data_freshness'),limit=256))
    if not width:return result
    result.update(_guidance_fields(value,path,('evaluated_at','source_scope','source_scope_complete','maintenance_enabled'),limit=256))
    sources=value.get('sources')
    if isinstance(sources,list):
        selected=[]
        for index,source in enumerate(sources[:2 if width>=6 else 1]):
            if not isinstance(source,dict):continue
            source_path=_pointer(_pointer(path,'sources'),index)
            item=_guidance_fields(source,source_path,('source','state','reason'),limit=512)
            item['section']={'path':source_path}
            observations=source.get('observations')
            if isinstance(observations,list):
                item['observations']=[]
                for position,observation in enumerate(observations[:1]):
                    if not isinstance(observation,dict):continue
                    observation_path=_pointer(_pointer(source_path,'observations'),position)
                    fields=('connector','state','snapshot_id','source_observed_at','authoritative_checked_at','data_freshness')
                    if width>=6:
                        fields+=('reason','content_version','delivery_contract','delivery_expires_at','max_age_seconds')
                    retained=_guidance_fields(observation,observation_path,fields,limit=512)
                    retained['section']={'path':observation_path}
                    item['observations'].append(retained)
                item['observations_complete']=len(item['observations'])==len(observations)
            selected.append(item)
        result.update(sources=selected,sources_complete=len(selected)==len(sources),
                      sources_section={'path':_pointer(path,'sources')})
    return result


def _opportunities_excerpt(value,path,*,width):
    if not isinstance(value,dict):return {'section':_section(value,path),'complete':False}
    result={'section':{'path':path},'complete':False}
    result.update(_guidance_fields(value,path,('status',),limit=256))
    selected=value.get('selected')
    if not isinstance(selected,list):return result
    if not width:return result
    result['selected_section']={'path':_pointer(path,'selected')}
    result.update(_guidance_fields(value,path,('schema_version','selection_basis','authority','deferred_count',
        'certifies_data','automatic_execution'),limit=256))
    if 'candidates' in value:
        result['candidates_section']=(_section(value['candidates'],_pointer(path,'candidates'))
            if width>=6 else {'path':_pointer(path,'candidates')})
    items=[]
    for index,item in enumerate(selected[:2 if width>=6 else 1]):
        if not isinstance(item,dict):continue
        item_path=_pointer(_pointer(path,'selected'),index)
        fields=('relation_index','source','target','keys','definition_ref','authority')
        if width>=6:
            fields+=('predicate_key','relation_id','source_role','target_role','context_key','predicate_features')
        record=_guidance_fields(item,item_path,fields,limit=1024)
        for field in ('relevance','feasibility','scope','provenance'):
            context=item.get(field)
            if isinstance(context,dict):
                context_path=_pointer(item_path,field)
                fields=tuple(context)
                if width<6 and field in ('relevance','provenance'):
                    fields=('basis',) if field=='relevance' else ('operation',)
                    record[field+'_section']={'path':context_path}
                record[field]=_guidance_fields(context,context_path,fields,limit=512)
                if any(name.endswith('_section') for name in record[field]):
                    record[field]['section']={'path':context_path}
        record['section']={'path':item_path}
        actions=item.get('next_actions')
        if isinstance(actions,list):
            record['next_actions_section']={'path':_pointer(item_path,'next_actions')}
            if width>=6:
                record['next_actions']=[_review_action(action,_pointer(_pointer(item_path,'next_actions'),position),
                    argument_limit=4096) for position,action in enumerate(actions[:2])]
                record['next_actions_complete']=len(actions)<=2
        items.append(record)
    result.update(selected=items,selected_complete=len(items)==len(selected))
    return result


def _review_action_order(value,actions):
    """Prefer exact selected opportunities and current subjects over tool names."""
    from urllib.parse import unquote,urlsplit
    opportunities=value.get('relational_opportunities')
    selected=opportunities.get('selected',[]) if isinstance(opportunities,dict) else []
    priorities={}
    for item in selected:
        if not isinstance(item,dict):continue
        for action in item.get('next_actions',[]):
            priorities.setdefault(json.dumps(action,sort_keys=True,ensure_ascii=False),len(priorities))
    focus=set(item for item in value.get('focus_subjects',[]) if isinstance(item,str))
    focus_operations=set(item for item in value.get('focus_operations',[]) if isinstance(item,str))
    coordinates=set()
    for resource in focus:
        parsed=urlsplit(resource)
        parts=parsed.path.strip('/').split('/')
        if parsed.scheme=='data' and len(parts)==2:
            coordinates.add((unquote(parsed.netloc),*(unquote(part) for part in parts)))

    def rank(pair):
        index,action=pair
        exact=priorities.get(json.dumps(action,sort_keys=True,ensure_ascii=False))
        if exact is not None:return (0,exact,index)
        if isinstance(action,dict):
            arguments=action.get('arguments') or {}
            if isinstance(arguments,dict):
                if arguments.get('processor_id') in focus_operations:return (-1,0,index)
                definition=arguments.get('definition') or {}
                resources={arguments.get(key) for key in ('source','target','resource','table')
                    if isinstance(arguments.get(key),str)}
                if isinstance(definition,dict):
                    resources.update(definition.get(key) for key in ('source','target') if isinstance(definition.get(key),str))
                coordinate=(arguments.get('db'),arguments.get('schema_name',arguments.get('schema')),
                            arguments.get('table_name',arguments.get('table')))
                if focus & resources or (all(isinstance(part,str) for part in coordinate)
                                         and coordinate in coordinates):return (1,0,index)
        return (2,0,index)
    return sorted(enumerate(actions),key=rank)


def _review_excerpt(value,path,*,width):
    """Expose actionable review state, with exact paths to every deferred item."""
    if not isinstance(value,dict):return {'section':_section(value,path),'complete':False}
    result={'section':_section(value,path),'complete':False}
    opportunities=value.get('relational_opportunities')
    selected=opportunities.get('selected') if isinstance(opportunities,dict) else None
    if isinstance(opportunities,dict) and (selected or opportunities.get('status')!='not_applicable'):
        result['relational_opportunities']=_opportunities_excerpt(opportunities,
            _pointer(path,'relational_opportunities'),width=width)
    if not width:
        result['section']={'path':path}
        if 'phase' in value:result['phase']=value['phase']
        intent=value.get('intent')
        if isinstance(intent,dict):
            result['intent']={key:deepcopy(intent[key]) for key in ('kind','empirical_required',
                'capitalization_forbidden','measurement_family') if key in intent}
        # At the smallest allowance the review root is the lossless address
        # for focus, relations and checks; keep the next executable step's
        # address separately rather than repeating every long pointer.
        if 'next_actions' in value and not selected:
            result['next_actions_section']={'path':_pointer(path,'next_actions')}
        return result
    for key in ('schema_version','phase','status','scope','business_acceptance','deferred_count'):
        item=value.get(key)
        if key in value and not isinstance(item,(dict,list)) and len(str(item))<=160:result[key]=deepcopy(item)
    intent=value.get('intent')
    if isinstance(intent,dict):
        if width and len(json.dumps(intent,ensure_ascii=False))<=1024:result['intent']=deepcopy(intent)
        else:
            result['intent']={key:deepcopy(intent[key]) for key in ('kind','empirical_required',
                'capitalization_forbidden','measurement_family') if key in intent}
            result['intent_section']=_section(intent,_pointer(path,'intent'))
    limit=4 if width>=6 else 1
    for key in ('focus_subjects','observed_subjects','relations','empirical_checks','pending'):
        items=value.get(key)
        if not isinstance(items,list):continue
        result[key+'_section']=_section(items,_pointer(path,key))
        preview=[]
        for index,item in enumerate(items[:limit] if width else []):
            item_path=_pointer(_pointer(path,key),index)
            if isinstance(item,str) and len(item)<=512:
                preview.append(item);continue
            if not isinstance(item,dict):continue
            record={field:deepcopy(item[field]) for field in ('id','predicate_key','relation_id','kind','source','target',
                'status','structural_status','measurement_status','semantic_scope','population_status',
                'population_scope_ref','predicate_complete','required_when','resource')
                if field in item and not isinstance(item[field],(dict,list)) and len(str(item[field]))<=512}
            record['section']=_section(item,item_path)
            for field in ('definition','next_actions','next_action','actions'):
                if field in item:record[field+'_section']=_section(item[field],_pointer(item_path,field))
            preview.append(record)
        result[key]=preview
        result[key+'_complete']=len(preview)==len(items)
    annotation=value.get('annotation_review')
    if isinstance(annotation,dict):
        result['annotation_review']={key:deepcopy(annotation[key]) for key in ('status','blocking','eligible','proposal_tool')
            if key in annotation and not isinstance(annotation[key],(dict,list))}
        result['annotation_review']['section']=_section(annotation,_pointer(path,'annotation_review'))
    actions=value.get('next_actions')
    if isinstance(actions,list):
        result['next_actions_section']=_section(actions,_pointer(path,'next_actions'))
        ordered=_review_action_order(value,actions)
        # Avoid repeating one complete definition in both the relation and its
        # action. A small ready-to-call definition is useful once; huge ones
        # remain addressable in the original authorized receipt.
        argument_limit=4096 if width>=6 else 800 if width else 0
        selected=ordered[:2 if width>=12 else 1]
        result['next_actions']=[_review_action(action,_pointer(_pointer(path,'next_actions'),index),
            argument_limit=argument_limit) for index,action in selected]
        result['next_actions_complete']=len(selected)==len(actions)
    for key in ('population_scopes','statement_observations','frontier','limitations'):
        if key in value:result[key+'_section']=_section(value[key],_pointer(path,key))
    return result


def _investigation_excerpt(value, path, *, width=0):
    result = {key: deepcopy(value[key]) for key in
        ('schema_version', 'authority', 'ready', 'plan_revision', 'required_count',
         'opportunity_count', 'executed_count') if key in value}
    result.update(section={'path': path}, complete=False)
    previous = value.get('prior_capitalization')
    if isinstance(previous, dict):
        result['prior_capitalization'] = {
            'section': {'path': _pointer(path, 'prior_capitalization')},
            'historical': True, 'items_in_window': len(previous.get('items', ())),
            'complete': False, 'history_complete': previous.get('complete') is True,
            'automatic_retry': False}
    if width > 0:
        for key in ('instruction', 'required', 'executed_results', 'executed_results_complete'):
            if key in value:
                result[key] = deepcopy(value[key])
    return result


def _routing(value: Any, path: str, *, width: int = 6) -> Any:
    """Keep executable offers intact; defer large definitions and comparisons."""
    if path.rsplit('/',1)[-1]=='review':return _review_excerpt(value,path,width=width)
    if path.rsplit('/',1)[-1]=='catalog_freshness':return _freshness_excerpt(value,path,width=width)
    if path.rsplit('/',1)[-1]=='investigation' and isinstance(value,dict):
        return _investigation_excerpt(value, path, width=width)
    if isinstance(value,list):
        return [_routing(item,_pointer(path,i),width=width) for i,item in enumerate(value[:8])]
    if not isinstance(value,dict):
        return value
    result={key:deepcopy(item) for key,item in value.items()
            if not isinstance(item,(dict,list)) and len(str(item))<=160}
    for key in (*_METHOD_HEADERS,'relation','annotation'):
        if key in value:
            result[key]=_routing(value[key],_pointer(path,key),width=width)
    if 'arguments' in value:
        arguments=value['arguments']
        if isinstance(arguments,dict) and len(json.dumps(arguments,ensure_ascii=False))<=800:
            result['arguments']=deepcopy(arguments)
        else:
            result['arguments_section']=_section(arguments,_pointer(path,'arguments'))
    for key in ('candidate','definition','comparison','evidence'):
        if isinstance(value.get(key),(dict,list)):
            result[key+'_section']=(_section(value[key],_pointer(path,key)) if width
                                    else {'path':_pointer(path,key)})
    return result


def _excerpt(value: Any, path: str, *, depth: int = 0, width: int = 6) -> Any:
    """Keep small facts verbatim; explicitly describe every omitted subtree."""
    if path.rsplit('/',1)[-1] in ('definition','conditions','keys','source_grain','target_grain'):
        if len(json.dumps(value,ensure_ascii=False))<=4096:
            return deepcopy(value)
        return {'section':_section(value,path),'complete':False}
    if isinstance(value, str):
        if len(value) <= 384:
            return value
        return {'section': _section(value, path), 'excerpt': value[:384], 'complete': False}
    if isinstance(value, dict):
        if depth >= 3:
            return {'section': _section(value, path), 'complete': False}
        keys = [key for key in _IMPORTANT if key in value]
        keys += [key for key in value if key not in keys]
        selected = keys[:width]
        if width:
            selected += [key for key in (*_METHOD_HEADERS,'definition')
                         if key in value and key not in selected]
        # Small status/coverage facts are more useful than repeating large
        # containers. Keep their original keys so existing routing can inspect
        # them without mistaking a preview wrapper for a business response.
        for key in keys:
            item = value[key]
            if key not in selected and not isinstance(item,(dict,list)) and len(str(item)) <= 100:
                if len(selected) < max(width,24):
                    selected.append(key)
        view = {key: (_routing(value[key],_pointer(path,key),width=width)
                    if key in _METHOD_HEADERS else
                    _excerpt(value[key], _pointer(path, key),depth=depth+1,width=width))
                for key in selected}
        return view
    if isinstance(value, list):
        if not value:
            return []
        if depth >= 3:
            return {'section': _section(value, path), 'complete': False}
        selected = value[:min(width, 4)]
        items = [_excerpt(item, _pointer(path, i), depth=depth+1, width=width)
                 for i, item in enumerate(selected)]
        if len(items) == len(value):
            return items
        return {'section': _section(value, path), 'excerpt': items, 'complete': False}
    return value


def _pack_tables(value: Any, path: str, paths: list[str]) -> Any:
    """Reversible row encoding: identical column names occur only once."""
    if isinstance(value, list):
        if len(value) >= 6 and isinstance(value[0], dict) and value[0]:
            columns = list(value[0])
            if all(isinstance(row, dict) and set(row) == set(columns) for row in value):
                constants={key:deepcopy(value[0][key]) for key in columns
                           if all(digest(row[key])==digest(value[0][key]) for row in value[1:])}
                columns=[key for key in columns if key not in constants]
                paths.append(path)
                return {'columns': columns, 'rows': [[deepcopy(row[key]) for key in columns] for row in value],
                        'constants':constants}
        return [_pack_tables(item, _pointer(path, i), paths) for i, item in enumerate(value)]
    if isinstance(value, dict):
        return {key: _pack_tables(item, _pointer(path, key), paths) for key, item in value.items()}
    return value


class ResultDelivery:
    """One task-scoped delivery service; no independent result database or cache."""

    def __init__(self, runtime, *, counter=None, budget=None, authorize_result=None):
        from . import ContextPolicy, TokenCounter
        self.runtime = runtime
        self.counter = counter or TokenCounter()
        self.policy = getattr(budget, 'policy', None) or ContextPolicy()
        self.budget = budget
        self.authorize_result = authorize_result
        self._admission_lock = RLock()
        self._last_admission_refusal = None

    def admission_refused(self, capability, arguments, error, *, run_id=None, idempotency_key=None):
        """Retain one private unexecuted request for the owning turn controller.

        No journal receipt or model-visible reference is invented. A subsequent
        admitted call invalidates this candidate; the controller owns the
        durable, once-only recovery decision and the gate still rechecks rights.
        """
        if (error.code != 'context_result_budget_exceeded'
                or error.details.get('phase') != 'context_admission'
                or error.details.get('handler_executed') is not False):
            return
        revision = error.details.get('observation_revision')
        if type(revision) is not int or revision < 0:
            return
        with self._admission_lock:
            self._last_admission_refusal = {'refusal_id': uuid4().hex, 'capability': capability,
                'arguments': deepcopy(arguments), 'run_id': run_id, 'idempotency_key': idempotency_key,
                'observation_revision': revision, 'handler_executed': False, 'call_allocated': False}

    def admission_started(self):
        with self._admission_lock:
            self._last_admission_refusal = None

    def recovery_candidate(self):
        with self._admission_lock:
            candidate = self._last_admission_refusal
            if candidate is None or not hasattr(self.budget, 'snapshot'):
                return None
            current = self.budget.snapshot()
            if (current.observation_revision <= candidate['observation_revision']
                    or current.result_limit < MINIMUM_DELIVERY_TOKENS):
                return None
            return {**deepcopy(candidate), 'current_observation_revision': current.observation_revision,
                'result_limit': current.result_limit}

    def _limit(self) -> int:
        if self.budget is not None:
            active=_ACTIVE_DELIVERY.get()
            if (active is not None and active[0] is self and not active[3].get('closed')
                    and hasattr(self.budget,'reserve')):
                # This call already owns reply space. Available space excludes
                # that reservation; consulting it again would make a reader
                # reject its own allowance near the context boundary. Re-read
                # this exact reservation so a concurrent SDK update can still
                # reduce it, without borrowing another call's allocation.
                owned=self.budget.reserve(active[1]).result_limit
                return max(0,min(owned,active[2],self.policy.max_single_tool_tokens))
            value = self.budget.snapshot() if hasattr(self.budget, 'snapshot') else self.budget()
            value = getattr(value, 'result_limit', value)
            if type(value) is int:
                return max(0, min(value, self.policy.max_single_tool_tokens))
        return self.policy.unknown_context_tool_tokens

    def _count(self, value):
        return self.counter.count(value)

    @staticmethod
    def _stamp(result,reservation):
        # A canonical call can be replayed several times. Correlate the exact
        # delivered copy, never all copies sharing its retained call_id.
        metadata=result.delivery or {'schema_version':1,'mode':'verbatim','complete':True}
        return replace(result,delivery={**metadata,'context_delivery_id':reservation})

    def _wire_count(self, value):
        # MCP retains both content and structuredContent for existing clients.
        # Count both, including JSON-string escaping, rather than assuming the
        # native host will discard a duplicate before constructing its prompt.
        text = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        return self._count({'content': [{'type': 'text', 'text': text}],
                            'structuredContent': value, 'isError': value.get('ok') is False})

    def _load(self, identifier: str) -> tuple[dict, Result]:
        if not isinstance(identifier, str) or not re.fullmatch('[a-f0-9]{32}', identifier):
            raise StoreError('result_unavailable', 'Le résultat demandé est indisponible.')
        row = self.runtime.store.get_call(identifier)
        if row['result'] is None or row['status'] not in ('completed', 'failed'):
            raise StoreError('result_not_completed', 'Ce résultat n’est pas encore disponible.')
        if row['capability'] == 'harness.read_result':
            raise StoreError('result_reference_required', 'Utilisez la référence du résultat original.')
        result = Result.from_dict(row['result'])
        if self.authorize_result is not None:
            result = self.authorize_result(row, result)
        else:
            capability = self.runtime.registry.get(row['capability'])
            if capability.permission not in self.runtime.grants and '*' not in self.runtime.grants:
                raise StoreError('permission_denied', 'La lecture de ce résultat n’est plus autorisée.')
            guard = capability.execution_guard
            if guard is not None:
                with guard(deepcopy(row['arguments'])):
                    pass
            projection = getattr(self.runtime, 'delivery_projection', None)
            if projection is not None:
                result = projection(row['capability'], deepcopy(row['arguments']), result)
        return row, result

    def begin(self):
        """Reserve reply space before admitting any source or modifying handler."""
        reservation = None
        revision = None
        if hasattr(self.budget, 'reserve'):
            reservation = uuid4().hex
            capacity = self.budget.reserve(reservation)
            limit = capacity.result_limit
            revision = capacity.observation_revision
        else:
            limit = self._limit()
        if limit<MINIMUM_DELIVERY_TOKENS:
            if reservation is not None:self.budget.release(reservation)
            raise StoreError('context_result_budget_exceeded',
                'Le contexte doit être compacté avant cet appel. Aucune analyse ni modification n’a été exécutée.',
                details={'phase':'context_admission','handler_executed':False,
                         'observation_revision':revision,
                         'minimum_delivery_tokens':MINIMUM_DELIVERY_TOKENS})
        return _ACTIVE_DELIVERY.set((self,reservation,limit,{'committed':False, 'closed':False}))

    def admit_prepared(self):
        """Share only the current, uncommitted model envelope with backend work.

        Prepared operations keep their own runtime receipts, but the coordinator
        delivers their summary inside its parent result. Reserving each receipt
        again would charge content that never enters the model context. A later
        standalone invocation must instead acquire its own normal reservation.
        """
        active = _ACTIVE_DELIVERY.get()
        if (active is None or active[0] is not self or active[3]['committed']
                or active[3].get('closed')):
            return False
        if self._limit() < MINIMUM_DELIVERY_TOKENS:
            raise StoreError('context_result_budget_exceeded',
                'Le contexte doit être compacté avant cet appel. Aucune analyse ni modification n’a été exécutée.',
                details={'phase': 'context_admission', 'handler_executed': False,
                         'minimum_delivery_tokens': MINIMUM_DELIVERY_TOKENS})
        return True

    def check_prepared_result(self, name, result):
        """Keep the same current-authority check without a model delivery charge."""
        result = self.materialize_retained(result)
        self._recheck_delivery(name, result)
        return result

    def end(self,token,delivered=None):
        """Release an unconsumed reservation in its original asynchronous context."""
        current=_ACTIVE_DELIVERY.get()
        try:
            if isinstance(delivered,Result) and delivered.call_id:
                # A concurrent successful admission may finish after another
                # refusal. Do not replay an operation from an obsolete view.
                self.admission_started()
            if current is not None and current[0] is self and current[1] is not None:
                if isinstance(delivered,Result) and not current[3]['committed']:
                    from . import ContextBudgetError
                    stamped=self._stamp(delivered,current[1])
                    try:
                        self.budget.commit(current[1],self._wire_count(stamped.to_dict()))
                        delivered.delivery=stamped.delivery
                    except ContextBudgetError:pass
                self.budget.release(current[1])
        finally:
            if current is not None and current[0] is self:
                # Child tasks inherit ContextVars. A copied context must never
                # reuse an envelope after its owning delivery has completed.
                current[3]['closed'] = True
            _ACTIVE_DELIVERY.reset(token)

    @staticmethod
    def _semantic_view(result):
        value=result.to_dict()
        # Replayed/cached flags and current replay warnings are presentation
        # facts. They cannot alter the immutable observed content's identity.
        return {key:value.get(key) for key in ('ok','data','error','evidence_ids','methodology')}

    def _recheck_delivery(self,name,result):
        """Close the authority race after projection/counting, before commit."""
        if name=='harness.read_result':
            if not result.ok:
                # A denied/invalid journal read has no successful original view
                # to compare; retain its precise failure rather than trying to
                # dereference the reader's own audit call.
                return
            page=result.data
            if not isinstance(page,dict) or not isinstance(page.get('result_id'),str):
                raise StoreError('result_reference_required','La relecture doit identifier son résultat original.')
            _,current=self._load(page['result_id'])
            if page.get('evidence_id') is not None:
                if page['evidence_id'] not in current.evidence_ids:
                    raise StoreError('result_evidence_scope_denied','Cette observation ne fait plus partie du résultat accessible.')
            elif page.get('view_sha256')!=digest(current.to_dict()):
                raise StoreError('result_view_changed','Le périmètre accessible a changé pendant la lecture ; reprenez la lecture sous vos droits actuels.')
            return
        if not result.call_id:
            return
        try:
            _,current=self._load(result.call_id)
        except StoreError as error:
            # Runtime admission failures can have a rejection identifier but
            # no completed call row. Retain that real failure, never synthesize
            # a missing-result error in its place.
            if not result.ok and error.code in ('result_unavailable','result_not_completed'):
                return
            raise
        if digest(self._semantic_view(current))!=digest(self._semantic_view(result)):
            raise StoreError('result_view_changed','Le résultat accessible a changé pendant la livraison ; relisez le reçu conservé.')

    def materialize_retained(self, result):
        """Resolve a storage descriptor through the same authorized receipt reader."""
        if (isinstance(result.data, dict) and result.data.get('format') == 'stored_result'
                and isinstance(result.delivery, dict) and result.delivery.get('mode') == 'stored'):
            reference = result.data.get('reference')
            if (result.delivery.get('original_retained') is not True or not isinstance(reference, dict)
                    or reference.get('result_id') != result.call_id
                    or result.delivery.get('result_id') != result.call_id):
                raise StoreError('result_reference_required', 'La référence du reçu conservé ne peut pas être vérifiée.')
            row, canonical = self._load(result.call_id)
            if (reference.get('journal_sha256') != digest(row['result'])
                    or result.delivery.get('journal_sha256') != reference['journal_sha256']):
                raise StoreError('result_view_changed', 'Le reçu conservé ne correspond plus à sa référence.')
            # Core storage descriptors are transport views, not replacement
            # business receipts. Materialize the currently authorized original
            # before budgeting and recheck it again after projection as usual.
            warnings = list(canonical.warnings)
            for warning in result.warnings:
                if warning not in warnings:
                    warnings.append(warning)
            result = replace(canonical, replayed=result.replayed, cached=result.cached,
                             warnings=warnings)
        return result

    def project(self, name: str, arguments: dict, result: Result) -> Result:
        """Use the admitted reservation across the asynchronous/thread boundary."""
        result = self.materialize_retained(result)
        active=_ACTIVE_DELIVERY.get()
        guarded=active is not None and active[0] is self and not active[3].get('closed')
        reservation=active[1] if guarded else None
        if hasattr(self.budget,'reserve'):
            if reservation is None:reservation=uuid4().hex
            limit=self.budget.reserve(reservation).result_limit
            if guarded:limit=min(limit,active[2])
        else:
            limit=min(active[2],self._limit()) if guarded else self._limit()
        try:
            projected = self._project(name, arguments,self._stamp(result,reservation) if reservation else result,limit)
            if result.call_id:projected=deepcopy(projected)
            estimate=self._wire_count(projected.to_dict()) if reservation is not None else None
            self._recheck_delivery(name,result)
            if reservation is not None:
                self.budget.commit(reservation,estimate)
                if guarded:active[3]['committed']=True
            return projected
        except Exception as error:
            if reservation is not None and not guarded:
                self.budget.release(reservation)
            from . import ContextBudgetError
            if isinstance(error,ContextBudgetError):
                raise StoreError('context_result_budget_exceeded',
                    'La place disponible a changé ; compactez le contexte avant de poursuivre cette lecture.') from None
            raise

    def _fitting_projection(self, build, limit):
        """Fit useful content before decorating its deferred sections.

        Optional key previews cannot justify a lower-information width. Each
        builder projects an immutable receipt and never executes a capability.
        """
        previews = _SECTION_PREVIEWS.get()
        token = _SECTION_PREVIEWS.set(False)
        try:
            critical = build()
            if self._wire_count(critical.to_dict()).value > limit:
                return None
        finally:
            _SECTION_PREVIEWS.reset(token)
        if previews:
            decorated = build()
            if self._wire_count(decorated.to_dict()).value <= limit:
                return decorated
        return critical

    def _project(self, name: str, arguments: dict, result: Result, limit: int) -> Result:
        if limit < 256:
            raise StoreError('context_result_budget_exceeded',
                             'Le contexte doit être compacté avant la lecture du résultat conservé.')
        original = result.to_dict()
        measured = self._wire_count(original)
        file_sections = []
        structured = result.data
        structured_encoding = ('tool-result-structured-v1' if isinstance(result.data, dict)
                               and result.data.get('format') == 'tool_result' else 'file-result-structured-v1')
        if (name != 'harness.read_result' and result.call_id and isinstance(result.data,dict)
                and result.data.get('format') in ('file_result', 'tool_result')
                and isinstance(result.data.get('data'),dict) and isinstance(result.data.get('meta'),dict)):
            for key in ('text','legacy_summary'):
                text=result.data.get(key)
                if isinstance(text,str) and len(text)>(0 if structured_encoding == 'tool-result-structured-v1' else 1024):
                    file_sections.append({**_section(text,_pointer('/data',key)),
                        'sha256':hashlib.sha256(text.encode('utf-8')).hexdigest(),
                        'representation':'retained_legacy_text','available_via':'harness_read_result'})
            if file_sections:
                omitted={section['path'].rsplit('/',1)[1] for section in file_sections}
                structured={key:deepcopy(value) for key,value in result.data.items() if key not in omitted}
        if measured.value <= limit and not file_sections:
            return result
        if name == 'harness.read_result':
            raise StoreError('context_result_budget_exceeded',
                             'La place disponible a changé ; compactez le contexte avant de poursuivre cette lecture.')
        if not result.call_id:
            raise StoreError('result_reference_unavailable',
                             'Ce résultat volumineux ne dispose pas de référence durable.')
        row, canonical_view = self._load(result.call_id)
        # Delivery-only replay flags and replay warnings are not journal fields.
        # Pages always fingerprint the same current-authority journal view.
        view_hash = digest(canonical_view.to_dict())
        reference = {'schema_version': 1, 'mode': 'progressive', 'complete': False,
            'result_id': result.call_id, 'journal_sha256': digest(row['result']),
            'view_sha256': view_hash, 'original_tokens': measured.value,
            'token_method': measured.method, 'token_count_exact': measured.exact,
            'token_limit': limit, 'reader': 'harness_read_result',
            'read_arguments': {'result_id': result.call_id, 'view_sha256': view_hash},
            'source_reexecuted_on_read': False, 'observation_time_unchanged': True,
            'sections': [_section(result.data,'/data')],
            'instruction': 'Partial view: read required /data and /methodology sections.'}
        if isinstance(result.delivery,dict) and 'context_delivery_id' in result.delivery:
            reference['context_delivery_id']=result.delivery['context_delivery_id']

        def current_reference():
            # Rebuild our own optional descriptor under the current preview
            # policy; never prune fields from the client's business payload.
            return {**reference,'sections':[_section(result.data,'/data')]}
        if name == 'harness.capabilities' and canonical_view.ok and isinstance(canonical_view.data,dict):
            from harness.transports.controls import CATALOG_PAGE_LIMIT
            from harness.transports.tool_names import CATALOG_METADATA_FIELDS
            catalogue=canonical_view.data
            items=catalogue.get('items')
            if isinstance(items,list):
                if all(isinstance(item,dict) and set(item)==set(CATALOG_METADATA_FIELDS) for item in items):
                    paths=[]
                    compact=_pack_tables(catalogue,'/data',paths)
                    complete_index=replace(result,data=compact,delivery={**reference,
                        'mode':'compact','complete':True,'encoding':'json-row-tables-v1','table_paths':paths})
                    # A complete compact index is already exact routing. Keep
                    # it when it fits instead of regressing full discovery to
                    # an eight-tool prefix merely because verbose rows did not.
                    if self._wire_count(complete_index.to_dict()).value<=limit:
                        return complete_index
                # Routing is a control-plane fact, not a schema excerpt. Deliver
                # the exact visible tool metadata before optional descriptions;
                # the native MCP already advertises the input argument schema.
                # Positional rows retain every field without repeating keys.
                rows=[[deepcopy(item[field]) for field in CATALOG_METADATA_FIELDS]
                      for item in items[:CATALOG_PAGE_LIMIT]]
                headers={key:deepcopy(catalogue[key]) for key in ('schema_version','catalog_version',
                    'total','selected_total','next_offset','unchanged') if key in catalogue}
                routes_reference={key:value for key,value in reference.items()
                    if key not in ('original_tokens','token_method','token_count_exact','sections',
                        'read_arguments','token_limit','source_reexecuted_on_read',
                        'observation_time_unchanged','instruction','journal_sha256')}
                for count in range(len(rows),0,-1):
                    routes={'schema_version':1,'source_path':'/data/items',
                        'offset':arguments.get('offset',0),
                        'fields':list(CATALOG_METADATA_FIELDS),'items':rows[:count],
                        'truncated':count<len(items)}
                    candidate=replace(result,data=headers,methodology=None,
                        evidence_ids=result.evidence_ids[:1],warnings=result.warnings[:2],
                        delivery={**routes_reference,'catalog_routes':routes})
                    if self._wire_count(candidate.to_dict()).value<=limit:
                        return candidate
        if file_sections:
            reference.update(encoding=structured_encoding,structured_complete=False,
                structured_scope='/data',legacy_sections=file_sections,
                instruction='Use the typed data, blocks and provenance. Read retained legacy text only when needed.')
            candidate=replace(result,data=structured,delivery={**reference,'mode':'structured',
                'structured_complete':True})
            cost=self._wire_count(candidate.to_dict()).value
            if cost<=limit and (cost<measured.value or structured_encoding == 'tool-result-structured-v1'):
                return candidate
            if measured.value<=limit:
                return result
            # File data is an already typed backend receipt. Preserve its exact
            # useful cells, measurements and provenance before shortening the
            # repeated methodological accompaniment; its full paths remain
            # readable from the same immutable, authorized result.
            for width in (12,6,2,0,-1):
                def build_structured(width=width):
                    methodology=(_excerpt(result.methodology,'/methodology',width=width)
                        if width>0 else _routing(result.methodology,'/methodology',width=0))
                    if width<0 and isinstance(result.methodology,dict):
                        methodology={'section':_section(result.methodology,'/methodology'),'complete':False}
                        for key in ('phase','claims_supported','business_correctness_certified',
                                    'human_decisions_unchanged','capitalization_permission',
                                    'proactive_proposals_allowed','new_user_request_required','analytical_disposition'):
                            if key in result.methodology:methodology[key]=deepcopy(result.methodology[key])
                        if 'review' in result.methodology:
                            methodology['review']=_review_excerpt(result.methodology['review'],'/methodology/review',width=0)
                        if 'catalog_freshness' in result.methodology:
                            methodology['catalog_freshness']=_freshness_excerpt(
                                result.methodology['catalog_freshness'],'/methodology/catalog_freshness',width=0)
                        if isinstance(result.methodology.get('investigation'),dict):
                            methodology['investigation'] = _investigation_excerpt(
                                result.methodology['investigation'], '/methodology/investigation')
                    if result.methodology is None:methodology=None
                    return replace(result,data=structured,methodology=methodology,
                        delivery={**current_reference(),'mode':'structured','structured_complete':True,
                                  'methodology_complete':result.methodology is None})
                candidate=self._fitting_projection(build_structured,limit)
                if candidate is not None:
                    return candidate

        def described(candidate):
            enriched = replace(candidate, delivery={**candidate.delivery,
                'sections': [_section(result.data, '/data', describe_fields=True)]})
            return enriched if self._wire_count(enriched.to_dict()).value <= limit else candidate

        packed_paths = []
        # The tool-result contract already uses positional SQL rows. Packing
        # its structural containers would turn blocks/searches into objects,
        # invalidating client-side contract readers. Use exact typed pages
        # rather than a second, implicitly decoded result contract.
        packed = (structured if isinstance(structured, dict) and structured.get('format') == 'tool_result'
                  else _pack_tables(structured, '/data', packed_paths))
        if packed_paths:
            candidate = replace(result, data=packed, delivery={**reference,
                'mode': 'compact', 'complete': not bool(file_sections),
                'encoding': structured_encoding if file_sections else 'json-row-tables-v1',
                **({'structured_complete':True,'table_encoding':'json-row-tables-v1'} if file_sections else {}),
                'table_paths': packed_paths})
            if self._wire_count(candidate.to_dict()).value <= limit:
                return described(candidate)
        for width in (12, 6, 2, 0):
            def build_excerpt(width=width):
                data = (_excerpt(structured, '/data', width=width) if width else
                        {'section': _section(result.data, '/data'), 'complete': False})
                if not width and isinstance(result.data,dict):
                    data.update({key:deepcopy(value) for key,value in result.data.items()
                        if not isinstance(value,(dict,list)) and len(str(value))<=100})
                    data.update({key:_routing(result.data[key],_pointer('/data',key),width=width)
                                 for key in _METHOD_HEADERS if key in result.data})
                candidate = replace(result, data=data,
                    methodology=(_excerpt(result.methodology, '/methodology', width=width)
                                 if result.methodology is not None and width else
                                 _routing(result.methodology,'/methodology',width=width) if result.methodology is not None else None),
                    warnings=deepcopy(result.warnings[:4]) if width else [],
                    evidence_ids=result.evidence_ids[:4], delivery=current_reference())
                if result.error is not None:
                    candidate.error = Failure(result.error.code, result.error.message[:384],
                        result.error.retryable, _excerpt(result.error.details, '/error/details', width=width))
                return candidate
            candidate=self._fitting_projection(build_excerpt,limit)
            if candidate is not None:
                return described(candidate)
        # Repeated methodology headers can themselves exceed the allowance.
        # Their canonical paths remain available even when no executable offer
        # can fit safely beside the immutable receipt references.
        data = {'section': {'path': '/data'}, 'complete': False}
        if isinstance(result.data, dict):
            for key in ('ok', 'status'):
                value = result.data.get(key)
                if key in result.data and not isinstance(value, (dict, list)) and len(str(value)) <= 160:
                    data[key] = deepcopy(value)
        methodology = None
        if result.methodology is not None:
            methodology = {'section': {'path': '/methodology'}, 'complete': False}
            if isinstance(result.methodology, dict):
                for key in ('phase', 'business_correctness_certified', 'human_decisions_unchanged',
                            'capitalization_permission', 'proactive_proposals_allowed'):
                    value = result.methodology.get(key)
                    if key in result.methodology and not isinstance(value, (dict, list)) and len(str(value)) <= 160:
                        methodology[key] = deepcopy(value)
                if 'review' in result.methodology:
                    methodology['review'] = _review_excerpt(result.methodology['review'], '/methodology/review', width=0)
                if 'catalog_freshness' in result.methodology:
                    methodology['catalog_freshness']=_freshness_excerpt(
                        result.methodology['catalog_freshness'],'/methodology/catalog_freshness',width=0)
                if isinstance(result.methodology.get('analytical_disposition'),dict):
                    methodology['analytical_disposition']=_routing(
                        result.methodology['analytical_disposition'],'/methodology/analytical_disposition',width=0)
                if isinstance(result.methodology.get('investigation'),dict):
                    methodology['investigation'] = _investigation_excerpt(
                        result.methodology['investigation'], '/methodology/investigation')
        minimal_reference = {key: value for key, value in reference.items()
                             if key not in ('original_tokens', 'token_method', 'token_count_exact', 'sections')}
        measured=_measurement_excerpt(result.data,'/data')
        if measured is not None:
            # A larger review must not erase the outcome of the actual control
            # or turn a prepared, authorized offer into an opaque generic status.
            measured_methodology=deepcopy(methodology)
            if isinstance(result.methodology,dict) and isinstance(result.methodology.get('capitalization'),dict):
                measured_methodology['capitalization']=_capitalization_excerpt(
                    result.methodology['capitalization'],'/methodology/capitalization')
            candidate=replace(result,data=measured,methodology=measured_methodology,
                evidence_ids=result.evidence_ids[:1],warnings=[],delivery=minimal_reference)
            if self._wire_count(candidate.to_dict()).value<=limit:return described(candidate)
            # At the smallest allowance retain real states and exact section
            # addresses. An offer too large to route inline must be read first.
            compact_methodology=({'section':{'path':'/methodology'},'complete':False}
                if result.methodology is not None else None)
            if isinstance(result.methodology,dict) and isinstance(result.methodology.get('investigation'),dict):
                compact_methodology['investigation'] = _investigation_excerpt(
                    result.methodology['investigation'], '/methodology/investigation')
            if isinstance(result.methodology,dict) and isinstance(result.methodology.get('analytical_disposition'),dict):
                compact_methodology['analytical_disposition']=_guidance_fields(
                    result.methodology['analytical_disposition'],'/methodology/analytical_disposition',
                    ('kind','relation_proposal_eligible','amount_or_requested_period_verified'),limit=256)
            candidate=replace(result,data=_measurement_excerpt(result.data,'/data',compact=True),
                methodology=compact_methodology,
                evidence_ids=result.evidence_ids[:1],warnings=[],delivery=minimal_reference)
            if self._wire_count(candidate.to_dict()).value<=limit:return described(candidate)
        candidate = replace(result, data=data, methodology=methodology, evidence_ids=result.evidence_ids[:1],
                            warnings=[], delivery=minimal_reference)
        if result.error is not None:
            candidate.error = Failure(result.error.code, result.error.message[:96], result.error.retryable,
                                      {'section': {'path': '/error/details'}, 'complete': False})
        if self._wire_count(candidate.to_dict()).value <= limit:
            return described(candidate)
        raise StoreError('context_result_budget_exceeded',
                         'La place disponible ne permet pas de livrer la référence du résultat.')

    def read(self, arguments: dict, context=None) -> dict:
        row, result = self._load(arguments.get('result_id'))
        root = result.to_dict()
        evidence_id=arguments.get('evidence_id')
        observation_hash=None
        if evidence_id is not None:
            from .observations import read_observation
            root,observation_hash=read_observation(self.runtime.store,result,evidence_id)
        view_hash = digest(root)
        if arguments.get('view_sha256') not in (None, view_hash):
            raise StoreError('result_view_changed',
                             'Le périmètre accessible a changé ; reprenez la lecture à sa racine.')
        path = arguments.get('path', '')
        if not isinstance(path, str) or len(path) > 4096 or path and not path.startswith('/'):
            raise StoreError('invalid_result_path', 'Utilisez un chemin JSON Pointer valide.')
        value = root
        for encoded in path.split('/')[1:] if path else ():
            if re.search(r'~(?![01])', encoded):
                raise StoreError('invalid_result_path', 'Le chemin demandé est invalide.')
            part = encoded.replace('~1', '/').replace('~0', '~')
            try:
                if isinstance(value, dict):
                    value = value[part]
                elif isinstance(value, list) and re.fullmatch(r'0|[1-9][0-9]*', part):
                    value = value[int(part)]
                else:
                    raise KeyError(part)
            except (KeyError, IndexError, ValueError):
                raise StoreError('result_path_unavailable', 'Cette section n’est pas disponible.') from None
        offset, requested = arguments.get('offset', 0), arguments.get('limit', 200)
        if type(offset) is not int or offset < 0 or type(requested) is not int or not 1 <= requested <= 16384:
            raise StoreError('invalid_result_page', 'Les bornes de lecture sont invalides.')
        fields = arguments.get('fields')
        if fields is not None and (not isinstance(fields, list) or len(fields) > 32
                or any(not isinstance(field, str) or len(field) > 512 for field in fields)):
            raise StoreError('invalid_result_fields', 'La sélection des champs est invalide.')
        section = _section(value, path, describe_fields=True)
        size = section.get('size', 1)
        if offset > size:
            raise StoreError('invalid_result_page', 'La position dépasse la taille de cette section.')
        kind = section['kind']
        if kind == 'array':
            available_fields, field_coverage = _array_field_coverage(value)
            if field_coverage['object_rows']:
                section['field_coverage'] = field_coverage
            if fields is not None and any(field not in available_fields for field in fields):
                raise StoreError('result_field_unavailable',
                    'Un champ demandé n’a été observé dans aucune ligne ; consultez les champs disponibles ou lisez sans projection.',
                    details={'phase': 'result_projection', 'field_scope': 'entire_array',
                             'repair_policy': 'select_observed_fields_or_read_without_projection',
                             'next_action': _unprojected_read_action(arguments, path)})
        count = min(requested, size-offset, 200 if kind != 'string' else 16384)
        keys = list(value) if isinstance(value, dict) else None
        if fields is not None and keys is not None:
            if any(field not in value for field in fields):
                # A failed read bypasses successful-view reauthorization at
                # delivery. Its repair may contain only caller-known refs,
                # never newly observed source field names or source hashes.
                raise StoreError('result_field_unavailable',
                    'Un champ demandé est absent ; lisez le descripteur de cette section puis sélectionnez un champ observé.',
                    details={'phase': 'result_projection', 'section_path': path,
                             'repair_policy': 'select_observed_fields_or_read_without_projection',
                             'next_action': _unprojected_read_action(arguments, path)})
            keys = list(dict.fromkeys(fields))
            size = len(keys)
            if offset > size:
                raise StoreError('invalid_result_page', 'La position dépasse la sélection de champs.')
            count = min(requested, size-offset, 200)
        limit = self._limit()
        while True:
            missing_fields = []
            if keys is not None:
                content = {key: deepcopy(value[key]) for key in keys[offset:offset+count]}
            elif kind in ('array', 'string'):
                content = deepcopy(value[offset:offset+count])
                if fields is not None and kind == 'array':
                    if any(not isinstance(item, dict) for item in content):
                        raise StoreError('result_field_unavailable',
                            'Cette page contient des valeurs non structurées ; lisez sans projection de champs.',
                            details={'phase': 'result_projection',
                                     'repair_policy': 'read_without_projection',
                                     'next_action': _unprojected_read_action(arguments, path)})
                    for index, item in enumerate(content, start=offset):
                        absent = [field for field in dict.fromkeys(fields) if field not in item]
                        if absent:
                            missing_fields.append({'index': index, 'fields': absent})
                    content = [{field: item[field] for field in fields if field in item} for item in content]
            else:
                content = deepcopy(value) if offset == 0 else None
                count = 1 if offset == 0 else 0
            page = {'result_id': row['id'], 'view_sha256': view_hash,
                'journal_sha256': digest(row['result']), 'section': section,
                'offset': offset, 'returned': count, 'selection_size': size,
                'fields': fields, 'content': content,
                'next_offset': offset+count if offset+count < size else None,
                'complete': offset + count >= size,
                'source_reexecuted': False, 'observed_at': row['finished_at'],
                'observation_clock': 'original_runtime_call', 'freshness_rechecked': False}
            if fields is not None and kind == 'array':
                page['missing_fields'] = missing_fields
                if len(fields) > 8 and missing_fields:
                    page['missing_fields'] = [{'index': item['index'],
                        'field_indices': [fields.index(field) for field in item['fields']]}
                        for item in missing_fields]
                    page['missing_fields_encoding'] = 'indices_into_fields'
            if fields is not None:
                page['projection'] = {'complete': False, 'mode': 'selected_fields', 'preserves_absence': True}
            if evidence_id is not None:
                page.update(evidence_id=evidence_id,observation_sha256=observation_hash,
                    observed_at=root['collection'].get('observed_at'),
                    observation_clock='original_connector_observation')
            # Leave room for the runtime receipt and audit evidence envelope.
            if self._wire_count(Result(data=page).to_dict()).value <= max(128, limit-768):
                return page
            if count > 1:
                count = max(1, count//2)
                continue
            if kind in ('object', 'array'):
                # Field descriptions are navigation help, not the selected
                # value. Defer that optional help before deferring exact data.
                page['section'] = {key:item for key,item in _section(value,path).items()
                                   if key in ('path','kind','size','unit')}
                page['section']['field_descriptors_deferred'] = True
                if self._wire_count(Result(data=page).to_dict()).value <= max(128, limit-768):
                    return page
                page['section'].pop('item_fields_preview', None)
                if self._wire_count(Result(data=page).to_dict()).value <= max(128, limit-768):
                    return page
                page['section'] = section
            if fields is not None and kind == 'array' and missing_fields:
                # Long Unicode field names need appear only once. This lossless
                # index encoding leaves the selected field list unchanged.
                page['missing_fields'] = [{'index': item['index'],
                    'field_indices': [fields.index(field) for field in item['fields']]}
                    for item in missing_fields]
                page['missing_fields_encoding'] = 'indices_into_fields'
                page['section'] = {**section, 'field_coverage': {
                    'scope': 'entire_array', 'available_field_count': len(available_fields),
                    'field_lists_complete': False, 'read_without_projection_for_field_preview': True}}
                if self._wire_count(Result(data=page).to_dict()).value <= max(128, limit-768):
                    return page
            # A single nested value can itself exceed the allowance. Return its
            # address instead of truncating it or repeating a source query.
            children = []
            if keys is not None and count:
                key = keys[offset]
                children.append(_section(value[key], _pointer(path, key)))
            elif kind == 'array' and count:
                children.append(_section(value[offset], _pointer(path, offset)))
            if children:
                page.update(content=None, children=children, complete=False,
                            content_deferred=True)
                if self._wire_count(Result(data=page).to_dict()).value <= max(128, limit-768):
                    return page
                if kind in ('object', 'array'):
                    page['section'] = {key:item for key,item in _section(value,path).items()
                                       if key in ('path','kind','size','unit')}
                    page['section']['field_descriptors_deferred'] = True
                    if self._wire_count(Result(data=page).to_dict()).value <= max(128, limit-768):
                        return page
                    page['section'].pop('item_fields_preview', None)
                    if self._wire_count(Result(data=page).to_dict()).value <= max(128, limit-768):
                        return page
            if fields is not None:
                raise StoreError('context_result_budget_exceeded',
                    'La projection ne tient pas dans la place disponible ; sélectionnez moins de champs ou lisez un chemin imbriqué.',
                    details={'phase': 'result_projection', 'source_reexecuted': False,
                             'repair_policy': 'narrow_fields_or_read_nested_path'})
            raise StoreError('context_result_budget_exceeded',
                             'Cette section ne tient pas dans le budget de contexte disponible.')


def install_result_delivery(runtime, **options):
    """Install at composition time; model workers cannot replace this policy."""
    if getattr(runtime, 'model_delivery', None) is not None:
        return runtime.result_delivery
    delivery = ResultDelivery(runtime, **options)
    runtime.result_delivery = delivery
    runtime.model_delivery = delivery.project
    runtime.read_result = delivery.read
    return delivery
