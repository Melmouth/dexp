"""Native product telemetry contracts, distinct from standalone transcript tools."""
from __future__ import annotations

from copy import deepcopy

from .contracts import _array, _object, _FLAG, _TEXT


TOOLS = frozenset({'usage_session_cost','usage_report','usage_top_sessions','usage_refresh_cache'})
_NULL_TEXT = {'type':['string','null']}
_NUMBER = {'type':'number','minimum':0}
_NULL_NUMBER = {'type':['number','null'],'minimum':0}
_NULL_COUNT = {'type':['integer','null'],'minimum':0}


def product_usage_schema(tool=None):
    """Return the exact successful native operation, never a legacy format union."""
    short=tool.removeprefix('legacy.') if isinstance(tool,str) else None
    if short is not None and short not in TOOLS:
        return None
    usage=_object({'status':{'enum':['reported','partial','unavailable']},
        **{key:_NULL_COUNT for key in ('input_tokens','output_tokens','cached_input_tokens','reasoning_tokens')},
        'source':_NULL_TEXT,'observed_at':_NULL_NUMBER},
        ('status','input_tokens','output_tokens','cached_input_tokens','reasoning_tokens','source','observed_at'),closed=True)
    cost=_object({'status':{'enum':['reported','partial','estimated','unavailable']},
        'amount':_NULL_NUMBER,'currency':_NULL_TEXT,'source':_NULL_TEXT,
        'price_revision':{'type':['array','null'],'items':_TEXT},
        'by_currency':{'type':'object','additionalProperties':_NUMBER}},
        ('status','amount','currency','source','price_revision'),closed=True)
    scope=_object({'workspace_id':{'type':'string','minLength':1},
        'session_id':_NULL_TEXT,'account_id':_NULL_TEXT,'provider_instance_id':_NULL_TEXT},
        ('workspace_id','session_id','account_id','provider_instance_id'),closed=True)
    context=_object({'status':{'enum':['reported','unavailable','stale','compacting','awaiting_update']},
        'scope':{'enum':['conversation']},'used_tokens':_NULL_COUNT,'max_tokens':_NULL_COUNT,
        'compact_at_tokens':_NULL_COUNT,'source':_NULL_TEXT,'observed_at':_NULL_NUMBER,
        'threshold_source':_NULL_TEXT,'model_id':_TEXT,'task_id':_NULL_TEXT,
        'provider_instance_id':_TEXT,'preflight':{'type':'object'}},
        ('status','scope','used_tokens','max_tokens','compact_at_tokens','source','observed_at'),closed=True)
    window=_object({'label':_TEXT,'used_percent':_NUMBER,'window_minutes':_NUMBER,'resets_at':_NUMBER,
        'provider_instance_id':_TEXT,'account_id':_TEXT,'scope':{'enum':['account']},'observed_at':_NUMBER},
        ('label','provider_instance_id','account_id','scope','observed_at'),closed=True)
    quota=_object({'status':{'enum':['reported','unavailable']},'windows':_array(window),
        'scope':{'enum':['account']},'coverage':{'enum':['last_observed_account_snapshots']},
        'entitlement_inferred':{'enum':[False]},'observed_at':_NULL_NUMBER},
        ('status','windows','scope','coverage','entitlement_inferred','observed_at'),closed=True)
    period=_object({'days':{'type':'integer','minimum':0,'maximum':36600},
        'since':{'type':['number','null']},'until':{'type':'number'}},('days','since','until'),closed=True)
    session=_object({'session_id':_TEXT,'title':_NULL_TEXT,'usage':usage,'cost':cost,
        'inference_calls':_NULL_COUNT,'calls_coverage':{'enum':['api_requests_with_usage_receipts','unavailable']}},
        ('session_id','title','usage','cost','inference_calls','calls_coverage'),closed=True)
    properties={'format':{'enum':['product_usage']},'schema_version':{'type':'integer','enum':[1]},
        'tool':{'enum':[short] if short else sorted(TOOLS)},
        'scope_policy':{'enum':['current_actor_workspace_personal_activity','current_actor_current_conversation']},
        'presentation_version':{'type':'integer','enum':[2]},'context':context,'scope':scope,
        'usage':usage,'cost':cost,'quota':quota,'limits':_array(_TEXT),'limitations':_array(_TEXT)}
    required=['format','schema_version','tool','scope_policy','presentation_version','context','scope','usage','cost','quota','limits']
    if short!='usage_session_cost':
        properties['period']=period
        required.append('period')
    if short=='usage_report':
        properties.update(group_by={'enum':['day','project','both','none']},day_timezone={'enum':['UTC']},
            by_day=_array(_object({'day':_TEXT,'usage':usage,'cost':cost,'limits':_array(_TEXT)},
                                 ('day','usage','cost','limits'),closed=True)),
            by_project=_array(_object({'workspace_id':_TEXT,'usage':usage,'cost':cost},
                                     ('workspace_id','usage','cost'),closed=True)))
        required.append('group_by')
    elif short=='usage_top_sessions':
        properties.update(sessions=_array(session),sort_by={'enum':['cost','tokens','calls']},truncated=_FLAG,
            ranking_status={'enum':['partial','observed']},ranking_basis={'enum':['observed_measures_not_provider_invoice']},
            by_currency={'type':'object','additionalProperties':_array(session)})
        required.extend(('sessions','sort_by','truncated','ranking_status','ranking_basis'))
    elif short=='usage_refresh_cache':
        properties.update(status={'enum':['current']},cache={'enum':['authoritative_server_measurements_no_transcript_cache']},
                          invalidated_transcript_entries={'type':'integer','enum':[0]})
        required.extend(('status','cache','invalidated_transcript_entries'))
    if short is None:
        return {'oneOf':[product_usage_schema(name) for name in sorted(TOOLS)]}
    return deepcopy(_object(properties,required,closed=True))
