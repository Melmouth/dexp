"""Operational telemetry inquiry, separate from customer data measurements."""
from __future__ import annotations

import re


def usage_request(value, *, operational_subjects=()):
    """Recognize operational signals without an application or customer name."""
    explicit = r'\b(?:tokens?|jetons?|quotas?|llm|session|consommation ia|cout.{0,20}(?:ia|modele|moteur)|engine cost|api cost)\b'
    consumption = bool(re.search(r'\b(?:consomm\w*|consum\w*)\b', value))
    expense = bool(re.search(r'\b(?:cout\w*|cost\w*|empreinte\w*|footprint\w*|environnement\w*|environment\w*)\b', value))
    application = bool(re.search(r'\b(?:application|logiciel|assistant|moteur|software|backend)\b', value))
    named = any(re.search(r'(?<!\w)' + re.escape(subject) + r'(?!\w)', value)
                for subject in operational_subjects if isinstance(subject, str) and subject)
    requested = bool(re.search(explicit, value)) or consumption and expense and (application or named)
    data_scope = bool(re.search(r'\b(?:table|dataset|sql|csv|excel|fichiers?|files?|colonnes?|columns?|rows?|lignes?)\b', value))
    engine = bool(re.search(r'\b(?:llm|api|moteur|assistant|ia|software|application|logiciel)\b', value))
    if data_scope and not engine:
        return {'requested': False, 'mixed': False, 'data_text': value}
    if not requested:
        return {'requested': False, 'mixed': False, 'data_text': value}
    clauses = re.split(r'[?;\n]|\bet\b|\band\b', value)
    data = []
    for clause in clauses:
        operational = bool(re.search(explicit, clause) or re.search(
            r'\b(?:consomm\w*|consum\w*|empreinte\w*|footprint\w*|environnement\w*|environment\w*)\b', clause))
        # Cost-only anaphora belongs to the preceding operational inquiry.
        anaphora = bool(re.search(r'\b(?:cela|ca|it|this|that)\b', clause)
                        and re.search(r'\b(?:cout\w*|cost\w*)\b', clause))
        if (not operational and not anaphora or data_scope and re.search(r'\b(?:rows?|lignes?|montants?|amounts?)\b', clause)) and re.search(
                r'\b(?:combien|how many|montants?|amounts?|sommes?|total\w*|count\w*|nombre|depens\w*)\b', clause):
            data.append(clause)
    return {'requested': True, 'mixed': bool(data), 'data_text': ' '.join(data)}


def usage_evidence(records):
    """A typed unavailable result settles availability, never creates a measure."""
    from harness.compat.semantics import resolve
    from harness.core.observations import result_observation_view

    receipts = []
    for record in records:
        result = record.get('result') or {}
        semantic = resolve(record.get('name', ''), (result.get('methodology') or {}).get('capability_semantics'))
        if (semantic.family != 'usage' or semantic.role != 'measurement'
                or result.get('ok') is not True or result.get('error')
                or result.get('cached') is True or result.get('replayed') is True):
            continue
        view = result_observation_view(result.get('data'))
        if view is None or view['format'] != 'product_usage':
            continue
        payload = view['payload']; usage = payload['usage']; cost = payload['cost']
        counters = [key for key in ('input_tokens', 'output_tokens', 'cached_input_tokens', 'reasoning_tokens')
                    if view['executed'] and (result.get('methodology') or {}).get('phase') == 'observation'
                    and usage.get(key) is not None]
        money = cost.get('status') in {'reported', 'partial', 'estimated'} and cost.get('amount') is not None
        receipts.append({'call_id': record.get('call_id'), 'scope': payload['scope'],
            'scope_policy': result['data']['scope_policy'], 'period': payload.get('period'),
            'usage_status': usage['status'], 'observed_at': usage.get('observed_at'),
            'observed_counters': counters, 'cost_status': cost['status'],
            'amount_available': money and bool(cost.get('currency')),
            'cost_is_provider_invoice': False,
            'limits': view['limitations']})
    observation = any(item['observed_counters'] for item in receipts)
    return {'resolved': bool(receipts), 'observation': observation, 'count': observation,
        'amount': any(item['amount_available'] for item in receipts), 'receipts': receipts,
        'unavailable_claims': (["observation", "count"] if receipts and not observation else [])
            + (["amount"] if receipts and not any(item['amount_available'] for item in receipts) else []),
        'data_measurement': False, 'environmental_impact_measured': False,
        'billing_or_environmental_factors_inferred': False}
