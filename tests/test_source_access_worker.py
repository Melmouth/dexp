"""Source identities remain explicit through the modern analytical service."""
import sqlite3

from harness.access import SourceAccessPolicy
from harness.compat import LegacyBridge
from harness.data import DataService, Source


def test_explicit_aliases_and_protected_default_never_bypass_source_gate(tmp_path, monkeypatch):
    path=tmp_path/'source.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript("CREATE TABLE supplier(id INTEGER,_record_start_date TEXT,_record_end_date TEXT); INSERT INTO supplier VALUES(1,'2026-01-01',NULL);")
    gate=SourceAccessPolicy({'acceptance':'dwh'})
    sources=[Source(name,'sqlite',str(path)) for name in ('dwh','acceptance')]
    service=DataService(tmp_path/'catalog',sources,access_policy=gate)
    service.refresh('dwh')
    gate.activate('HERE BE DRAGONS');service.refresh('acceptance');gate.deactivate()
    bridge=LegacyBridge(tmp_path/'public',data_service=service,access_policy=gate)
    opened=[];original=Source._open_connection
    def observe(source, *args, **kwargs):
        opened.append(source.name)
        return original(source, *args, **kwargs)
    monkeypatch.setattr(Source,'_open_connection',observe)
    arguments={'schema':'main','table':'supplier','column':'id'}
    denied=bridge.call('profile_column',dict(arguments,db='acceptance'))
    assert not denied.ok and denied.error.code=='access_denied'
    assert not opened
    public=bridge.call('profile_column',dict(arguments,db='dwh'))
    assert public.ok and set(opened)=={'dwh'}
    gate.activate('HERE BE DRAGONS')
    admitted=bridge.call('profile_column',dict(arguments,db='acceptance'))
    assert admitted.ok and 'acceptance' in opened
    gate.deactivate();before=len(opened)
    refused=bridge.call('profile_column',dict(arguments,db='acceptance'))
    assert not refused.ok and len(opened)==before
