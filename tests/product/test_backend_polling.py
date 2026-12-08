"""Integration polling preserves every event while consuming cursor pages once."""
from types import SimpleNamespace

import pytest

import backend_test


def fixture_client(monkeypatch,pages):
    clock=[0.0]
    monkeypatch.setattr(backend_test,'time',SimpleNamespace(monotonic=lambda:clock[0],
        sleep=lambda seconds:clock.__setitem__(0,clock[0]+seconds)))
    calls=[]
    def get(path,**options):
        calls.append(options)
        events=pages.pop(0) if pages else []
        return SimpleNamespace(status_code=200,json=lambda:{'events':events})
    return SimpleNamespace(get=get),calls


def test_cursor_polling_preserves_earlier_events_and_waits_for_terminal(monkeypatch):
    initial={'sequence':2,'type':'tool.started'}
    final={'sequence':5,'type':'task.completed'}
    client,calls=fixture_client(monkeypatch,[[initial],[],[final]])
    events=backend_test.wait_for(client,'fixture-token','session',
        lambda values:any(item['type']=='task.completed' for item in values),timeout_seconds=60)
    assert events==[initial,final]
    assert [call['params']['after'] for call in calls]==[0,2,2]
    assert all(0<call['timeout']<=5 for call in calls)


@pytest.mark.parametrize('invalid',[[{'sequence':2,'type':'task.completed'}],
    [{'sequence':4,'type':'tool.completed'},{'sequence':3,'type':'task.completed'}],
    [{'sequence':3,'type':'tool.completed'},{'sequence':3,'type':'task.completed'}]])
def test_cursor_polling_never_accepts_duplicate_or_reordered_terminal_events(monkeypatch,invalid):
    client,_=fixture_client(monkeypatch,[[{'sequence':2,'type':'tool.started'}],invalid])
    with pytest.raises(AssertionError):
        backend_test.wait_for(client,'fixture-token','session',
            lambda values:any(item['type']=='task.completed' for item in values),timeout_seconds=60)


def test_empty_cursor_pages_cannot_extend_the_monotonic_deadline(monkeypatch):
    client,calls=fixture_client(monkeypatch,[])
    with pytest.raises(AssertionError,match='Expected event was not observed'):
        backend_test.wait_for(client,'fixture-token','session',lambda _:False,timeout_seconds=.3)
    assert len(calls)==3
