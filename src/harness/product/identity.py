"""Stable product identities and operator-selected exclusive authentication.

Only this trusted service can access credentials. Public summaries and audit
records never contain password hashes, submitted passwords or bearer tokens.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import hashlib
import json
import re
import secrets
import threading
import unicodedata
from uuid import uuid4
from urllib.parse import urlparse

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError, InvalidHashError

from harness.persistence.security import state_scope
from .auth import Principal, OIDCAuthenticator, user_identifier
from .store import ProductError, encode, fingerprint

_HASH_SLOTS = threading.BoundedSemaphore(2)
_HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1, type=Type.ID)
# A fixed encoded random dummy hash makes unknown and known accounts use the
# same Argon2 workload. No real account uses this credential.
_DUMMY = '$argon2id$v=19$m=65536,t=3,p=1$SXZKZHh4cUY3c2VweXhKNA$bvabjIq6xMPJ/4HDeeO2g7M7R5lAqDq0kSN1i9hnwPw'


def normalize_username(value):
    if not isinstance(value, str):
        raise ProductError('invalid_username', 'Identifiant de connexion invalide.', 400)
    value = unicodedata.normalize('NFKC', value).strip()
    if not re.fullmatch(r'[\w.@+-]{1,128}', value, re.UNICODE):
        raise ProductError('invalid_username', 'Identifiant de connexion invalide.', 400)
    return value, value.casefold()


def _password(value, *, demo=False):
    if not isinstance(value, str) or not (4 if demo else 12) <= len(value) <= 1024 or '\x00' in value:
        raise ProductError('invalid_password', 'Le mot de passe doit contenir entre 12 et 1024 caractères.', 400)
    return value


def _hash(value):
    if not _HASH_SLOTS.acquire(blocking=False):
        raise ProductError('login_capacity_reached', 'La connexion est occupée ; réessayez.', 429)
    try:
        return _HASHER.hash(value)
    finally:
        _HASH_SLOTS.release()


def _verify(encoded, value):
    if not _HASH_SLOTS.acquire(blocking=False):
        raise ProductError('login_capacity_reached', 'La connexion est occupée ; réessayez.', 429)
    try:
        try:
            return _HASHER.verify(encoded, value)
        except (VerificationError, InvalidHashError, TypeError):
            return False
    finally:
        _HASH_SLOTS.release()


def _denied():
    return ProductError('authentication_required', 'Identifiant ou mot de passe incorrect.', 401)


class IdentityService:
    def __init__(self, store, config):
        self.store, self.config = store, config
        self.tenant = config.tenant_id

    @contextmanager
    def _db(self, *, write=False):
        with state_scope(service=True):
            with (self.store.db() if write else self.store.read_db()) as db:
                if (db.execute('SELECT 1 FROM identity_auth_config WHERE tenant_id<>? LIMIT 1',(self.tenant,)).fetchone()
                        or db.execute('SELECT 1 FROM collab_workspaces WHERE tenant_id<>? LIMIT 1',(self.tenant,)).fetchone()):
                    raise ProductError('identity_tenant_conflict','Cet état appartient à un autre tenant.',409)
                if write and self.store.is_postgres:
                    # The tenant singleton serializes mode, admin survivability,
                    # credentials and quotas between independent API processes.
                    db.execute('SELECT tenant_id FROM identity_auth_config WHERE tenant_id=? FOR UPDATE', (self.tenant,))
                yield db

    def _mode(self, db, *, required=None):
        row = db.execute('SELECT * FROM identity_auth_config WHERE tenant_id=?', (self.tenant,)).fetchone()
        if row is None or row['mode'] != self.config.authentication_mode:
            raise ProductError('authentication_mode_drift', 'Le mode de connexion doit être validé par l’opérateur.', 503)
        if required is not None and row['mode'] != required:
            raise ProductError('authentication_mode_denied', 'Cette méthode de connexion est désactivée.', 403)
        return row

    def admit_mode(self):
        with self._db(write=True) as db:
            db.execute('INSERT INTO identity_auth_config(tenant_id,mode,revision) VALUES(?,?,1) '
                       'ON CONFLICT(tenant_id) DO NOTHING', (self.tenant, self.config.authentication_mode))
            return dict(self._mode(db))

    def _row(self, db, user_id):
        return db.execute('SELECT i.*,c.username,c.normalized_username,c.password_hash,c.credential_version,c.force_change '
            'FROM product_identities i LEFT JOIN local_credentials c ON c.user_id=i.user_id '
            'WHERE i.user_id=? AND i.tenant_id=?', (user_id, self.tenant)).fetchone()

    def _active(self, db, row):
        legacy = (db.execute('SELECT status FROM authz_users WHERE id=?', (row['user_id'],)).fetchone()
                  if row is not None else None)
        return row is not None and row['status'] == 'active' and (legacy is None or legacy['status'] == 'active')

    def _summary(self, row):
        return {'user_id': row['user_id'], 'display_name': row['display_name'], 'username': row['username'],
                'authentication_method': self.config.authentication_mode,
                'password_change_required': bool(row['force_change']) if self.config.authentication_mode == 'local' else False,
                'status': row['status'], 'credential_admin': bool(row['credential_admin']), 'revision': row['revision']}

    def user_summary(self, user_id):
        with self._db() as db:
            row = self._row(db, user_id)
            return self._summary(row) if row is not None else None

    def _require_admin(self, db, actor):
        self._mode(db)
        row = self._row(db, actor.user_id)
        if not self._active(db, row) or not row['credential_admin']:
            raise ProductError('credential_administration_denied', 'Administration globale des comptes requise.', 403)
        if self.config.authentication_mode == 'local' and (row['force_change'] or
                actor.credential_version != row['credential_version']):
            raise ProductError('identity_revoked', 'Reconnectez-vous avant cette opération.', 401)
        return row

    def require_credential_admin(self, user):
        with self._db() as db:
            self._require_admin(db, user)

    def is_credential_admin(self, user):
        try:
            self.require_credential_admin(user)
            return True
        except ProductError:
            return False

    def state(self, actor):
        with self._db() as db:
            mode = self._mode(db)
            self._require_admin(db, actor)
            users = [self._summary(self._row(db, row[0])) for row in db.execute(
                'SELECT user_id FROM product_identities WHERE tenant_id=? ORDER BY display_name,user_id', (self.tenant,))]
            return {'mode': mode['mode'], 'can_manage_credentials': mode['mode'] == 'local',
                    'users': users, 'revision': mode['revision']}

    def list_local_users(self, actor):
        return self.state(actor)['users']

    def _audit(self, db, actor, action, user_id, *, changes_identity=True):
        db.execute('INSERT INTO identity_audit VALUES(?,?,?,?,?,?)',
                   (uuid4().hex, self.tenant, actor, action, user_id, self.store.clock()))
        if changes_identity:
            db.execute('UPDATE identity_auth_config SET revision=revision+1 WHERE tenant_id=?', (self.tenant,))

    def _ensure_identity(self, db, user_id, display_name):
        if not isinstance(user_id,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}',user_id):
            raise ProductError('invalid_identity','Identifiant interne invalide.',400)
        if not isinstance(display_name, str) or not 1 <= len(display_name.strip()) <= 200 or any(ord(c)<32 for c in display_name):
            raise ProductError('invalid_display_name', 'Nom d’affichage invalide.', 400)
        old = db.execute('SELECT display_name,status FROM authz_users WHERE id=?', (user_id,)).fetchone()
        status = old['status'] if old is not None else 'active'
        display_name = old['display_name'] if old is not None else display_name
        db.execute('INSERT INTO product_identities VALUES(?,?,?,?,0,1,?) ON CONFLICT(user_id) DO NOTHING',
                   (user_id, self.tenant, display_name.strip(), status, self.store.clock()))
        row = self._row(db, user_id)
        if row is None:
            raise ProductError('identity_tenant_conflict', 'Cette identité appartient à un autre tenant.', 409)
        db.execute('INSERT INTO authz_users VALUES(?,?,?) ON CONFLICT(id) DO NOTHING', (user_id, display_name.strip(), status))
        return row

    def _revoke(self, db, user_id):
        db.execute('DELETE FROM local_auth_tokens WHERE tenant_id=? AND user_id=?', (self.tenant, user_id))
        db.execute('UPDATE local_credentials SET credential_version=credential_version+1 WHERE user_id=?', (user_id,))
        db.execute('INSERT INTO revoked_users(user_id,before_time) VALUES(?,?) '
                   'ON CONFLICT(user_id) DO UPDATE SET before_time=excluded.before_time', (user_id, self.store.clock()))

    def _surviving_admin(self, db, *, mode=None, issuer=None):
        mode = mode or self.config.authentication_mode
        rows = db.execute("SELECT user_id FROM product_identities WHERE tenant_id=? AND credential_admin=1 AND status='active'", (self.tenant,)).fetchall()
        for item in rows:
            row = self._row(db, item[0])
            if not self._active(db, row):
                continue
            if mode == 'local' and row['password_hash']:
                return True
            if mode == 'oidc' and db.execute('SELECT 1 FROM oidc_identity_links WHERE tenant_id=? AND user_id=? AND issuer=?',
                    (self.tenant, row['user_id'], issuer or self.config.issuer)).fetchone():
                return True
        return False

    def _guard_admin(self, db):
        if not self._surviving_admin(db):
            raise ProductError('last_credential_admin', 'Le dernier administrateur global actif doit être conservé.', 409)

    def _operation(self, db, actor_id, key, payload, password=None):
        if key is None:
            return None, None
        if not isinstance(key, str) or not 1 <= len(key) <= 256:
            raise ProductError('invalid_idempotency_key', 'Clé de commande invalide.', 400)
        digest = fingerprint(payload)
        row = db.execute('SELECT * FROM identity_operations WHERE tenant_id=? AND actor_id=? AND key=?',
                         (self.tenant, actor_id, key)).fetchone()
        if row is not None:
            if row['input_hash'] != digest or bool(row['secret_hash']) != (password is not None) or (
                    password is not None and not _verify(row['secret_hash'], password)):
                raise ProductError('idempotency_conflict', 'Cette clé désigne une autre commande.', 409)
            return json.loads(row['result']), digest
        return None, digest

    def _record(self, db, actor_id, key, digest, result, secret_hash=None):
        if key is not None:
            db.execute('INSERT INTO identity_operations VALUES(?,?,?,?,?,?)',
                       (self.tenant, actor_id, key, digest, secret_hash, encode(result)))
        return result

    @staticmethod
    def _revision(actual, expected):
        if expected is not None and expected != actual:
            raise ProductError('identity_revision_conflict', 'Le compte a changé ; rechargez la page.', 409)

    def bootstrap_local(self, username, password, display_name, *, user_id=None, force_change=True,
                        credential_admin=True, demo=False):
        """Explicit operator creation/adoption; existing credentials are not reset."""
        username, normalized = normalize_username(username)
        _password(password, demo=demo)
        hashed = _hash(password)
        with self._db(write=True) as db:
            db.execute('INSERT INTO identity_auth_config VALUES(?,?,1) ON CONFLICT(tenant_id) DO NOTHING',
                       (self.tenant,self.config.authentication_mode))
            existing = db.execute('SELECT user_id FROM local_credentials WHERE tenant_id=? AND normalized_username=?',
                                  (self.tenant, normalized)).fetchone()
            user_id = user_id or (existing[0] if existing else uuid4().hex)
            if existing and existing[0] != user_id:
                raise ProductError('username_conflict', 'Cet identifiant est déjà utilisé.', 409)
            row = self._ensure_identity(db, user_id, display_name)
            if row['password_hash']:
                return self._summary(row)
            db.execute('INSERT INTO local_credentials VALUES(?,?,?,?,?,1,?)',
                       (user_id, self.tenant, username, normalized, hashed, int(force_change)))
            if credential_admin:
                db.execute('UPDATE product_identities SET credential_admin=1 WHERE user_id=?', (user_id,))
            self._audit(db, 'operator', 'local.bootstrap', user_id)
            return self._summary(self._row(db, user_id))

    def create_local(self, username, password, display_name, *, actor, user_id=None, force_change=True,
                     credential_admin=False, expected_revision=None, idempotency_key=None):
        self.require_credential_admin(actor)
        username, normalized = normalize_username(username)
        hashed = _hash(_password(password))
        payload = {'action':'create','username':username,'display_name':display_name,'user_id':user_id,
                   'force_change':force_change,'credential_admin':credential_admin,'expected_revision':expected_revision}
        with self._db(write=True) as db:
            self._mode(db, required='local'); self._require_admin(db, actor)
            replay, digest = self._operation(db, actor.user_id, idempotency_key, payload, password)
            if replay is not None:return replay
            self._revision(self._mode(db)['revision'], expected_revision)
            if db.execute('SELECT 1 FROM local_credentials WHERE tenant_id=? AND normalized_username=?',
                          (self.tenant, normalized)).fetchone():
                raise ProductError('username_conflict', 'Cet identifiant est déjà utilisé.', 409)
            user_id = user_id or uuid4().hex
            if self._row(db, user_id) is not None:
                raise ProductError('identity_exists', 'Cette identité existe déjà.', 409)
            self._ensure_identity(db, user_id, display_name)
            db.execute('INSERT INTO local_credentials VALUES(?,?,?,?,?,1,?)',
                       (user_id,self.tenant,username,normalized,hashed,int(force_change)))
            if credential_admin:db.execute('UPDATE product_identities SET credential_admin=1 WHERE user_id=?', (user_id,))
            self._audit(db, actor.user_id, 'local.create', user_id)
            return self._record(db,actor.user_id,idempotency_key,digest,self._summary(self._row(db,user_id)),hashed)

    def update_local(self, actor, user_id, *, username=None, display_name=None, enabled=None,
                     expected_revision=None, idempotency_key=None):
        normalized = normalize_username(username) if username is not None else None
        payload = dict(action='update',user_id=user_id,username=username,display_name=display_name,enabled=enabled,
                       expected_revision=expected_revision)
        with self._db(write=True) as db:
            self._mode(db, required='local');self._require_admin(db, actor)
            replay,digest = self._operation(db,actor.user_id,idempotency_key,payload)
            if replay is not None:return replay
            row=self._row(db,user_id)
            if row is None or row['password_hash'] is None:raise ProductError('unknown_identity','Compte inconnu.',404)
            self._revision(row['revision'],expected_revision)
            if normalized is not None:
                other=db.execute('SELECT user_id FROM local_credentials WHERE tenant_id=? AND normalized_username=?',
                                 (self.tenant,normalized[1])).fetchone()
                if other and other[0]!=user_id:raise ProductError('username_conflict','Cet identifiant est déjà utilisé.',409)
                db.execute('UPDATE local_credentials SET username=?,normalized_username=? WHERE user_id=?', (*normalized,user_id))
            if display_name is not None:
                self._ensure_identity(db,user_id,display_name)
                db.execute('UPDATE product_identities SET display_name=? WHERE user_id=?',(display_name.strip(),user_id))
                db.execute('UPDATE authz_users SET display_name=? WHERE id=?',(display_name.strip(),user_id))
            if enabled is not None:
                status='active' if enabled else 'disabled'
                prior=db.execute('SELECT status FROM authz_users WHERE id=?',(user_id,)).fetchone()
                if row['status']!=status or prior is None or prior['status']!=status:
                    db.execute('UPDATE product_identities SET status=? WHERE user_id=?',(status,user_id))
                    db.execute('UPDATE authz_users SET status=? WHERE id=?',(status,user_id))
                    self._revoke(db,user_id)
                    self._guard_admin(db)
            db.execute('UPDATE product_identities SET revision=revision+1 WHERE user_id=?',(user_id,))
            self._audit(db,actor.user_id,'local.update',user_id)
            return self._record(db,actor.user_id,idempotency_key,digest,self._summary(self._row(db,user_id)))

    def rename_local(self, actor, user_id, username, **kwargs):
        return self.update_local(actor,user_id,username=username,**kwargs)

    def set_enabled(self, actor, user_id, enabled, **kwargs):
        return self.update_local(actor,user_id,enabled=enabled,**kwargs)

    def reset_password(self, actor, user_id, password, *, force_change=True, expected_revision=None, idempotency_key=None):
        with self._db() as db:
            self._mode(db,required='local');self._require_admin(db,actor)
        hashed=_hash(_password(password))
        payload=dict(action='reset',user_id=user_id,force_change=force_change,expected_revision=expected_revision)
        with self._db(write=True) as db:
            self._mode(db,required='local');self._require_admin(db,actor)
            replay,digest=self._operation(db,actor.user_id,idempotency_key,payload,password)
            if replay is not None:return replay
            row=self._row(db,user_id)
            if row is None or not row['password_hash']:raise ProductError('unknown_identity','Compte inconnu.',404)
            self._revision(row['revision'],expected_revision)
            db.execute('UPDATE local_credentials SET password_hash=?,force_change=? WHERE user_id=?',(hashed,int(force_change),user_id))
            self._revoke(db,user_id)
            db.execute('UPDATE product_identities SET revision=revision+1 WHERE user_id=?',(user_id,))
            self._audit(db,actor.user_id,'local.password_reset',user_id)
            return self._record(db,actor.user_id,idempotency_key,digest,self._summary(self._row(db,user_id)),hashed)

    def change_password(self, user, current_password, new_password, *, idempotency_key=None):
        _password(new_password)
        if not isinstance(current_password,str) or len(current_password)>1024:raise _denied()
        payload={'action':'change_password','user_id':user.user_id}
        secret=encode([current_password,new_password])
        self._rate_limit('password:'+user.user_id, 'self')
        with self._db() as db:
            self._mode(db,required='local');row=self._row(db,user.user_id)
            if not self._active(db,row) or user.credential_version!=row['credential_version']:raise _denied()
            replay,digest=self._operation(db,user.user_id,idempotency_key,payload,secret)
            if replay is not None:return replay
            current_hash=row['password_hash'];version=row['credential_version']
        if not _verify(current_hash,current_password):
            raise ProductError('current_password_invalid','Le mot de passe actuel est incorrect.',400)
        hashed=_hash(new_password)
        operation_hash=_hash(secret) if idempotency_key is not None else None
        with self._db(write=True) as db:
            self._mode(db,required='local');row=self._row(db,user.user_id)
            if not self._active(db,row) or row['credential_version']!=version:raise _denied()
            replay,digest=self._operation(db,user.user_id,idempotency_key,payload,secret)
            if replay is not None:return replay
            db.execute('UPDATE local_credentials SET password_hash=?,force_change=0 WHERE user_id=?',(hashed,user.user_id))
            self._revoke(db,user.user_id)
            db.execute('UPDATE product_identities SET revision=revision+1 WHERE user_id=?',(user.user_id,))
            self._audit(db,user.user_id,'local.password_change',user.user_id)
            return self._record(db,user.user_id,idempotency_key,digest,self._summary(self._row(db,user.user_id)),operation_hash)

    def grant_credential_admin(self, user_id, enabled=True):
        """Explicit operator authority, distinct from every workspace role."""
        with self._db(write=True) as db:
            row=self._row(db,user_id)
            if row is None:raise ProductError('unknown_identity','Compte inconnu.',404)
            db.execute('UPDATE product_identities SET credential_admin=?,revision=revision+1 WHERE user_id=?',(int(enabled),user_id))
            self._guard_admin(db)
            self._audit(db,'operator','identity.global_admin',user_id)
            return self._summary(self._row(db,user_id))

    def recover_local_admin(self, user_id, password, *, force_change=True):
        hashed=_hash(_password(password))
        with self._db(write=True) as db:
            row=self._row(db,user_id)
            if row is None or not row['password_hash']:raise ProductError('unknown_identity','Compte inconnu.',404)
            db.execute("UPDATE product_identities SET status='active',credential_admin=1,revision=revision+1 WHERE user_id=?",(user_id,))
            db.execute("UPDATE authz_users SET status='active' WHERE id=?",(user_id,))
            db.execute('UPDATE local_credentials SET password_hash=?,force_change=? WHERE user_id=?',(hashed,int(force_change),user_id))
            self._revoke(db,user_id);self._audit(db,'operator','local.admin_recovery',user_id)
            return self._summary(self._row(db,user_id))

    def _link(self, db, user_id, issuer, subject):
        if not isinstance(issuer,str) or not issuer.startswith('https://') or len(issuer)>2048 or not isinstance(subject,str) or not 1<=len(subject)<=256:
            raise ProductError('invalid_oidc_link','Liaison OIDC invalide.',400)
        if self._row(db,user_id) is None:
            old=db.execute('SELECT display_name FROM authz_users WHERE id=?',(user_id,)).fetchone()
            if old is None:raise ProductError('unknown_identity','Compte inconnu.',404)
            self._ensure_identity(db,user_id,old[0])
        old=db.execute('SELECT user_id FROM oidc_identity_links WHERE tenant_id=? AND issuer=? AND subject=?',(self.tenant,issuer,subject)).fetchone()
        if old is not None and old[0]!=user_id:raise ProductError('oidc_link_conflict','Cette identité OIDC est déjà liée.',409)
        db.execute('INSERT INTO oidc_identity_links VALUES(?,?,?,?) ON CONFLICT(tenant_id,issuer,subject) DO NOTHING',
                   (self.tenant,issuer,subject,user_id))

    def link_oidc(self, user_id, issuer, subject):
        with self._db(write=True) as db:
            self._link(db,user_id,issuer,subject);self._audit(db,'operator','oidc.link',user_id)
        return self.user_summary(user_id)

    def validate_mode(self, mode, *, oidc_links=()):
        if mode not in ('local','oidc'):raise ProductError('invalid_authentication_mode','Mode invalide.',400)
        links=list(oidc_links)
        with self._db() as db:
            mapping={}
            for link in links:
                if set(link)!={'user_id','issuer','subject'}:raise ProductError('invalid_oidc_link','Liaison invalide.',400)
                row=self._row(db,link['user_id'])
                if row is None:raise ProductError('unknown_identity','Compte inconnu.',404)
                key=(link['issuer'],link['subject'])
                old=db.execute('SELECT user_id FROM oidc_identity_links WHERE tenant_id=? AND issuer=? AND subject=?',
                               (self.tenant,*key)).fetchone()
                if (old is not None and old[0]!=link['user_id']) or (key in mapping and mapping[key]!=link['user_id']):
                    raise ProductError('oidc_link_conflict','Liaison OIDC contradictoire.',409)
                mapping[key]=link['user_id']
            reachable=self._surviving_admin(db,mode=mode)
            if mode=='oidc':
                if not all(getattr(self.config,name) for name in ('issuer','audience','jwks_url',
                        'authorization_endpoint','token_endpoint','client_id','redirect_uri')):
                    raise ProductError('oidc_configuration_required','La configuration OIDC complète est requise.',400)
                for name in ('issuer','jwks_url','authorization_endpoint','token_endpoint','redirect_uri'):
                    endpoint=urlparse(getattr(self.config,name))
                    if (endpoint.scheme!='https' or not endpoint.netloc or endpoint.username or endpoint.password
                            or endpoint.fragment or (name in ('issuer','jwks_url') and endpoint.query)):
                        raise ProductError('oidc_configuration_required','La configuration OIDC HTTPS est invalide.',400)
                for link in links:
                    row=self._row(db,link['user_id'])
                    if link['issuer']==self.config.issuer and row['credential_admin'] and self._active(db,row):reachable=True
            if not reachable:raise ProductError('last_credential_admin','Aucun administrateur global ne pourra se connecter.',409)
            return {'mode':mode,'ready':True,'oidc_links':len(links),'requires_restart':True}

    def switch_mode(self, mode, *, oidc_links=()):
        self.validate_mode(mode,oidc_links=oidc_links)
        with self._db(write=True) as db:
            for link in oidc_links:self._link(db,**link)
            if not self._surviving_admin(db,mode=mode):raise ProductError('last_credential_admin','Aucun administrateur global actif.',409)
            db.execute('UPDATE identity_auth_config SET mode=?,revision=revision+1 WHERE tenant_id=?',(mode,self.tenant))
            for row in db.execute('SELECT user_id FROM product_identities WHERE tenant_id=?',(self.tenant,)).fetchall():self._revoke(db,row[0])
            db.execute('DELETE FROM private_auth_state')
            self._audit(db,'operator','authentication.mode_change','')
        return {'mode':mode,'status':'changed','requires_restart':True}

    def _rate_limit(self, username, peer):
        now=self.store.clock();duration=self.config.local_login_window_seconds;window=int(now//duration)
        buckets=[('global',self.config.local_login_global_limit),
                 ('peer:'+str(peer)[:256],self.config.local_login_peer_limit),
                 ('user:'+username,self.config.local_login_account_limit)]
        limited=False
        with self._db(write=True) as db:
            self._mode(db,required='local')
            db.execute('DELETE FROM identity_login_limits WHERE tenant_id=? AND expires_at<=?',(self.tenant,now))
            for name,limit in buckets:
                bucket=hashlib.sha256((str(window)+'\0'+name).encode()).hexdigest()
                row=db.execute('SELECT attempts FROM identity_login_limits WHERE tenant_id=? AND bucket=?',(self.tenant,bucket)).fetchone()
                attempts=(row[0] if row else 0)+1
                if attempts>limit:limited=True
                db.execute('INSERT INTO identity_login_limits VALUES(?,?,?,?) ON CONFLICT(tenant_id,bucket) '
                           'DO UPDATE SET attempts=excluded.attempts',(self.tenant,bucket,min(attempts,limit+1),(window+1)*duration))
                # Stop attacker-controlled bucket creation once the shared
                # tenant budget has been exhausted.
                if limited:break
        if limited:raise ProductError('login_rate_limited','Trop de tentatives ; réessayez plus tard.',429)

    def login(self, username, password, peer='unknown'):
        try:username,normalized=normalize_username(username)
        except ProductError:normalized=None
        self._rate_limit(normalized if normalized is not None else '\x00invalid',peer)
        if not isinstance(password,str) or len(password)>1024:raise _denied()
        with self._db() as db:
            self._mode(db,required='local')
            item=db.execute('SELECT user_id FROM local_credentials WHERE tenant_id=? AND normalized_username=?',(self.tenant,normalized)).fetchone()
            row=self._row(db,item[0]) if item else None
            encoded=row['password_hash'] if row else _DUMMY
        valid=_verify(encoded,password)
        if not valid or row is None:raise _denied()
        version=row['credential_version'];token=secrets.token_urlsafe(48);now=self.store.clock()
        with self._db(write=True) as db:
            self._mode(db,required='local');row=self._row(db,row['user_id'])
            if not self._active(db,row) or row['credential_version']!=version:raise _denied()
            db.execute('DELETE FROM local_auth_tokens WHERE tenant_id=? AND expires_at<=?',(self.tenant,now))
            # Bounded live sessions per identity, including repeated logins.
            tokens=db.execute('SELECT token_hash FROM local_auth_tokens WHERE tenant_id=? AND user_id=? ORDER BY issued_at DESC',
                              (self.tenant,row['user_id'])).fetchall()
            for old in tokens[19:]:db.execute('DELETE FROM local_auth_tokens WHERE token_hash=?',(old[0],))
            db.execute('INSERT INTO local_auth_tokens VALUES(?,?,?,?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),row['user_id'],
                       self.tenant,version,now,now+self.config.max_token_age_seconds))
            principal=self._local_principal(row,now,now+self.config.max_token_age_seconds)
            self._audit(db,row['user_id'],'local.login',row['user_id'],changes_identity=False)
        return token,principal

    def _local_principal(self,row,issued,expires):
        return Principal(row['user_id'],row['username'],'local:'+self.tenant,row['display_name'],(),int(issued),int(expires),
                         login_issued_at=issued,password_change_required=bool(row['force_change']),credential_version=row['credential_version'])

    def authenticate_local(self,token):
        if not isinstance(token,str) or not 32<=len(token)<=256:raise _denied()
        with self._db() as db:
            self._mode(db,required='local')
            session=db.execute('SELECT * FROM local_auth_tokens WHERE token_hash=? AND tenant_id=?',
                               (hashlib.sha256(token.encode()).hexdigest(),self.tenant)).fetchone()
            row=self._row(db,session['user_id']) if session else None
            if (session is None or not self._active(db,row) or session['expires_at']<=self.store.clock()
                    or session['credential_version']!=row['credential_version']):raise _denied()
            revoked=db.execute('SELECT before_time FROM revoked_users WHERE user_id=?',(row['user_id'],)).fetchone()
            if revoked and session['issued_at']<=revoked[0]:raise _denied()
            return self._local_principal(row,session['issued_at'],session['expires_at'])

    def revoke_token(self,token):
        if not isinstance(token,str):return
        with self._db(write=True) as db:
            db.execute('DELETE FROM local_auth_tokens WHERE tenant_id=? AND token_hash=?',(self.tenant,hashlib.sha256(token.encode()).hexdigest()))

    def authenticate_oidc(self,principal):
        # Normal SSO requests read existing authority without a tenant-wide
        # writer lock; only first admission creates the stable identity link.
        with self._db() as db:
            self._mode(db,required='oidc')
            link=db.execute('SELECT user_id FROM oidc_identity_links WHERE tenant_id=? AND issuer=? AND subject=?',
                            (self.tenant,principal.issuer,principal.subject)).fetchone()
            if link is not None:
                row=self._row(db,link[0])
                if not self._active(db,row):raise _denied()
                if row['display_name']==principal.display_name.strip():
                    return replace(principal,user_id=row['user_id'],display_name=row['display_name'])
        with self._db(write=True) as db:
            self._mode(db,required='oidc')
            link=db.execute('SELECT user_id FROM oidc_identity_links WHERE tenant_id=? AND issuer=? AND subject=?',
                            (self.tenant,principal.issuer,principal.subject)).fetchone()
            user_id=link[0] if link else user_identifier(principal.issuer,principal.subject)
            row=self._ensure_identity(db,user_id,principal.display_name)
            if not self._active(db,row):raise _denied()
            if link is None:self._link(db,user_id,principal.issuer,principal.subject)
            if row['display_name']!=principal.display_name.strip():
                db.execute('UPDATE product_identities SET display_name=?,revision=revision+1 WHERE user_id=?',
                           (principal.display_name.strip(),user_id))
                db.execute('UPDATE authz_users SET display_name=? WHERE id=?',(principal.display_name.strip(),user_id))
                self._audit(db,user_id,'identity.idp_display_name',user_id)
                row=self._row(db,user_id)
            return replace(principal,user_id=user_id,display_name=row['display_name'])

    def revalidate(self,principal):
        with self._db() as db:
            self._mode(db)
            row=self._row(db,principal.user_id)
            if not self._active(db,row):raise _denied()
            if self.config.authentication_mode=='local' and principal.credential_version!=row['credential_version']:raise _denied()
            return principal

    def resolve_oidc_user_id(self,issuer,subject,*,db=None):
        if db is not None:
            row=db.execute('SELECT user_id FROM oidc_identity_links WHERE tenant_id=? AND issuer=? AND subject=?',
                           (self.tenant,issuer,subject)).fetchone()
            return row[0] if row else user_identifier(issuer,subject)
        with self._db() as db:
            row=db.execute('SELECT user_id FROM oidc_identity_links WHERE tenant_id=? AND issuer=? AND subject=?',
                           (self.tenant,issuer,subject)).fetchone()
            return row[0] if row else user_identifier(issuer,subject)


class IdentityAuthenticator:
    def __init__(self,config,identity,oidc=None):
        self.config,self.identity=config,identity
        self.oidc=(oidc or OIDCAuthenticator(config)) if config.authentication_mode=='oidc' else None
        if self.oidc is not None:self.keys=self.oidc.keys

    def authenticate(self,token):
        return (self.identity.authenticate_local(token) if self.config.authentication_mode=='local'
                else self.identity.authenticate_oidc(self.oidc.authenticate(token)))

    def workspace_ids(self,principal):
        return [w.id for w in self.config.workspaces if self.can_access(principal,w)]

    @staticmethod
    def can_access(principal,workspace):
        # Local renaming must never transfer an ACL indexed by another login.
        return (principal.user_id in workspace.users or (not principal.issuer.startswith('local:') and
                (principal.subject in workspace.users or bool(set(principal.groups)&set(workspace.groups)))))

    def is_operator(self,principal):
        return self.oidc is not None and self.oidc.is_operator(principal)
