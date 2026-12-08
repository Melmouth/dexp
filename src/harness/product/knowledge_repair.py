"""Explicit, bounded recovery of certified KM whose audiences are both empty.

This operator command reuses human policy commands and their current authority,
revision fences and receipts. It never certifies content or changes defaults.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace

from harness.core.store import digest
from harness.knowledge import KnowledgeError
from harness.knowledge.service import validate_policy
from .store import ProductError


def validate_plan(value):
    if not isinstance(value, dict) or set(value) != {'targets', 'policy'}:
        raise ValueError('A repair plan requires exact targets and an explicit audience policy')
    targets = value['targets']
    if not isinstance(targets, list) or not 1 <= len(targets) <= 100:
        raise ValueError('A repair plan requires between 1 and 100 exact targets')
    seen = set()
    for target in targets:
        if (not isinstance(target, dict) or set(target) != {'id', 'version_id', 'state_revision'}
                or any(not isinstance(target[field], str) or not re.fullmatch(r'[a-f0-9]{32}', target[field])
                       for field in ('id', 'version_id'))
                or type(target['state_revision']) is not int or target['state_revision'] < 1
                or target['id'] in seen):
            raise ValueError('Repair targets require unique IDs and exact version/state revisions')
        seen.add(target['id'])
    policy = validate_policy(value['policy'])
    if not policy['consult']:
        raise KnowledgeError('knowledge_audience_required', 'Une réparation exige une audience de consultation explicite.', 409)
    return {'targets': sorted((dict(target) for target in targets), key=lambda target: target['id']), 'policy': policy}


def read_plan(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 128_000:
        raise ValueError('Repair plan must be a bounded regular JSON file')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate repair plan field')
            result[key] = value
        return result
    return validate_plan(json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique))


def _key(key, target):
    return 'repair-audience:' + digest(key) + ':' + target['id']


def preview_targets(service, context, plan, idempotency_key=''):
    """Reauthorize all targets before the first mutation; recognize exact receipts."""
    context = service._context(context)
    service._require(context, 'knowledge.policy.manage', caller='human')
    service._require(context, 'knowledge.review', caller='human')
    result = []
    for target in plan['targets']:
        item = service.get(target['id'], version_id=target['version_id'], purpose='review', context=context)
        if (item['status'] != 'certified' or item['heads']['certified'] != target['version_id']
                or not item['capabilities']['can_edit_policy']):
            raise ProductError('knowledge_repair_target_conflict', 'Une cible n’est plus la version certifiée modifiable attendue.', 409)
        receipt = None
        if idempotency_key:
            with service._db(context) as db:
                receipt = db.execute('''SELECT operation,fingerprint,result_json FROM knowledge_receipts
                    WHERE tenant_id=? AND workspace_id=? AND actor_id=? AND idempotency_key=?''',
                    (context.tenant_id, context.workspace_id, context.actor_id, _key(idempotency_key, target))).fetchone()
        if receipt:
            expected = digest({'operation': 'policy', 'payload': [target['id'], plan['policy'],
                target['state_revision'], target['version_id']]})
            if receipt['operation'] != 'policy' or receipt['fingerprint'] != expected:
                raise KnowledgeError('idempotency_conflict', 'La clé désigne une autre réparation de cette connaissance.', 409)
            previous = json.loads(receipt['result_json'])
            if (item['state_revision'] != previous['state_revision'] or item['policy'] != plan['policy']
                    or previous['version_id'] != target['version_id']):
                raise ProductError('knowledge_repair_target_conflict', 'Une cible a changé après sa réparation ; préparez un nouveau plan.', 409)
            action = 'replayed'
        else:
            if item['state_revision'] != target['state_revision'] or item['policy'] != {'consult': [], 'exploit': []}:
                raise ProductError('knowledge_repair_target_conflict', 'Une cible ne correspond plus à la version sans audience attendue.', 409)
            action = 'change_policy'
        result.append({**target, 'action': action, 'policy_before': item['policy'], 'policy_after': plan['policy']})
    return result


def apply_targets(service, context, plan, idempotency_key):
    """Use existing individually atomic commands; a failed batch is resumable."""
    preview = preview_targets(service, context, plan, idempotency_key)
    result = []
    for target in preview:
        if target['action'] == 'replayed':
            result.append({'id': target['id'], 'replayed': True})
            continue
        item = service.change_policy(target['id'], policy=plan['policy'], version_id=target['version_id'],
            expected_revision=target['state_revision'], idempotency_key=_key(idempotency_key, target), context=context)
        result.append({'id': item['id'], 'version_id': item['version_id'], 'state_revision': item['state_revision'],
            'replayed': bool(item.get('replayed'))})
    return result


@contextmanager
def _authority(config, workspace_id, actor_id, connector_registry):
    from .admin_service import AdminService
    from .knowledge_authority import ProductKnowledge
    from .runtime_bridge import RuntimeBridge
    from .store import ProductStore
    settings = config.persistence.scoped(config.tenant_id) if config.persistence else None
    store = ProductStore(config.state, persistence=settings)
    bridge = RuntimeBridge(config, store, connector_registry=connector_registry)
    try:
        # An OS operator selects an existing human actor; this grants no new IAM permissions.
        admin = AdminService(store, config, SimpleNamespace(is_operator=lambda _: False), connector_registry=connector_registry)
        authority = ProductKnowledge(config, store, bridge, admin,
            lambda principal, workspace: store.effective_workspace(admin.workspace(workspace), principal))
        context = authority.context(actor_id, workspace_id)
        with store.read_db() as db:
            if db.execute("SELECT 1 FROM tasks WHERE status IN ('queued','running','waiting','finalizing') LIMIT 1").fetchone():
                raise ProductError('maintenance_required', 'Des traitements sont encore actifs ; terminez-les avant la réparation.', 409)
        yield authority.service(workspace_id), context
    finally:
        bridge.close()
        store.close()


def repair_audiences(config_path, workspace_id, *, actor_id, plan, apply=False, quiescent=False,
                     backup_output=None, idempotency_key='', binary_dir=None, connector_registry=None):
    from .config import ProductConfig
    from harness.persistence.backup import backup_product, backup_sqlite_product
    from harness.product_release import _atomic_json
    plan = validate_plan(plan)
    if (not isinstance(idempotency_key, str) or len(idempotency_key) > 256
            or any(ord(char) < 32 for char in idempotency_key)):
        raise ValueError('Invalid repair idempotency key')
    if apply and (not quiescent or not backup_output or not idempotency_key):
        raise ProductError('maintenance_required', 'Confirmez l’arrêt des writers et fournissez une sauvegarde neuve et une clé de reprise.', 409)
    config = ProductConfig.load(config_path)
    with _authority(config, workspace_id, actor_id, connector_registry) as (service, context):
        preview = preview_targets(service, context, plan, idempotency_key)
    result = {'status': 'dry_run', 'workspace_id': workspace_id, 'targets': preview,
        'workspace_default_changed': False, 'sources_contacted': False, 'models_called': 0}
    if not apply:
        return result
    if all(target['action'] == 'replayed' for target in preview):
        return dict(result, status='already_applied')
    # The complete product backup runs without open store locks. The second
    # preview and per-command compare-and-swap fence every subsequent change.
    if config.persistence and config.persistence.mode == 'postgres':
        backup_product(config, backup_output, quiescent=True, binary_dir=binary_dir, connector_registry=connector_registry)
    else:
        backup_sqlite_product(config, backup_output, quiescent=True, connector_registry=connector_registry)
    _atomic_json(Path(backup_output) / 'knowledge-audience-repair.json', {
        'tenant_id': config.tenant_id, 'workspace_id': workspace_id, 'actor_id': actor_id,
        'idempotency_key_sha256': digest(idempotency_key), 'plan': plan,
        'backup_manifest_sha256': hashlib.sha256((Path(backup_output) / 'manifest.json').read_bytes()).hexdigest(),
    })
    with _authority(config, workspace_id, actor_id, connector_registry) as (service, context):
        applied = apply_targets(service, context, plan, idempotency_key)
    return dict(result, status='applied', results=applied, backup=str(backup_output))
