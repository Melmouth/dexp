"""Offer expiry retires write assistance, not the underlying observation."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime,timedelta
from types import SimpleNamespace

import pytest

from harness.core import Result,StoreError
from harness.knowledge import KnowledgeError
from harness.product.knowledge_delivery import project_delivery
from harness.product.tool_methodology import enrich

from test_tool_methodology import base_system,context,observed,system  # noqa: F401


@pytest.mark.parametrize('view',['private','presentation','shared'])
@pytest.mark.parametrize('change',['expired','schema'])
def test_observation_survives_retired_offer_without_reactivation_or_business_write(observed,view,change,monkeypatch):
    authority,store,_,binding,ctx,report=observed
    service=authority.service('space')
    measured=enrich(authority,binding,'legacy.validate_join',{'definition':report['definition']},
        Result(data=deepcopy(report)),SimpleNamespace(call_id='historical-assistance'))
    original=deepcopy(measured.to_dict())
    offer=measured.data['capitalization']['assistance']
    with service._db(ctx,write=True) as db:
        if change=='schema':
            row=db.execute('SELECT columns_json FROM resources WHERE id=?',(report['definition']['source'],)).fetchone()
            db.execute('UPDATE resources SET columns_json=? WHERE id=?',
                (row['columns_json'].replace('INTEGER','BIGINT'),report['definition']['source']))
        before=db.execute('SELECT expires_at FROM knowledge_assistance WHERE id=?',(offer['assistance_id'],)).fetchone()[0]
    if change=='expired':
        # Advance only the expiry validator's clock; immutable technical offers
        # are never edited or renewed, even by the test application identity.
        class ExpiredDateTime(datetime):
            @classmethod
            def now(cls,tz=None):return datetime.now(tz)+timedelta(seconds=901)
        monkeypatch.setattr('harness.knowledge.assistance.datetime',ExpiredDateTime)
    if view=='shared':store.share_session(binding['session_id'],'alice','bob','reader')
    projected=project_delivery(authority,binding,'legacy.validate_join',{'definition':report['definition']},
        measured,presentation=view=='presentation')
    assert projected.ok and projected.data['measurements']==report['measurements']
    assert projected.data['definition']==report['definition']
    assert projected.data['coverage']==report['coverage']
    expected='assistance_expired' if change=='expired' else 'assistance_stale'
    for capital in (projected.data['capitalization'],projected.methodology['capitalization']['relation']):
        assert capital['status']==expected and capital['eligible'] is False
        assert capital['historical_observation_preserved'] is True
        assert capital['proposal_recommended_when_used_in_answer'] is False
        assert capital['next_actions']==[] and 'assistance' not in capital
    assert projected.methodology['next_actions']==[]
    assert measured.to_dict()==original,'delivery never rewrites the immutable original receipt'
    current=authority.context('alice','space',binding['session_id'],binding['task_id'],'model')
    with service._db(current) as db:
        assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==0
        assert db.execute('SELECT expires_at FROM knowledge_assistance WHERE id=?',(offer['assistance_id'],)).fetchone()[0]==before
    with pytest.raises(KnowledgeError) as error:
        authority.intercept(binding,'legacy.km_add',{'assistance_id':offer['assistance_id']},'must-not-revive')
    expected_error='knowledge_assistance_expired' if change=='expired' else 'knowledge_assistance_schema_changed'
    assert error.value.code==expected_error


def test_unexpired_private_offer_keeps_all_authorized_business_content(observed):
    authority,_,_,binding,_,report=observed
    measured=enrich(authority,binding,'legacy.validate_join',{'definition':report['definition']},
        Result(data=deepcopy(report)),SimpleNamespace(call_id='current-assistance'))
    original=deepcopy(measured.to_dict())
    projected=project_delivery(authority,binding,'legacy.validate_join',{'definition':report['definition']},measured)
    assert projected.to_dict()==original


def test_offer_integrity_failure_is_not_treated_as_normal_expiry(observed,monkeypatch):
    authority,_,_,binding,ctx,report=observed
    measured=enrich(authority,binding,'legacy.validate_join',{'definition':report['definition']},
        Result(data=deepcopy(report)),SimpleNamespace(call_id='tampered-assistance'))
    def integrity_error(*args,**kwargs):
        raise KnowledgeError('knowledge_assistance_integrity_failed','Injected closed integrity failure',409)
    monkeypatch.setattr('harness.knowledge.assistance.resolve',integrity_error)
    with pytest.raises(StoreError) as error:
        project_delivery(authority,binding,'legacy.validate_join',{'definition':report['definition']},measured)
    assert error.value.code=='knowledge_assistance_integrity_failed'


def test_removed_proposal_permission_retires_cta_without_removing_authorized_observation(observed,monkeypatch):
    authority,_,_,binding,_,report=observed
    measured=enrich(authority,binding,'legacy.validate_join',{'definition':report['definition']},
        Result(data=deepcopy(report)),SimpleNamespace(call_id='revoked-assistance'))
    original=authority.context
    def without_proposal(*args,**kwargs):
        ctx=original(*args,**kwargs)
        return replace(ctx,permissions=ctx.permissions-{'knowledge.propose'})
    monkeypatch.setattr(authority,'context',without_proposal)
    projected=project_delivery(authority,binding,'legacy.validate_join',{'definition':report['definition']},measured)
    assert projected.ok and projected.data['definition']==report['definition']
    assert projected.data['capitalization']['status']=='not_authorized'
    assert 'assistance' not in projected.data['capitalization']
    assert projected.methodology['next_actions']==[]
