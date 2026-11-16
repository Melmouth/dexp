"""Bounded operator-owned search ranking policy; no executable expressions."""
from copy import deepcopy
import math


def validate_ranking_policy(policy):
    if not isinstance(policy, dict) or set(policy) - {'source_priorities', 'schema_penalties'}:
        raise ValueError('Invalid search ranking policy')
    priorities = policy.get('source_priorities', {})
    penalties = policy.get('schema_penalties', [])
    if not isinstance(priorities, dict) or len(priorities) > 256 or not isinstance(penalties, list) or len(penalties) > 128:
        raise ValueError('Search ranking policy exceeds its bounds')
    def text(value):
        return isinstance(value, str) and 0 < len(value) <= 256 and not any(ord(char) < 32 for char in value)
    def number(value):
        return type(value) in (int, float) and math.isfinite(value) and abs(value) <= 1_000_000
    if any(not text(key) or not number(value) for key, value in priorities.items()):
        raise ValueError('Invalid search source priority')
    for item in penalties:
        if (not isinstance(item, dict) or set(item) != {'match', 'value', 'penalty'}
                or item['match'] not in ('prefix', 'contains', 'exact') or not text(item['value'])
                or not number(item['penalty']) or item['penalty'] < 0):
            raise ValueError('Invalid search schema penalty')
    return deepcopy({'source_priorities': priorities, 'schema_penalties': penalties})


def schema_penalty(namespace, policy):
    penalties = []
    for item in policy['schema_penalties']:
        match, value = item['match'], item['value']
        if (match == 'prefix' and namespace.startswith(value)
                or match == 'contains' and value in namespace
                or match == 'exact' and namespace == value):
            penalties.append(item['penalty'])
    return max(penalties, default=0)
