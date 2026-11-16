"""Latest context-window observation, separate from cumulative token accounting."""
from __future__ import annotations

import json
from pathlib import Path


CONTEXT_EVENTS = ('context.usage', 'context.compaction', 'context.preflight')
MAX_TOKEN_COUNT = 2**53 - 1


def _tokens(value, *, positive=False):
    return type(value) is int and (1 if positive else 0) <= value <= MAX_TOKEN_COUNT


def catalog_compaction_limit(catalog, model):
    """Read only an explicit threshold; a context window is not that threshold."""
    try:
        data = json.loads(Path(catalog).read_text())
        item = next((m for m in data.get('models', []) if m.get('slug') == model), {})
        value = item.get('auto_compact_token_limit')
        return value if _tokens(value, positive=True) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def codex_context(params, *, model_id=None, compact_at_tokens=None,
                  threshold_source='qualified_native_catalog'):
    usage = params.get('tokenUsage')
    if not isinstance(usage, dict):
        return None
    last = usage.get('last')
    if not isinstance(last, dict):
        return None
    used = last.get('totalTokens')
    # Cached input and reasoning output are already included in their parents.
    if not _tokens(used):
        incoming, outgoing = last.get('inputTokens'), last.get('outputTokens')
        used = incoming + outgoing if _tokens(incoming) and _tokens(outgoing) else None
    maximum = usage.get('modelContextWindow')
    payload = {'source': 'codex.native.last', 'scope': 'conversation',
               'used_tokens': used if _tokens(used) else None,
               'max_tokens': maximum if _tokens(maximum, positive=True) else None,
               'compact_at_tokens': compact_at_tokens,
               'threshold_source': threshold_source if compact_at_tokens is not None else None,
               'model_id': model_id, 'status': 'reported'}
    return normalize_context(payload)


def normalize_context(payload):
    if not isinstance(payload, dict):
        return None
    source = payload.get('source')
    if not isinstance(source, str) or not 0 < len(source) <= 100:
        return None
    status = payload.get('status')
    if status not in ('reported', 'compacting', 'awaiting_update'):
        return None
    value = {'source': source, 'scope': 'conversation', 'status': status,
             'used_tokens': None, 'max_tokens': None, 'compact_at_tokens': None,
             'threshold_source': None}
    for key in ('used_tokens', 'max_tokens', 'compact_at_tokens'):
        raw = payload.get(key)
        if _tokens(raw, positive=key != 'used_tokens'):
            value[key] = raw
    if status != 'reported':
        value.update(used_tokens=None, max_tokens=None, compact_at_tokens=None)
    if (value['compact_at_tokens'] is not None and value['max_tokens'] is not None
            and value['compact_at_tokens'] > value['max_tokens']):
        value['compact_at_tokens'] = None
    if value['compact_at_tokens'] is not None:
        threshold_source = payload.get('threshold_source')
        if threshold_source not in ('provider_reported', 'codex.native', 'qualified_native_catalog',
                                    'application_context_policy'):
            value['compact_at_tokens'] = None
        else:
            value['threshold_source'] = threshold_source
    model = payload.get('model_id')
    if isinstance(model, str) and 0 < len(model) <= 256:
        value['model_id'] = model
    if status == 'reported' and value['used_tokens'] is None and value['max_tokens'] is None:
        return None
    return value


def normalize_preflight(payload):
    """A local request estimate is neither provider usage nor a compaction limit."""
    if not isinstance(payload, dict) or payload.get('source') != 'api.preflight' or payload.get('status') != 'estimated':
        return None
    incoming = payload.get('estimated_input_tokens')
    method = payload.get('estimate_method')
    exact = payload.get('estimate_exact')
    if (not _tokens(incoming) or not isinstance(method, str) or not 0 < len(method) <= 160
            or type(exact) is not bool):
        return None
    value = {'source': 'api.preflight', 'scope': 'request', 'status': 'estimated',
             'estimated_input_tokens': incoming, 'estimate_method': method, 'estimate_exact': exact,
             'max_tokens': None, 'input_limit': None}
    for key in ('max_tokens', 'input_limit', 'removed_units', 'total_units'):
        raw = payload.get(key)
        if _tokens(raw, positive=key == 'max_tokens'):
            value[key] = raw
    if (value['input_limit'] is not None and value['max_tokens'] is not None
            and value['input_limit'] > value['max_tokens']):
        return None
    if value.get('removed_units', 0) > value.get('total_units', MAX_TOKEN_COUNT):
        return None
    model = payload.get('model_id')
    if isinstance(model, str) and 0 < len(model) <= 256:
        value['model_id'] = model
    return value


