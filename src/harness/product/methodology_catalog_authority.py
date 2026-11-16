"""Recheck unchanged metadata against the local maintained catalogue authority.

Historical receipts are never rewritten. This certificate concerns metadata
content only: it neither reruns a source nor makes an old SQL measurement current.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import time

from harness.data.catalog_assurance import classify_catalog_freshness
from harness.data.catalog_freshness import catalog_freshness, clock_freshness


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False, allow_nan=False, default=str).encode()).hexdigest()


def catalog_authority_scope(runtime_fingerprint, policies, maintenance_enabled):
    """Pin trusted configuration at MCP admission, including refresh policies."""
    return _digest({'runtime_fingerprint': runtime_fingerprint,
        'policies': [asdict(p) if is_dataclass(p) else dict(p) for p in policies],
        'maintenance_enabled': bool(maintenance_enabled)})


def _point(value):
    if not isinstance(value, str):return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.timestamp() if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):return None


def _sources(proof, now):
    if (not isinstance(proof, dict) or proof.get('source_scope_complete') is not True
            or proof.get('state') != 'verified'):
        return None
    evaluated = _point(proof.get('evaluated_at'))
    if evaluated is None or evaluated > now:return None
    if classify_catalog_freshness(proof, at=now)['state'] != 'verified':return None
    result = {}
    for source in proof['sources']:
        observations = {}
        for observed in source['observations']:
            connector = observed.get('connector')
            if (not isinstance(connector, str) or not connector or connector in observations
                    or observed.get('state') != 'verified'
                    or not re.fullmatch('[a-f0-9]{64}', str(observed.get('content_version', '')))
                    or not isinstance(observed.get('snapshot_id'), str) or not observed['snapshot_id']):
                return None
            observations[connector] = observed
        result[source['source']] = observations
    return result


class CatalogAuthorityRecheck:
    """An internal certificate for exact previously recorded observations."""

    def __init__(self, observations, receipt, created_at):
        self._observations = deepcopy(observations)
        self._receipt = deepcopy(receipt)
        self._created_at = created_at
        self._used = set()

    @property
    def used_count(self):
        return len(self._used)

    @property
    def receipt(self):
        receipt = deepcopy(self._receipt)
        receipt['applied_observation_count'] = self.used_count
        receipt['confirmations'] = [item for item in receipt['confirmations']
            if (item['historical_proof_sha256'], item['historical_observation_sha256']) in self._used]
        return receipt

    def __call__(self, observation, now, *, parent_proof=None):
        if (type(now) not in (int, float) or not math.isfinite(now) or now < self._created_at
                or not isinstance(observation, dict) or not isinstance(parent_proof, dict)):
            return False
        try:
            key = (_digest(parent_proof), _digest(observation))
            current = self._observations.get(key)
        except (TypeError, ValueError, OverflowError):return False
        if current is None:return False
        checked = _point(current.get('authoritative_checked_at'))
        if checked is None or checked > now or clock_freshness(current, now)[0] != 'fresh':return False
        self._used.add(key)
        return True


def _eligible_records(records, now):
    eligible = []
    for record in records:
        result = record.get('result') or {}
        if (result.get('ok') is not True or result.get('error') or record.get('reuse_context')
                or result.get('cached') is True or result.get('replayed') is True):
            continue
        proof = (result.get('methodology') or {}).get('catalog_freshness')
        if not isinstance(proof, dict):continue
        evaluated = _point(proof.get('evaluated_at'))
        if evaluated is None or evaluated > now:continue
        sources = _sources(proof, evaluated)
        if sources is not None:eligible.append((record.get('call_id'), proof, sources))
    return eligible


def _expired(eligible, now):
    return any(clock_freshness(observed, now)[0] != 'fresh'
        for _, _, sources in eligible for values in sources.values() for observed in values.values())


def catalog_recheck_needed(records, *, clock=time.time):
    now = clock()
    return (type(now) in (int, float) and math.isfinite(now)
        and _expired(_eligible_records(records, now), now))


def recheck_catalog_authority(records, service, *, policies, maintenance_enabled,
        scope_fingerprint, clock=time.time):
    """Read maintained local heads only when an eligible old clock has expired.

    Callers must fence the scope fingerprint against the admitted MCP identity
    before and after this read. Incomplete, historical, future or changed proofs
    never acquire a certificate, even if another observation has the same name.
    """
    now = clock()
    if (type(now) not in (int, float) or not math.isfinite(now)
            or not re.fullmatch('[a-f0-9]{64}', str(scope_fingerprint)) or not maintenance_enabled):
        return None
    eligible = _eligible_records(records, now)
    if not _expired(eligible, now):
        return None
    used = sorted({source for _, _, sources in eligible for source in sources})
    # Receipts serialize UTC timestamps at microsecond resolution. Compare
    # their evaluation clock at that same resolution, never a rounded string
    # against the additional sub-microsecond bits of a float clock.
    evaluated = datetime.fromtimestamp(now, timezone.utc).timestamp()
    current = catalog_freshness(service, sources=used, policies=policies,
        maintenance_enabled=maintenance_enabled, clock=lambda: evaluated)
    current['source_scope_complete'] = True
    current_sources = _sources(current, evaluated)
    if current_sources is None or set(current_sources) != set(used):return None
    approved, confirmations = {}, []
    for call_id, historical_proof, sources in eligible:
        matching = []
        for source, old_values in sources.items():
            new_values = current_sources.get(source, {})
            if set(old_values) != set(new_values):break
            for connector, old in old_values.items():
                new = new_values[connector]
                if any(old.get(key) != new.get(key) for key in (
                        'content_version', 'delivery_contract', 'max_age_seconds')):
                    break
                matching.append((source, connector, old, new))
            else:continue
            break
        else:
            for source, connector, old, new in matching:
                parent_key = _digest(historical_proof)
                approved[(parent_key, _digest(old))] = new
                confirmations.append({'call_id': call_id, 'source': source, 'connector': connector,
                    'historical_proof_sha256': parent_key,
                    'historical_observation_sha256': _digest(old),
                    'content_version': old['content_version'], 'previous_snapshot_id': old['snapshot_id'],
                    'current_snapshot_id': new['snapshot_id'],
                    'authoritative_checked_at': new['authoritative_checked_at']})
    if not approved:return None
    receipt = {'schema_version': 1, 'kind': 'metadata_current_authority_rechecked',
        'scope_fingerprint': scope_fingerprint,
        'evaluated_at': datetime.fromtimestamp(now, timezone.utc).isoformat(),
        'source_reexecuted': False, 'new_measurement': False, 'data_freshness': 'not_measured',
        'historical_receipts_changed': False, 'confirmations': confirmations}
    return CatalogAuthorityRecheck(approved, receipt, now)
