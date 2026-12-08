"""Model-window budgets and atomic token reservations, independent of call quotas."""
from __future__ import annotations

from dataclasses import dataclass,field,replace
import hashlib
import json
from pathlib import Path
from threading import RLock

from .token_counting import BudgetCounter,TokenEstimate,serialized_value


def _tokens(value,*,positive=False):
    return type(value) is int and (1 if positive else 0)<=value<=2**53-1


def _native_catalog_model(profile,binding):
    selected=(binding or {}).get('selection') or {}
    identity=selected.get('model_id') or getattr(profile,'model',None)
    catalog=getattr(profile,'catalog',None)
    if catalog is None or not identity:return {}
    try:
        with Path(catalog).open('rb') as stream:raw=stream.read(4_000_001)
        if len(raw)>4_000_000:return {}
        values=json.loads(raw)
        return next((item for item in values.get('models',[]) if isinstance(item,dict)
            and item.get('id',item.get('slug'))==identity),{})
    except (OSError,ValueError,TypeError,AttributeError):return {}


def native_catalog_context_tokens(profile=None,binding=None,*,effective=True):
    """Read the selected native model's explicit raw/effective window.

    The SDK applies its declared percentage to context_window. Application
    budgets use that effective value; configuring the SDK keeps the raw value
    to avoid applying the percentage twice. No percentage is inferred when
    absent. max_context_window belongs to a different, unselected mode.
    """
    if type(effective) is not bool:raise ValueError('Effective window selection must be explicit')
    descriptor=_native_catalog_model(profile,binding)
    window=descriptor.get('context_window');normalized=descriptor.get('context_tokens')
    if not effective:
        return window if _tokens(window,positive=True) else normalized if _tokens(normalized,positive=True) else None
    if _tokens(normalized,positive=True):return normalized
    if not _tokens(window,positive=True):return None
    percent=descriptor.get('effective_context_window_percent')
    if percent is None:return window
    if type(percent) is not int or not 1<=percent<=100:return None
    resolved=window*percent//100
    return resolved if resolved>0 else None


def _model_token_metadata(profile,binding,model,field,*,binding_fields=(),catalog_fields=()):
    binding=binding or {};selected=binding.get('selection') or {}
    for name in binding_fields:
        if _tokens(binding.get(name),positive=True):return binding[name]
    identity=selected.get('model_id') or getattr(profile,'model',None)
    profile_matches=not selected.get('model_id') or not getattr(profile,'model',None) or selected['model_id']==profile.model
    descriptors=[model,getattr(profile,'model_descriptor',None) if profile_matches else None,
        binding.get('model_descriptor'),selected.get('model_descriptor')]
    for descriptor in descriptors:
        declared=descriptor.get('id',descriptor.get('slug',descriptor.get('model_id'))) if isinstance(descriptor,dict) else None
        if (isinstance(descriptor,dict) and (identity is None or declared is None or declared==identity)
                and _tokens(descriptor.get(field),positive=True)):
            return descriptor[field]
    if field=='context_tokens':return native_catalog_context_tokens(profile,binding)
    descriptor=_native_catalog_model(profile,binding)
    for key in (field,*catalog_fields):
        if _tokens(descriptor.get(key),positive=True):return descriptor[key]
    return None


def model_context_tokens(profile=None,binding=None,*,model=None):
    """Read explicit model metadata only; never infer a window from a name.

    Native Codex catalogues explicitly name their qualified window
    context_window; API descriptors retain context_tokens only.
    """
    return _model_token_metadata(profile,binding,model,'context_tokens',
        binding_fields=('model_context_limit','context_limit'),catalog_fields=('context_window',))


def model_input_tokens(profile=None,binding=None,*,model=None):
    """Read the model's independent declared input ceiling, when supplied."""
    return _model_token_metadata(profile,binding,model,'maximum_input_tokens',
        binding_fields=('model_input_limit',))


