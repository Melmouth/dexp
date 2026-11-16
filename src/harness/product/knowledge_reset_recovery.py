"""Reconcile a failed SQLite reset only after proving its complete rollback.

No authority is restored or rewritten here. Unknown, partially committed or
changed state keeps the maintenance marker and requires inspection/restoration.
"""
from __future__ import annotations

from contextlib import ExitStack, closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3

from harness.persistence.backup import _local_state_roots, _local_workspace_inventory, _local_sqlite_authorities
from harness.product_release import _atomic_json, digest
from .config import ProductConfig
from .knowledge_reset import _EXCLUDED, _active_jobs, _discover, _fsync_directory, _safe_path, _quote, RESTORE_MARKER
from .store import ProductError


def _refuse(message):
    raise ProductError('knowledge_reset_recovery_refused', message, 409)


def _read(path,*,with_sha256=False):
    path=_safe_path(path)
    if not path.is_file() or path.stat().st_size>4_000_000:
        _refuse('Le reçu de maintenance est absent ou invalide.')
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:_refuse('Le reçu contient des clés ambiguës.')
            result[key]=value
        return result
    raw=path.read_bytes()
    value=json.loads(raw,object_pairs_hook=unique)
    return (value,hashlib.sha256(raw).hexdigest()) if with_sha256 else value


def _snapshot(path):
    """Logical equality includes schemas, triggers, all table rows and FTS data."""
    with closing(sqlite3.connect(_safe_path(path).as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('BEGIN')
        if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)] or db.execute('PRAGMA foreign_key_check').fetchone():
            _refuse('Une autorité exige une inspection d’intégrité avant reprise.')
        schema=db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        result={'schema_sha256':hashlib.sha256(json.dumps(schema,ensure_ascii=False).encode()).hexdigest(),'tables':{}}
        for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            columns=[row[1] for row in db.execute('PRAGMA table_info('+_quote(name)+')')]
            if not columns:_refuse('Une table interne ne peut pas être vérifiée.')
            order=','.join(_quote(column) for column in columns)
            hashed=hashlib.sha256();count=0
            for row in db.execute('SELECT * FROM '+_quote(name)+' ORDER BY '+order):
                values=[{'bytes':value.hex()} if isinstance(value,bytes) else
                        {'float':value.hex()} if isinstance(value,float) else value for value in row]
                encoded=json.dumps(values,ensure_ascii=False,separators=(',',':')).encode()
                hashed.update(len(encoded).to_bytes(8,'big'));hashed.update(encoded);count+=1
            result['tables'][name]={'rows':count,'sha256':hashed.hexdigest()}
        return result


