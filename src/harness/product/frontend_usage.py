"""Scoped inference telemetry. Unknown usage, price and quota stay unknown."""
from __future__ import annotations

import hashlib
import json
import math


COUNTERS = ('input_tokens', 'output_tokens', 'cached_input_tokens', 'reasoning_tokens')


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def codex_usage(params):
    usage = params.get('tokenUsage')
    if not isinstance(usage, dict):
        return None
    total = usage.get('total')
    if not isinstance(total, dict):
        return None
    values = {key: total[native] for key, native in (
        ('input_tokens', 'inputTokens'), ('output_tokens', 'outputTokens'),
        ('cached_input_tokens', 'cachedInputTokens'), ('reasoning_tokens', 'reasoningOutputTokens'))
              if _number(total.get(native))}
    if not values:
        return None
    meter = str(params.get('threadId') or 'thread')
    return {'source': 'codex.native', 'sample_id': _key([meter, values]), 'meter_id': meter,
            'mode': 'cumulative', 'scope': 'conversation', **values}


def claude_usage(frame):
    usage = frame.get('usage')
    if not isinstance(usage, dict):
        return None
    values = {}
    raw_input = usage.get('input_tokens')
    if _number(raw_input):
        values['input_tokens'] = raw_input + sum(usage.get(k, 0) for k in ('cache_read_input_tokens', 'cache_creation_input_tokens') if _number(usage.get(k, 0)))
    if _number(usage.get('output_tokens')):
        values['output_tokens'] = usage['output_tokens']
    if _number(usage.get('cache_read_input_tokens')):
        values['cached_input_tokens'] = usage['cache_read_input_tokens']
    result = {'source': 'claude.native', 'sample_id': str(frame.get('uuid') or _key([frame.get('session_id'), values])),
              'meter_id': str(frame.get('session_id') or 'session'), 'mode': 'delta', 'scope': 'task', **values}
    if _number(frame.get('total_cost_usd')):
        # CLI cost is a client estimate, not a provider invoice.
        result['cost'] = {'status': 'estimated', 'amount': frame['total_cost_usd'], 'currency': 'USD',
                          'source': 'claude.native_estimate', 'price_revision': 'native_cli_estimate'}
    return result if values or 'cost' in result else None


