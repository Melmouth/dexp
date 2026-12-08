"""Measurements remain bounded and distinguish RSS from allocation limits."""

import json
from types import SimpleNamespace

import pytest

from harness.spreadsheets import profiling


def test_repeated_phases_are_aggregated_without_document_names(monkeypatch):
    ticks = iter(range(1000))
    monkeypatch.setattr(profiling, 'perf_counter', lambda: next(ticks))
    monkeypatch.setattr(profiling, '_process_peak_rss', lambda: 2048)
    profile = profiling.ExecutionProfile()
    for _ in range(100):
        with profile.phase('transform'):
            pass
    report = profile.report()
    assert report['phases'] == {'transform': {
        'calls': 100, 'elapsed_ms': 100000.0, 'process_peak_rss_bytes': 2048}}
    assert report['memory_measurement'] == 'process_rss_high_water_at_phase_completion'
    assert len(json.dumps(report)) < 512
    with pytest.raises(ValueError):
        with profile.phase('PRIVATE SHEET NAME'):
            pytest.fail('Unbounded labels must be rejected')
    assert 'PRIVATE' not in json.dumps(profile.report())


@pytest.mark.parametrize('platform,expected', [('linux', 3072), ('darwin', 3), ('win32', None)])
def test_rss_unit_is_explicit_and_unavailable_measurement_is_not_zero(monkeypatch, platform, expected):
    monkeypatch.setattr(profiling.sys, 'platform', platform)
    monkeypatch.setattr(profiling, 'resource', SimpleNamespace(RUSAGE_SELF=0,
        getrusage=lambda _: SimpleNamespace(ru_maxrss=3)))
    assert profiling._process_peak_rss() == expected


def test_failed_phase_does_not_hide_the_exception(monkeypatch):
    monkeypatch.setattr(profiling, 'resource', None)
    profile = profiling.ExecutionProfile()
    with pytest.raises(RuntimeError, match='fixture failure'):
        with profile.phase('verify'):
            raise RuntimeError('fixture failure')
    report = profile.report()
    assert report['phases']['verify']['calls'] == 1
    assert report['phases']['verify']['process_peak_rss_bytes'] is None
