"""A missing trace belongs to its database and request, never another customer."""
import sqlite3
import threading

from harness.telemetry import evidence_ledger as ledger
from harness.telemetry import demonstrability_score as scorer


def test_degradation_cannot_cross_ledger_or_request_or_credit_an_unmeasured_score(tmp_path,monkeypatch):
    first,other=tmp_path/'first.sqlite',tmp_path/'other.sqlite'
    monkeypatch.setattr(ledger,'_local',threading.local())
    monkeypatch.setattr(ledger,'_schema_ready_for',set())
    monkeypatch.setattr(ledger,'_get_db_path',lambda:str(first))
    original=ledger._connect
    def unavailable(path=None):raise sqlite3.OperationalError('Synthetic recording failure')
    with monkeypatch.context() as failed:
        failed.setattr(ledger,'_connect',unavailable)
        ledger.record_tool_call('check_nulls',{'schema':'main','table':'old'},'error',
            call_id='old-call',session_id='old-request',db_path=str(first))
    assert ledger.is_degraded(db_path=str(first),session_id='old-request')[0]
    assert not ledger.is_degraded(db_path=str(first),session_id='new-request')[0]
    assert not ledger.is_degraded(db_path=str(other),session_id='old-request')[0]
    ledger.record_tool_call('check_nulls',{'schema':'main','table':'missing'},'error',
        call_id='new-call',session_id='new-request',db_path=str(first),strict=True)
    report=scorer.collect_from_ledger('new-request')
    assert report.calls_in_window==1 and report.last_call_id=='new-call'
    assert report.measured_score==0
    assert not next(item for item in report.dimensions if item.name=='reproducibility').measured
    ledger.record_tool_call('describe_schema',{},'ok',call_id='other-call',session_id='old-request',
                            db_path=str(other),strict=True)
    assert not ledger.is_degraded(db_path=str(other),session_id='old-request')[0]
    # A healthy later call does not erase the original request's failure.
    assert ledger.is_degraded(db_path=str(first),session_id='old-request')[0]
    original(str(first)).close()
