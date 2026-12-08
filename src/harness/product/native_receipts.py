"""Conservative acknowledgements at qualified native generation boundaries.

This adapter observes only native transport metadata. It never reads a journal,
executes a tool, invents a token window or interprets source-returned body IDs.
"""
from __future__ import annotations

import re

from .native_events import decode_mcp_result


_ID=re.compile(r'[a-f0-9]{32}\Z')
_MAX_DELIVERIES=4096


def accepted_context_observation(binding,payload,previous=None):
    """Validate a driver generation before rebasing or retiring exact copies."""
    value=payload.get('context_observation')
    provider=binding.get('provider')
    source={'codex':'codex.native.last','claude':'claude.native.message'}.get(provider)
    if not source or payload.get('source')!=source or not isinstance(value,dict):return None
    model=(binding.get('selection') or {}).get('model_id') or binding.get('effective_context_model_id')
    if (not model or any(value.get(key)!=expected for key,expected in (
            ('task_id',binding.get('task_id')),('binding_id',binding.get('binding_id')),
            ('provider',provider),('model_id',model)))
            or payload.get('model_id',model)!=model):return None
    sequence=value.get('sequence');generation=value.get('generation')
    if (type(sequence) is not int or not 1<=sequence<=_MAX_DELIVERIES
            or not isinstance(generation,str) or not 0<len(generation)<=256
            or any(ord(char)<32 for char in generation)):return None
    if previous and (sequence<=previous['sequence'] or generation==previous['generation']):return None
    result={'sequence':sequence,'generation':generation}
    if provider=='codex':
        thread=value.get('thread_id');count=value.get('cumulative_input_tokens')
        if (not isinstance(thread,str) or not 0<len(thread)<=256
                or type(count) is not int or not 0<=count<=2**53-1 or generation!=str(count)
                or previous and (thread!=previous['thread_id'] or count<=previous['cumulative_input_tokens'])):
            return None
        result.update(thread_id=thread,cumulative_input_tokens=count)
    return result


class NativeReceiptTracker:
    """Keep one complete observed generation of lag before acknowledging a copy.

    ``qualified`` is trusted host composition, never model configuration. Codex
    requires the qualified 0.167 protocol and increasing cumulative input usage.
    Claude uses distinct qualified assistant message IDs supplied by its driver.
    An absent/ambiguous signal simply retains the existing conservative charges.
    """
    def __init__(self,provider='codex',*,version=None,qualified=False):
        self.provider=provider
        self.qualified=(qualified is True and (provider=='claude' or
            provider=='codex' and version=='codex-cli 0.167.0'))
        self.status='awaiting_generation' if self.qualified else 'deferred_unqualified_protocol'
        self._pending=set()
        self._previous=set()
        self._completed=set()
        self._generations=set()
        self._last_input=None
        self._thread_id=None
        self.observation_position=None

    def completed(self,server,result):
        if not self.qualified or server!='harness':return
        payload=decode_mcp_result(result)
        if not isinstance(payload,dict) or type(payload.get('ok')) is not bool:return
        if isinstance(result,dict) and 'isError' in result:
            if type(result['isError']) is not bool or result['isError']==payload['ok']:return
        if any(not isinstance(payload.get(key),str) or not _ID.fullmatch(payload[key])
               for key in ('run_id','call_id')):return
        metadata=payload.get('delivery')
        if not isinstance(metadata,dict):return
        if metadata.get('mode')=='admission_refused':return
        identifier=metadata.get('context_delivery_id')
        if (not isinstance(identifier,str) or not _ID.fullmatch(identifier)
                or identifier in self._completed):return
        if len(self._completed)>=_MAX_DELIVERIES:
            self.status='deferred_tracking_capacity'
            return
        self._completed.add(identifier)
        self._pending.add(identifier)

    def _advance(self,generation):
        if generation in self._generations:return []
        if len(self._generations)>=_MAX_DELIVERIES:
            self.status='deferred_tracking_capacity'
            return []
        self._generations.add(generation)
        acknowledged=sorted(self._previous)
        self._previous=set(self._pending)
        self._pending.clear()
        self.status='acknowledged' if acknowledged else 'awaiting_next_generation'
        return acknowledged

    def observe(self,params):
        self.observation_position=None
        if not self.qualified or self.provider!='codex' or not isinstance(params,dict):return []
        thread=params.get('threadId')
        usage=params.get('tokenUsage')
        total=usage.get('total') if isinstance(usage,dict) else None
        count=total.get('inputTokens') if isinstance(total,dict) else None
        if (not isinstance(thread,str) or not 0<len(thread)<=256
                or type(count) is not int or not 0<=count<=2**53-1):
            self.status='deferred_generation_signal'
            return []
        if self._thread_id is not None and thread!=self._thread_id:
            self.status='deferred_foreign_generation'
            return []
        if self._last_input is not None and count<=self._last_input:
            self.status='awaiting_distinct_generation'
            return []
        self._thread_id=thread
        self._last_input=count
        acknowledged=self._advance(('codex',count))
        if self.status!='deferred_tracking_capacity':
            self.observation_position={'sequence':len(self._generations), 'thread_id':thread,
                'generation':str(count),'cumulative_input_tokens':count}
        return acknowledged

    def observe_generation(self,generation_id):
        self.observation_position=None
        if (not self.qualified or self.provider!='claude' or not isinstance(generation_id,str)
                or not 0<len(generation_id)<=256 or any(ord(c)<32 for c in generation_id)):
            return []
        if ('claude',generation_id) in self._generations:return []
        acknowledged=self._advance(('claude',generation_id))
        if self.status!='deferred_tracking_capacity':
            self.observation_position={'sequence':len(self._generations),'generation':generation_id}
        return acknowledged

    def context_observation(self,binding,model_id):
        """Closed ordering metadata for the server, never a model instruction."""
        if self.observation_position is None:return None
        return {**self.observation_position,'task_id':binding.get('task_id'),
            'binding_id':binding.get('binding_id'),'provider':self.provider,'model_id':model_id}