def record_usage_event(db, session_id, task_id, event_type, payload, timestamp):
    from .frontend_context import CONTEXT_EVENTS, record_context_event
    if event_type in CONTEXT_EVENTS:
        record_context_event(db, session_id, task_id, event_type, payload, timestamp)
        return
    if event_type not in ('usage.sample', 'quota', 'quota.sample'):
        return
    from .store import encode
    session = db.execute('SELECT * FROM sessions WHERE id=?', (session_id,)).fetchone()
    if session is None:
        return
    task = db.execute('SELECT binding_id FROM tasks WHERE id=? AND session_id=?', (task_id, session_id)).fetchone() if task_id else None
    binding_id = task['binding_id'] if task else session['binding_id']
    row = db.execute('SELECT content FROM bindings WHERE id=?', (binding_id,)).fetchone()
    if row is None:
        return
    binding = json.loads(row['content'])
    selection = binding.get('selection') or {}
    instance = selection.get('provider_instance_id') or binding['provider']
    if event_type.startswith('quota'):
        raw = payload.get('rate_limits', payload.get('windows'))
        if not isinstance(raw, (dict, list)):
            return
        windows = []
        if isinstance(raw, dict):
            entries = [(name, raw.get(name)) for name in ('primary', 'secondary')]
        else:
            entries = [(str(i), value) for i, value in enumerate(raw[:20])]
        for name, value in entries:
            if not isinstance(value, dict):
                continue
            window = {'label': name}
            for target, candidates in (
                ('used_percent', ('usedPercent', 'used_percent')),
                ('window_minutes', ('windowDurationMins', 'window_minutes')),
                ('resets_at', ('resetsAt', 'resets_at'))):
                item = next((value[k] for k in candidates if _number(value.get(k))), None)
                if item is not None:
                    window[target] = item
            if len(window) > 1:
                windows.append(window)
        if not windows:
            return
        content = {'source': str(payload.get('source') or 'native.rate_limits')[:100], 'windows': windows,
                   'scope': 'account', 'status': 'reported'}
        source_key, kind = _key(content), 'quota'
    else:
        if payload.get('mode') not in ('delta', 'cumulative') or payload.get('scope') not in ('task', 'conversation'):
            return
        counters = {k: payload[k] for k in COUNTERS if type(payload.get(k)) is int and payload[k] >= 0}
        source = payload.get('source')
        if not isinstance(source, str) or not source or len(source) > 100:
            return
        content = {**counters, 'source': source, 'mode': payload['mode'], 'scope': payload['scope'],
                   'meter_id': str(payload.get('meter_id') or task_id or session_id)[:256]}
        content['baseline_known'] = payload.get('baseline_known') is True
        if payload.get('coverage')=='partial':
            content['coverage']='partial'
        cost = payload.get('cost')
        if (isinstance(cost, dict) and cost.get('status') in ('reported', 'estimated') and _number(cost.get('amount'))
                and isinstance(cost.get('currency'), str) and len(cost['currency']) == 3
                and cost['currency'].isalpha()):
            content['cost'] = {k: cost.get(k) for k in ('status', 'amount', 'currency')}
            for key in ('source','price_revision'):
                if isinstance(cost.get(key),str) and 0<len(cost[key])<=128:
                    content['cost'][key]=cost[key]
        if not counters and 'cost' not in content:
            return
        if isinstance(selection.get('pricing'), dict):
            content['pricing'] = selection['pricing']
        sample_id=payload.get('sample_id')
        if not isinstance(sample_id,str) or not 0<len(sample_id)<=256:
            sample_id=_key(content)
        source_key = _key([source, sample_id, task_id if payload['mode'] == 'delta' else None])
        kind = 'usage'
    db.execute('''INSERT OR IGNORE INTO frontend_usage_samples
        (session_id,task_id,binding_id,user_id,workspace_id,provider_instance_id,account_id,source_key,kind,content,observed_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
               (session_id, task_id, binding_id, binding['user_id'], session['workspace_id'], instance,
                binding['account_id'], source_key, kind, encode(content), timestamp))


def usage_summary(store, user_id, workspace_id, *, session_id=None, account_id=None, provider_instance_id=None,
                  observed_after=None, observed_before=None):
    conditions = ['u.user_id=?', 'u.workspace_id=?']
    params = [user_id, workspace_id]
    for key, value in (('session_id', session_id), ('account_id', account_id), ('provider_instance_id', provider_instance_id)):
        if value is not None:
            conditions.append('u.' + key + '=?')
            params.append(value)
    if observed_before is not None:
        conditions.append('u.observed_at<?')
        params.append(observed_before)
    with store.read_db() as db:
        rows = db.execute('SELECT u.*,s.created_at AS session_created_at FROM frontend_usage_samples u '
                          'JOIN sessions s ON s.id=u.session_id WHERE ' + ' AND '.join(conditions)
                          + " AND u.kind IN ('usage','quota') ORDER BY u.id LIMIT 10001", params).fetchall()
    limits = []
    if len(rows) > 10000:
        rows = rows[:10000]
        limits.append('La couverture de consommation est partielle.')
    totals = {k: None for k in COUNTERS}
    meters, costs, sources, observed = {}, [], set(), None
    missing_cost = bool(limits)
    latest_quotas = {}
    for row in rows:
        data = json.loads(row['content'])
        if observed_after is not None and row['observed_at'] < observed_after:
            # Pre-window cumulative observations establish the baseline, but
            # contribute neither period tokens nor period costs/quotas.
            if row['kind'] == 'usage' and data.get('mode') == 'cumulative':
                meter = (row['provider_instance_id'], row['account_id'], row['session_id'], data['meter_id'], data['source'])
                meters[meter] = {k: data[k] for k in COUNTERS if k in data}
            continue
        if row['kind'] == 'quota':
            latest_quotas[(row['provider_instance_id'], row['account_id'])] = (data,row['observed_at'])
            continue
        observed = row['observed_at']
        sources.add(data['source'])
        if data.get('coverage')=='partial':
            limits.append('Le moteur ne fournit qu’une couverture partielle de ce travail.')
            missing_cost=True
        meter = (row['provider_instance_id'], row['account_id'], row['session_id'], data['meter_id'], data['source'])
        previous = meters.get(meter, {})
        if (observed_after is not None and data['mode'] == 'cumulative' and not previous
                and row['session_created_at'] < observed_after):
            meters[meter] = {k: data[k] for k in COUNTERS if k in data}
            limits.append('Le premier compteur cumulé ne possède pas de référence avant cette période ; il est exclu du total de la période.')
            missing_cost = True
            continue
        delta = {}
        for key in COUNTERS:
            if key not in data:
                continue
            if (observed_after is not None and data['mode'] == 'cumulative' and previous and key not in previous):
                limits.append('Un compteur ne possède pas de référence avant cette période ; sa première valeur est exclue du total de la période.')
                missing_cost = True
                continue
            value = data[key]
            increment = value - previous.get(key, 0) if data['mode'] == 'cumulative' else value
            if increment < 0:
                limits.append('Un compteur fournisseur a été réinitialisé ; sa couverture est partielle.')
                missing_cost=True
                increment = 0
            totals[key] = (totals[key] or 0) + increment
            delta[key] = increment
        if data['mode'] == 'cumulative':
            meters[meter] = {**previous, **{k: data[k] for k in COUNTERS if k in data}}
        if 'cost' in data:
            if data['mode']=='delta':
                costs.append(data['cost'])
            else:
                missing_cost=True
                limits.append('Le coût cumulé fournisseur ne peut pas être attribué à chaque demande.')
        elif data.get('pricing') and 'input_tokens' in delta and 'output_tokens' in delta:
            price = data['pricing']
            cached = delta.get('cached_input_tokens', 0)
            cache_known=('cached_input_tokens' in delta or 'cached_input_per_million' not in price
                         or price.get('cached_input_per_million')==price.get('input_per_million'))
            if cache_known and (data['mode']!='cumulative' or previous or data.get('baseline_known')) and (cached <= delta['input_tokens'] and all(_number(price.get(k)) for k in ('input_per_million', 'output_per_million'))
                    and (not cached or _number(price.get('cached_input_per_million')))):
                amount = ((delta['input_tokens'] - cached) * price['input_per_million']
                          + delta['output_tokens'] * price['output_per_million']
                          + cached * price.get('cached_input_per_million', 0)) / 1_000_000
                costs.append({'status': 'estimated', 'amount': amount, 'currency': price['currency'],
                              'source': 'administered_price', 'price_revision': price['revision']})
            else:
                missing_cost=True
        else:
            missing_cost=True
    currencies = {c['currency'] for c in costs}
    cost = {'status': 'unavailable', 'amount': None, 'currency': None, 'source': None, 'price_revision': None}
    if len(currencies) == 1 and costs:
        cost.update(status='partial' if missing_cost else 'estimated' if any(c['status'] == 'estimated' for c in costs) else 'reported',
                    amount=sum(c['amount'] for c in costs), currency=next(iter(currencies)),
                    source=','.join(sorted({str(c.get('source') or 'provider') for c in costs})),
                    price_revision=sorted({str(c.get('price_revision') or 'not_reported') for c in costs}))
    elif len(currencies) > 1:
        cost['status'] = 'partial'
        cost['by_currency'] = {c: sum(v['amount'] for v in costs if v['currency'] == c) for c in currencies}
        limits.append('Les devises différentes ne sont pas additionnées.')
    quota = {'status': 'reported' if latest_quotas else 'unavailable', 'windows': [],
             'scope':'account','coverage':'last_observed_account_snapshots','entitlement_inferred':False,
             'observed_at': max((v[1] for v in latest_quotas.values()),default=None)}
    for (instance, account), (data,when) in latest_quotas.items():
        quota['windows'].extend({**w, 'provider_instance_id': instance, 'account_id': account,
                                'scope': 'account','observed_at':when} for w in data['windows'])
    from .frontend_context import context_summary
    context = context_summary(store, user_id, workspace_id, session_id, account_id=account_id, provider_instance_id=provider_instance_id)
    return {'presentation_version': 2, 'context': context, 'scope': {'workspace_id': workspace_id, 'session_id': session_id,
             'account_id': account_id, 'provider_instance_id': provider_instance_id},
            'usage': {'status': 'partial' if limits and sources else 'reported' if sources else 'unavailable',
                      **totals, 'source': ','.join(sorted(sources)) or None, 'observed_at': observed},
            'cost': cost, 'quota': quota, 'limits': list(dict.fromkeys(limits))}