def record_context_event(db, session_id, task_id, event_type, payload, timestamp):
    from .store import encode, fingerprint
    preflight = event_type == 'context.preflight'
    content = normalize_preflight(payload) if preflight else normalize_context(payload)
    if content is None:
        return
    session = db.execute('SELECT * FROM sessions WHERE id=?', (session_id,)).fetchone()
    if session is None:
        return
    task = db.execute('SELECT binding_id FROM tasks WHERE id=? AND session_id=?', (task_id, session_id)).fetchone() if task_id else None
    binding_id = task['binding_id'] if task else session['binding_id']
    row = db.execute('SELECT content FROM bindings WHERE id=?', (binding_id,)).fetchone()
    if row is None:
        return
    binding = json.loads(row['content'])
    selected = binding.get('selection') or {}
    instance = selected.get('provider_instance_id') or binding['provider']
    content.update(provider_instance_id=instance)
    source_key = fingerprint([event_type, task_id, content])
    db.execute('''INSERT OR IGNORE INTO frontend_usage_samples
        (session_id,task_id,binding_id,user_id,workspace_id,provider_instance_id,account_id,source_key,kind,content,observed_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
               (session_id, task_id, binding_id, binding['user_id'], session['workspace_id'], instance,
                binding['account_id'], source_key, 'context_preflight' if preflight else 'context', encode(content), timestamp))


def context_summary(store, user_id, workspace_id, session_id, *, account_id=None, provider_instance_id=None):
    unavailable = {'status': 'unavailable', 'scope': 'conversation', 'used_tokens': None,
                   'max_tokens': None, 'compact_at_tokens': None, 'source': None, 'observed_at': None}
    if not session_id:
        return unavailable
    with store.read_db() as db:
        session = db.execute('SELECT * FROM sessions WHERE id=? AND workspace_id=?',
                             (session_id, workspace_id)).fetchone()
        if session is None or session['status'] != 'active':
            return unavailable
        current = db.execute('SELECT content FROM bindings WHERE id=?', (session['binding_id'],)).fetchone()
        if current is None:
            return unavailable
        binding = json.loads(current['content'])
        if binding.get('user_id') != user_id:
            return unavailable
        selected = binding.get('selection') or {}
        if binding.get('context_continuity', {}).get('requires_new_conversation'):
            return {**unavailable, 'status': 'stale'}
        instance = selected.get('provider_instance_id') or binding['provider']
        if account_id is not None and account_id != binding['account_id'] or provider_instance_id is not None and provider_instance_id != instance:
            return unavailable
        def latest(kind):
            row = db.execute('''SELECT * FROM frontend_usage_samples WHERE user_id=? AND workspace_id=? AND session_id=?
                AND kind=? ORDER BY id DESC LIMIT 1''', (user_id, workspace_id, session_id, kind)).fetchone()
            if row is None:
                return None, None
            value = json.loads(row['content'])
            valid = (row['binding_id'] == session['binding_id'] and row['account_id'] == binding['account_id']
                     and row['provider_instance_id'] == instance
                     and (not selected.get('model_id') or selected['model_id'] == value.get('model_id')))
            return row, {**value, 'observed_at': row['observed_at'], 'task_id': row['task_id']} if valid else None

        row, observed = latest('context')
        preflight_row, preflight = latest('context_preflight')
        result = observed or {**unavailable, 'status': 'stale' if row is not None else 'unavailable'}
        # A pre-compaction request is no longer a useful estimate of the new window.
        if preflight is not None and not (observed and observed['status'] != 'reported'
                                          and row['id'] > preflight_row['id']):
            result = {**result, 'preflight': preflight}
        return result