@dataclass(frozen=True)
class ContextPolicy:
    max_single_tool_tokens: int = 32768
    unknown_context_tool_tokens: int = 16384
    output_reserve_tokens: int = 4096
    safety_margin_tokens: int = 2048
    tool_response_reserve_tokens: int = 32768
    context_tokens: int | None = field(default=None,init=False)
    maximum_input_tokens: int | None = field(default=None,init=False)

    def __post_init__(self):
        for name in ('max_single_tool_tokens','unknown_context_tool_tokens','output_reserve_tokens',
                     'safety_margin_tokens','tool_response_reserve_tokens'):
            if not _tokens(getattr(self,name),positive=name in ('max_single_tool_tokens','unknown_context_tool_tokens')):
                raise ValueError('Context policy token limits must be explicit nonnegative integers')
        if self.unknown_context_tool_tokens>self.max_single_tool_tokens:
            raise ValueError('Unknown-window tool limit cannot exceed the configured ceiling')

    @property
    def max_tool_result_tokens(self):return self.max_single_tool_tokens

    @property
    def input_limit(self):
        limits=[]
        if self.context_tokens is not None:
            limits.append(max(0,self.context_tokens-self.output_reserve_tokens-self.safety_margin_tokens))
        if self.maximum_input_tokens is not None:
            limits.append(max(0,self.maximum_input_tokens-self.safety_margin_tokens))
        return min(limits) if limits else None

    @property
    def effective_tool_response_reserve_tokens(self):
        """Keep space for useful results without exhausting small model windows."""
        value=self.input_limit
        return self.tool_response_reserve_tokens if value is None else min(self.tool_response_reserve_tokens,value//4)

    @property
    def request_input_limit(self):
        value=self.input_limit
        return None if value is None else max(0,value-self.effective_tool_response_reserve_tokens)

    @classmethod
    def parse(cls,value=None):
        if value is None:return cls()
        if isinstance(value,cls):return value
        if not isinstance(value,dict):raise ValueError('context_policy must be an explicit policy object')
        value=dict(value)
        if value.get('context_tokens',False) is None:value.pop('context_tokens')
        if value.get('maximum_input_tokens',False) is None:value.pop('maximum_input_tokens')
        if 'max_tool_result_tokens' in value:
            if 'max_single_tool_tokens' in value and value['max_single_tool_tokens']!=value['max_tool_result_tokens']:
                raise ValueError('Conflicting tool token limits')
            value['max_single_tool_tokens']=value.pop('max_tool_result_tokens')
        if ('unknown_context_tool_tokens' not in value
                and _tokens(value.get('max_single_tool_tokens'),positive=True)):
            value['unknown_context_tool_tokens']=min(cls.unknown_context_tool_tokens,value['max_single_tool_tokens'])
        try:return cls(**value)
        except TypeError as exc:raise ValueError('Unknown context policy field') from exc

    def to_dict(self):
        return {name:getattr(self,name) for name in ('max_single_tool_tokens','unknown_context_tool_tokens',
            'output_reserve_tokens','safety_margin_tokens','tool_response_reserve_tokens')}

    @classmethod
    def from_model(cls,model=None,*,policy=None,output_tokens=None):
        base=cls.parse(policy)
        if output_tokens is not None and not _tokens(output_tokens,positive=True):
            raise ValueError('Output reservation requires an explicit positive token limit')
        resolved=replace(base,output_reserve_tokens=max(base.output_reserve_tokens,output_tokens or 0))
        object.__setattr__(resolved,'context_tokens',model_context_tokens(model=model))
        object.__setattr__(resolved,'maximum_input_tokens',model_input_tokens(model=model))
        return resolved

    @classmethod
    def from_binding(cls,profile,binding):
        binding=binding or {};selected=binding.get('selection') or {}
        base=cls.parse(binding.get('context_policy',binding.get('model_context_policy')))
        options=selected.get('model_options') or {}
        output=options.get('max_output_tokens',getattr(profile,'default_max_output_tokens',None))
        resolved=cls.from_model(policy=base,output_tokens=output)
        object.__setattr__(resolved,'context_tokens',model_context_tokens(profile,binding))
        object.__setattr__(resolved,'maximum_input_tokens',model_input_tokens(profile,binding))
        return resolved


@dataclass(frozen=True)
class DeliveryBudget:
    total: int | None
    available: int | None
    result_limit: int
    reserved: int
    used: int
    output_reserve: int
    safety_margin: int
    input_limit: int | None
    request_input_limit: int | None
    method: str
    exact: bool
    components: dict[str,int]
    reservation_id: str | None = None
    exhausted: bool = False
    observation_revision: int = 0


class ContextBudgetError(ValueError):
    code='context_budget_exceeded'


class TurnBudget:
    """One turn's shared reservation book; no limit on investigation call count."""
    def __init__(self,total=None,*,counter=None,policy=None):
        self.policy=ContextPolicy.parse(policy)
        if total is None:total=self.policy.context_tokens
        if total is not None and not _tokens(total,positive=True):raise ValueError('Invalid model context window')
        self.total=total;self.counter=counter or BudgetCounter()
        self._lock=RLock();self._components={};self._reservations={};self._committed={}
        self._compaction_commits=set()
        self._compaction_marked=False
        self._last_observed=None
        self.observation_revision=0
        self._input_floor=None

    def _count(self,value):
        estimate=value if isinstance(value,TokenEstimate) else self.counter.count(value)
        if not isinstance(estimate,TokenEstimate):raise ValueError('Counter must return TokenEstimate')
        return estimate

    def update(self,*,prompt=None,schemas=None,history=None,tools=None,anchor=None,observed_input_tokens=None):
        values={key:self._count(value) for key,value in {'prompt':prompt,'schemas':schemas,'history':history,
            'tools':tools,'anchor':anchor}.items() if value is not None}
        if observed_input_tokens is not None:
            if not _tokens(observed_input_tokens):raise ValueError('Invalid observed input token count')
            values['provider_input']=TokenEstimate(observed_input_tokens,'provider-reported-input',True)
        with self._lock:
            self._components.update(values)
            return self._snapshot()

    def _snapshot(self,*,reservation_id=None,result_limit=None):
        estimates=[value for key,value in self._components.items() if key!='provider_input']
        committed=[record[1] for record in self._committed.values()]
        counted=sum(item.value for item in estimates)
        floor=self._input_floor
        if floor is not None:counted=max(counted,floor.value)
        reported=self._components.get('provider_input')
        # Provider observations can arrive on a different channel from MCP
        # deliveries. Until inclusion is proved, new receipts are additional
        # context, even when the provider's previous input count is larger.
        used=max(counted,reported.value if reported else 0)+sum(item.value for item in committed)
        reserved=sum(self._reservations.values())
        limit=None if self.total is None else max(0,self.total-self.policy.output_reserve_tokens-self.policy.safety_margin_tokens)
        declared=self.policy.maximum_input_tokens
        if limit is not None and declared is not None:
            limit=min(limit,max(0,declared-self.policy.safety_margin_tokens))
        available=None if limit is None else max(0,limit-used-reserved)
        maximum=self.policy.unknown_context_tool_tokens if self.total is None else self.policy.max_single_tool_tokens
        allowance=maximum if available is None else min(maximum,available)
        active=estimates+committed
        if floor is not None and floor.value>=sum(item.value for item in estimates):active=[floor,*committed]
        if reported and reported.value>=counted:active=[reported,*committed]
        return DeliveryBudget(self.total,available,allowance if result_limit is None else result_limit,reserved,used,
            self.policy.output_reserve_tokens,self.policy.safety_margin_tokens,limit,
            None if limit is None else max(0,limit-min(self.policy.tool_response_reserve_tokens,limit//4)),
            '+'.join(sorted({item.method for item in active})) or 'unobserved-input',
            bool(active) and all(item.exact for item in active),
            {key:value.value for key,value in self._components.items()}|{'delivered_tools':sum(item.value for item in committed)}
                |({'native_input_floor':floor.value} if floor is not None else {}),
            reservation_id,available==0 if available is not None else False,self.observation_revision)

    def snapshot(self):
        with self._lock:return self._snapshot()

    def raise_input_floor(self,estimate):
        """Account for a native increment without resetting SDK history or receipts.

        An increment includes the newly supplied contracts and instructions,
        but cannot prove the size of SDK-owned history. It is only a monotone
        lower floor until a trusted provider context observation replaces it.
        Existing reservations and committed deliveries remain intact.
        """
        estimate=self._count(estimate)
        with self._lock:
            if self._input_floor is None or estimate.value>self._input_floor.value:
                self._input_floor=estimate
            return self._snapshot()

    def _trim_reservations(self):
        if self.total is not None and self._reservations:
            snapshot=self._snapshot()
            remaining=max(0,snapshot.input_limit-snapshot.used)
            if sum(self._reservations.values())>remaining:
                share=remaining//len(self._reservations)
                self._reservations={key:min(value,share) for key,value in self._reservations.items()}

    def observe_preflight(self,estimate,*,total=None):
        """Rebase a complete request exactly once, preserving estimate provenance."""
        estimate=self._count(estimate)
        if total is not None and not _tokens(total,positive=True):raise ValueError('Invalid model context window')
        with self._lock:
            if total is not None:self.total=total
            self._components={'input':estimate}
            self._input_floor=None
            self._committed.clear()
            self._compaction_commits.clear()
            self._compaction_marked=False
            self._last_observed=None
            self.observation_revision+=1
            self._trim_reservations()
            return self._snapshot()

    def mark_compaction(self):
        """Mark only receipts preceding the native compaction boundary."""
        with self._lock:
            if not self._compaction_marked:
                self._compaction_commits=set(self._committed)
                self._compaction_marked=True

    def observe(self,used_tokens,*,total=None,after_compaction=False):
        """Keep unacknowledged MCP receipts in addition to a native observation.

        A normal provider count does not prove that an independently delivered
        tool result was included. An observed post-compaction window can absorb
        only the receipts captured before that explicit SDK boundary.
        """
        if not _tokens(used_tokens):raise ValueError('Invalid observed context token count')
        if total is not None and not _tokens(total,positive=True):raise ValueError('Invalid model context window')
        if type(after_compaction) is not bool:raise ValueError('Compaction completion must be explicit')
        with self._lock:
            if total is not None:self.total=total
            compacted=after_compaction and self._compaction_marked
            # The first SDK count replaces our conservative estimate. Later
            # lower counts need an explicit compaction or complete-request
            # boundary; a delayed observation cannot free model capacity.
            if self._last_observed is not None and not compacted:
                used_tokens=max(used_tokens,self._last_observed)
            self._last_observed=used_tokens
            self._components={'input':TokenEstimate(used_tokens,'provider-reported-context',True)}
            self._input_floor=None
            if compacted:
                for identity in self._compaction_commits:self._committed.pop(identity,None)
                self._compaction_commits.clear()
                self._compaction_marked=False
            self.observation_revision+=1
            self._trim_reservations()
            return self._snapshot()

    def reserve(self,call_id,requested_tokens=None):
        return self.reserve_many([call_id],requested_tokens=requested_tokens)[call_id]

    def reserve_many(self,call_ids,requested_tokens=None):
        ids=list(call_ids)
        if len(set(ids))!=len(ids) or any(not isinstance(identity,str) or not identity or len(identity)>256 for identity in ids):
            raise ValueError('Reservation identities must be unique bounded call IDs')
        requested=self.policy.max_single_tool_tokens if requested_tokens is None else requested_tokens
        if not _tokens(requested):raise ValueError('Invalid tool token reservation')
        with self._lock:
            pending=[identity for identity in ids if identity not in self._reservations and identity not in self._committed]
            current=self._snapshot();maximum=current.result_limit
            share=maximum if current.available is None else min(maximum,current.available//max(1,len(pending)))
            for identity in pending:self._reservations[identity]=min(requested,share)
            return {identity:self._snapshot(reservation_id=identity,result_limit=self._reservations.get(identity,
                self._committed.get(identity,('',TokenEstimate(0,'committed',True)))[1].value)) for identity in ids}

    def commit(self,call_id,value):
        estimate=self._count(value)
        digest=hashlib.sha256(serialized_value(value).encode()).hexdigest() if not isinstance(value,TokenEstimate) else str(value)
        with self._lock:
            previous=self._committed.get(call_id)
            if previous is not None:
                if previous!=(digest,estimate):raise ContextBudgetError('A committed tool result cannot change')
                return self._snapshot()
            reserved=self._reservations.get(call_id)
            if reserved is None:raise ContextBudgetError('Tool result has no context reservation')
            if estimate.value>reserved:raise ContextBudgetError('Tool result exceeds its context reservation')
            current=self._snapshot()
            if current.input_limit is not None and current.used+current.reserved>current.input_limit:
                raise ContextBudgetError('Observed context no longer fits the reserved tool results')
            self._committed[call_id]=(digest,estimate)
            del self._reservations[call_id]
            return self._snapshot()

    def acknowledge_deliveries(self,delivery_ids):
        """Retire only exact copies proven included by a trusted native adapter.

        Runtime call IDs are not delivery IDs: cached/replayed copies can share
        a call while occupying separate model input. Unknown IDs and duplicate
        acknowledgements cannot retire reservations or a later delivery copy.
        """
        if (not isinstance(delivery_ids,(list,tuple)) or len(delivery_ids)>4096
                or any(not isinstance(identifier,str) or len(identifier)!=32
                       or any(c not in '0123456789abcdef' for c in identifier) for identifier in delivery_ids)):
            raise ValueError('Acknowledgements require bounded exact delivery identifiers')
        with self._lock:
            for identifier in set(delivery_ids):
                self._committed.pop(identifier,None)
                self._compaction_commits.discard(identifier)
            return self._snapshot()

    def release(self,call_id):
        with self._lock:
            self._reservations.pop(call_id,None)
            return self._snapshot()
