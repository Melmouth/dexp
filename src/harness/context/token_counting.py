"""Local token counting with an explicit boundary between exact and estimated."""
from __future__ import annotations

from dataclasses import asdict,dataclass,is_dataclass
import json
import math
from threading import RLock
from typing import Callable


@dataclass(frozen=True)
class TokenEstimate:
    value: int
    method: str
    exact: bool

    def __post_init__(self):
        if type(self.value) is not int or self.value<0 or type(self.exact) is not bool:
            raise ValueError('Invalid token estimate')
        if not isinstance(self.method,str) or not 1<=len(self.method)<=160:
            raise ValueError('Token counting method must be explicit')


def serialized_value(value):
    """Count text verbatim and structured values as canonical JSON, never repr."""
    if isinstance(value,str):return value
    if is_dataclass(value) and not isinstance(value,type):value=asdict(value)
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


_TOKENIZERS={}
_LOCK=RLock()


def register_tokenizer(model_id:str,encode:Callable,*,method:str):
    """Trusted local composition only; configuration cannot import arbitrary code.

    The callback must use the selected model's qualified, locally available
    tokenizer. This function never installs a package or downloads vocabulary.
    Exactness concerns the supplied serialized value, not hidden provider framing.
    """
    if (not isinstance(model_id,str) or not model_id or len(model_id)>256
            or not callable(encode) or not isinstance(method,str) or not 1<=len(method)<=140):
        raise ValueError('Invalid local tokenizer registration')
    with _LOCK:_TOKENIZERS[model_id]=(encode,method)


class BudgetCounter:
    """Provider-independent count(value) port; no token-count API or source IO."""
    def __init__(self,model_id=None,*,tokenizer=None,method=None):
        self.model_id=model_id
        if tokenizer is not None and not callable(tokenizer) and not callable(getattr(tokenizer,'encode',None)):
            raise ValueError('A tokenizer must be a trusted local callable')
        if tokenizer is not None and (not isinstance(model_id,str) or not model_id):
            raise ValueError('Exact tokenizers require an explicit model identity')
        if method is not None and (not isinstance(method,str) or not 1<=len(method)<=140):
            raise ValueError('Invalid tokenizer method')
        with _LOCK:registered=_TOKENIZERS.get(model_id)
        self._tokenizer=(tokenizer if callable(tokenizer) else tokenizer.encode) if tokenizer is not None else registered[0] if registered else None
        self._method=method or (registered[1] if registered else 'configured-local-tokenizer')

    def count(self,value)->TokenEstimate:
        text=serialized_value(value)
        if self._tokenizer is not None:
            try:
                encoded=self._tokenizer(text)
                count=encoded if type(encoded) is int else len(encoded)
                if type(count) is not int or count<0:raise ValueError('Invalid local tokenizer result')
                return TokenEstimate(count,self._method,True)
            except Exception:
                # Never substitute a success-shaped exact count on tokenizer
                # failure, and never expose text or tokenizer exception details.
                return self._estimated(text,'utf8-conservative-estimate:tokenizer-unavailable')
        return self._estimated(text,'utf8-conservative-estimate:no-qualified-tokenizer')

    @staticmethod
    def _estimated(text,method):
        # Intentionally conservative for unknown tokenizers, including JSON,
        # SQL, Unicode and opaque identifiers. This is an estimate, not a claim
        # that every model uses the same characters/token ratio or byte bound.
        size=len(text.encode('utf-8'))
        return TokenEstimate(math.ceil(size*1.25),method,False)


TokenCounter=BudgetCounter
