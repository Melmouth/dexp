"""Optional descriptor help yields before actionable data, with local isolation."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event

import pytest

from harness.context.results import _SECTION_PREVIEWS, _section, install_result_delivery
from harness.core import Capability, Registry, Runtime, StoreError


def rig(tmp_path):
    effects=[]
    # This offer deliberately exceeds a 4K view even with every descriptor
    # omitted. The reader remains the explicit fallback, without recursive
    # projection or a source replay. Business field names resembling descriptors
    # remain ordinary immutable payload fields.
    payload={'status':'valid','capitalization':{'eligible':True,
        'assistance':{'assistance_id':'a'*32,'next_action':{'name':'km_add',
                       'arguments':{'assistance_id':'a'*32}}},
        **{'scalar_'+str(index):'x'*140 for index in range(70)}},
        'business':{'available_fields':['literal-client-field'],'field_paths':{'a':'b'}},
        'rows':[{'value':'retained'}]}
    registry=Registry()
    registry.register(Capability('fixture.read','Read fixture',lambda a,c:effects.append(1) or deepcopy(payload)))
    runtime=Runtime(registry,tmp_path/'runtime.db')
    raw=runtime.call('fixture.read',{})
    delivery=install_result_delivery(runtime,budget=lambda:4096)
    return runtime,delivery,raw,payload,effects


def test_optional_preview_retry_is_bounded_and_never_reexecutes_source(tmp_path,monkeypatch):
    runtime,delivery,raw,payload,effects=rig(tmp_path)
    original=delivery._project
    attempts=[]
    def observe(*args,**kwargs):
        attempts.append(_SECTION_PREVIEWS.get())
        return original(*args,**kwargs)
    monkeypatch.setattr(delivery,'_project',observe)
    try:
        result=delivery.project('fixture.read',{},raw)
        assert attempts==[True], 'Candidate widths must not recursively re-project the receipt'
        assert result.delivery['complete'] is False and effects==[1]
        assert _SECTION_PREVIEWS.get() is True
        assert runtime.store.get_call(raw.call_id)['result']['data']==payload
        page=delivery.read({'result_id':raw.call_id,'path':'/data/business'})
        assert page['content']==payload['business']
    finally:
        runtime.store.close()


def test_optional_preview_retry_resets_after_exception_and_isolates_parallel_delivery(tmp_path,monkeypatch):
    runtime,delivery,raw,_,effects=rig(tmp_path)
    entered,release=Event(),Event()
    original=delivery._wire_count
    def denied_when_counted(value):
        if not _SECTION_PREVIEWS.get():
            entered.set()
            assert release.wait(timeout=5)
            raise StoreError('context_result_budget_exceeded','Qualification counting refusal')
        return original(value)
    monkeypatch.setattr(delivery,'_wire_count',denied_when_counted)
    def first():
        with pytest.raises(StoreError) as caught:
            delivery.project('fixture.read',{},raw)
        assert caught.value.code=='context_result_budget_exceeded'
        return _SECTION_PREVIEWS.get()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending=pool.submit(first)
            assert entered.wait(timeout=5)
            try:
                independent=pool.submit(_section,{'visible':'value'},'/data/parallel').result(timeout=5)
                assert independent['available_fields']==['visible']
            finally:
                release.set()
            assert pending.result(timeout=5) is True
        assert _SECTION_PREVIEWS.get() is True and effects==[1]
    finally:
        release.set()
        runtime.store.close()