def recover_reset(config_path,workspace_id,*,operator_id,idempotency_key=None,journal_id=None,quiescent=False,
                  confirm_verified_rollback=False,connector_registry=None,
                  reviewed_backup_manifest_sha256=None,reviewed_extra_manifest_sha256=None):
    if not quiescent or not confirm_verified_rollback:
        _refuse('Confirmez l’arrêt des writers et la vérification du rollback.')
    for value in (operator_id,):
        if not isinstance(value,str) or not value or len(value)>512 or any(ord(c)<32 for c in value):
            _refuse('L’identité et la clé de maintenance sont requises.')
    if (idempotency_key is None)==(journal_id is None):
        _refuse('Désignez la maintenance par sa clé ou par son identifiant de journal exact.')
    if idempotency_key is not None:
        if (not isinstance(idempotency_key,str) or not idempotency_key or len(idempotency_key)>512
                or any(ord(c)<32 for c in idempotency_key)):
            _refuse('La clé de maintenance est invalide.')
        journal_id=hashlib.sha256(idempotency_key.encode()).hexdigest()
    if not isinstance(journal_id,str) or not re.fullmatch('[0-9a-f]{64}',journal_id):
        _refuse('L’identifiant de journal est invalide.')
    config=ProductConfig.load(Path(config_path))
    if config.persistence is not None and config.persistence.mode!='sqlite':
        _refuse('Cette reprise concerne uniquement une maintenance SQLite arrêtée.')
    root=_safe_path(config.state);primary=_safe_path(root/'product.sqlite3')
    journal=_safe_path(root/'knowledge-reset-log'/(journal_id+'.json'))
    saved=_read(journal);marker=root/RESTORE_MARKER
    if saved.get('operation')!='knowledge.reset' or saved.get('workspace_id')!=workspace_id:
        _refuse('Le reçu ne désigne pas la maintenance de cet espace.')
    if saved.get('status')=='rolled_back_verified' and not marker.exists():
        return dict(saved['recovery']['result'],replayed=True)
    if saved.get('status') not in {'failed_requires_review','rolled_back_verified'}:
        _refuse('L’état de cette maintenance doit être inspecté ; aucun marqueur n’a été retiré.')
    if not marker.is_file():_refuse('Le verrou de cette maintenance est absent ; une inspection est requise.')
    original_marker=_safe_path(marker).read_bytes();pending=_read(marker)
    backup=_safe_path(saved['backup'])
    if pending.get('operation')!='knowledge.reset' or pending.get('journal')!=str(journal) or pending.get('backup')!=str(backup):
        _refuse('Le verrou et le reçu ne désignent pas la même sauvegarde.')
    manifest,main_hash=_read(backup/'manifest.json',with_sha256=True)
    extra,extra_hash=_read(backup/'knowledge-reset-extra/manifest.json',with_sha256=True)
    if manifest.get('kind')!='sqlite_product' or extra.get('source_copied') is not False:
        _refuse('Une sauvegarde SQLite de produit complète est requise.')
    pins=(saved.get('backup_manifest_sha256'),saved.get('extra_manifest_sha256'))
    historical_receipt_reviewed=all(value is None for value in pins)
    if historical_receipt_reviewed:
        # Historical receipts did not pin their manifests. Their upgrade is an
        # explicit operator attestation, never an automatic trust fallback.
        pins=(reviewed_backup_manifest_sha256,reviewed_extra_manifest_sha256)
        if not all(isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) for value in pins):
            _refuse('Cet ancien reçu exige les deux empreintes de manifestes revues explicitement par l’opérateur.')
    elif not all(isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) for value in pins):
        _refuse('Les empreintes du reçu sont incomplètes ou invalides ; conserver le verrou.')
    if pins!=(main_hash,extra_hash):
        _refuse('Un manifeste de sauvegarde a changé depuis sa vérification.')
    with closing(sqlite3.connect(primary.as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row;_active_jobs(db)
        workspaces,_,_=_local_workspace_inventory(config,db,connector_registry=connector_registry)
    if not any(workspace.id==workspace_id for workspace in workspaces):
        _refuse('L’espace de la maintenance n’est plus configuré.')
    roots={key:_safe_path(value) for key,value in _local_state_roots(config,workspaces,
            connector_registry=connector_registry).items()}
    entries=[]
    for item in manifest.get('databases',[]):
        scope=roots.get(item.get('scope'))
        name=PurePosixPath(item.get('logical_name',''))
        if scope is None or not name.parts or name.is_absolute() or '..' in name.parts:
            _refuse('La sauvegarde contient une autorité hors du périmètre actuel.')
        entries.append((scope.joinpath(*name.parts),item))
    workspace_roots=[value for key,value in roots.items() if key.startswith('workspace:')]
    for item in extra.get('databases',[]):
        target=_safe_path(item.get('path',''))
        if not any(target.is_relative_to(value) and target!=value for value in workspace_roots):
            _refuse('Un catalogue complémentaire sort du périmètre de maintenance.')
        entries.append((target,item))
    if not entries or not any(target==primary for target,_ in entries):
        _refuse('La sauvegarde ne couvre pas l’autorité principale.')
    checked={};verified_snapshots={}
    with ExitStack() as locks:
        import fcntl
        for value in sorted(set(roots.values())):
            stream=locks.enter_context(_safe_path(value/'.owner.lock').open('a+b'))
            try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:_refuse('Une autorité conserve un writer actif.')
        expected={(scope,name) for scope,name,_ in _local_sqlite_authorities(roots)}
        declared=[(item.get('scope'),item.get('logical_name')) for item in manifest.get('databases',[])]
        if len(declared)!=len(set(declared)) or set(declared)!=expected:
            _refuse('L’inventaire des autorités actives diffère de la sauvegarde.')
        original=set(saved.get('catalogue_authorities',saved.get('inventory',{})))
        target_root=roots['workspace:'+workspace_id]
        adopted=[]
        for value in original:
            path=_safe_path(value)
            if not path.is_relative_to(target_root):_refuse('Un catalogue du reçu sort de cet espace.')
            adopted.append(path.relative_to(target_root).as_posix())
        current={str(path) for path in _discover(target_root,set(),adopted)}
        declared_extra=[item.get('path') for item in extra.get('databases',[])]
        if (not original or current!=original or len(declared_extra)!=len(set(declared_extra))
                or set(declared_extra)!=current):
            _refuse('L’inventaire des catalogues KM a changé ; conserver le verrou.')
        for target,item in entries:
            target=_safe_path(target)
            relative=PurePosixPath(item.get('archive',''))
            if (not relative.parts or relative.is_absolute() or '..' in relative.parts
                    or relative.parts[0] not in {'databases','knowledge-reset-extra'}
                    or any(part.lower() in _EXCLUDED for part in relative.parts)):
                _refuse('Un chemin de sauvegarde est invalide.')
            snapshot=_safe_path(backup.joinpath(*relative.parts))
            if digest(snapshot)!=item.get('sha256'):
                _refuse('La sauvegarde a changé depuis la maintenance.')
            verified_snapshots[snapshot]=item['sha256']
            if any(part.lower() in _EXCLUDED for part in target.parts):
                _refuse('Une autorité ne peut pas être un répertoire de secrets.')
            before=_snapshot(snapshot);current=_snapshot(target)
            if before!=current:
                _refuse('L’état actif diffère de la sauvegarde ; conserver le verrou et inspecter ou restaurer.')
            checked[str(target)]={'backup_sha256':item['sha256'],
                'logical_sha256':hashlib.sha256(json.dumps(current,sort_keys=True).encode()).hexdigest(),
                'tables':len(current['tables'])}
        if marker.read_bytes()!=original_marker:
            _refuse('Le verrou a changé pendant la vérification.')
        if pins!=(digest(backup/'manifest.json'),digest(backup/'knowledge-reset-extra/manifest.json')):
            _refuse('Les manifestes ont changé pendant la vérification.')
        if any(digest(path)!=expected for path,expected in verified_snapshots.items()):
            _refuse('Une sauvegarde a changé pendant la vérification ; conserver le verrou.')
        result={'status':'rolled_back_verified','workspace_id':workspace_id,'operator_id':operator_id,
            'authorities_verified':len(checked),'state_rewritten':False,'sources_contacted':False,
            'models_called':0,'retry_requires_new_key':True,'replayed':False,
            'historical_receipt_reviewed':historical_receipt_reviewed}
        saved.update(status='rolled_back_verified',recovery={'operator_id':operator_id,
            'verified_at':datetime.now(timezone.utc).isoformat(),'previous_status':saved['status'],
            'authorities':checked,'result':result})
        saved.update(backup_manifest_sha256=pins[0],extra_manifest_sha256=pins[1])
        _atomic_json(journal,saved);marker.unlink();_fsync_directory(root)
        return result
