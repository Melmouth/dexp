"""Closed, provider-neutral contracts for contextual evidence evaluation."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import re

from harness.core.registry import validate

SCHEMA_VERSION = 1
ENGINE_VERSION = '1.0'
_TEXT = {'type': 'string', 'minLength': 1, 'maxLength': 128}
_ID = {'type': 'string', 'minLength': 32, 'maxLength': 32}
_SCALAR = {'type': ['string', 'number', 'boolean', 'null'], 'maxLength': 1024}
_COMMON = {'id': _TEXT, 'call_id': _ID, 'evidence_id': _ID,
           'fact': {'type': 'string', 'minLength': 1, 'maxLength': 256},
           'label': {'type': 'string', 'maxLength': 1024}}
CLAIMS_SCHEMA = {'type': 'array', 'maxItems': 100, 'items': {'oneOf': [
    {'type': 'object', 'properties': {**_COMMON, 'kind': {'type': 'string', 'enum': ['value']},
        'operator': {'type': 'string', 'enum': ['eq', 'ne', 'lt', 'le', 'gt', 'ge']}, 'expected': _SCALAR},
     'required': ['id', 'call_id', 'evidence_id', 'kind', 'fact', 'operator', 'expected'],
     'additionalProperties': False},
    {'type': 'object', 'properties': {**_COMMON, 'kind': {'type': 'string', 'enum': ['no_violations']},
        'population_fact': {'type': 'string', 'minLength': 1, 'maxLength': 256}},
     'required': ['id', 'call_id', 'evidence_id', 'kind', 'fact', 'population_fact'],
     'additionalProperties': False},
]}}
POLICY_SCHEMA = {'type': 'object', 'properties': {
    'schema_version': {'type': 'integer', 'enum': [1]},
    'version': {'type': 'string', 'minLength': 1, 'maxLength': 64},
    'max_details': {'type': 'integer', 'minimum': 1, 'maximum': 200},
    'future_tolerance_seconds': {'type': 'number', 'minimum': 0, 'maximum': 3600},
    'freshness': {'type': 'object', 'properties': {
        key: {'type': ['number', 'null'], 'minimum': 0.000001, 'maximum': 876000}
        for key in ('catalog_max_age_hours', 'etl_max_age_hours', 'measurement_max_age_hours')},
        'additionalProperties': False},
}, 'additionalProperties': False}


def validate_policy(policy=None):
    """Return a normalized policy; no implicit freshness SLA is invented."""
    policy = {} if policy is None else deepcopy(policy)
    validate(policy, POLICY_SCHEMA)
    if 'version' in policy and not re.fullmatch(r'[A-Za-z0-9_.:-]{1,64}', policy['version']):
        raise ValueError('Invalid assessment policy version')
    return {'schema_version': 1, 'version': policy.get('version', 'default-v1'),
            'max_details': policy.get('max_details', 100),
            'future_tolerance_seconds': policy.get('future_tolerance_seconds', 5),
            'freshness': {key: policy.get('freshness', {}).get(key) for key in
                ('catalog_max_age_hours', 'etl_max_age_hours', 'measurement_max_age_hours')}}


def validate_claims(claims=None):
    claims = [] if claims is None else deepcopy(claims)
    validate(claims, CLAIMS_SCHEMA)
    ids = set()
    for claim in claims:
        if (claim['id'] in ids or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', claim['id'])
                or not all(re.fullmatch(r'[a-f0-9]{32}', claim[key]) for key in ('call_id', 'evidence_id'))
                or not _fact_key(claim['fact'])
                or 'population_fact' in claim and not _fact_key(claim['population_fact'])):
            raise ValueError('Invalid or duplicate contextual claim identifier')
        ids.add(claim['id'])
        value = claim.get('expected')
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError('Claim values must be finite')
    return claims


def _fact_key(value):
    # Keys are opaque lookups, never attribute access or executable expressions.
    # Names containing punctuation/Unicode can also be exposed by ordinal paths.
    return (isinstance(value, str) and 1 <= len(value) <= 256
            and not any(ord(char) < 32 or char in '/\\' for char in value))


def assertion_hash(claim):
    """Bind the closed assertion while excluding its non-authoritative prose label."""
    claim = validate_claims([claim])[0]
    return hashlib.sha256(json.dumps({key: value for key, value in claim.items() if key != 'label'},
        sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
