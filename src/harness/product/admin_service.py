"""Versioned workspace grants, independent of local or federated authentication.

Only trusted HTTP/operator composition supplies actor identities. Neither model
arguments nor a profile label constitute permission or a source grant.
"""
from __future__ import annotations

from dataclasses import replace
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tomllib
from uuid import uuid4

from harness.persistence.security import state_scope
from .industrial_permissions import PERMISSIONS,TEMPLATES,USER,VIEWER,validate_permissions
from .store import ProductError,encode,fingerprint

SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS authz_meta(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS authz_profiles(id TEXT PRIMARY KEY,label TEXT NOT NULL,permissions TEXT NOT NULL,
 system INTEGER NOT NULL,revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS authz_users(id TEXT PRIMARY KEY,display_name TEXT NOT NULL,status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS authz_assignments(workspace_id TEXT NOT NULL,user_id TEXT NOT NULL,
 profile_ids TEXT NOT NULL,sources TEXT NOT NULL,connections TEXT NOT NULL,revision INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'active',
 PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS authz_workspaces(id TEXT PRIMARY KEY,label TEXT NOT NULL,status TEXT NOT NULL,
 template_id TEXT NOT NULL,sources TEXT NOT NULL,connections TEXT NOT NULL,owner_id TEXT NOT NULL,revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS authz_verification_profiles(workspace_id TEXT PRIMARY KEY,content TEXT NOT NULL,revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS authz_operations(actor_id TEXT NOT NULL,key TEXT NOT NULL,input_hash TEXT NOT NULL,
 result TEXT NOT NULL,PRIMARY KEY(actor_id,key));
CREATE TABLE IF NOT EXISTS authz_audit_events(id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,action TEXT NOT NULL,
 object_id TEXT NOT NULL,revision INTEGER NOT NULL,created_at REAL NOT NULL);
'''
PRODUCT_TABLES = tuple(re.findall(r'CREATE TABLE IF NOT EXISTS (\w+)',SCHEMA_SQL))
_IDENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}\Z')
_COMMAND_FIELDS={
 'profile':{'label','permissions'},
 'user':{'subject','display_name','workspace_id','profile_ids','sources','connections','active'},
 'assignment':{'workspace_id','profile_ids','sources','connections','active'},
 'workspace':{'label','template_workspace_id','sources','connections','owner_user_id'},
 'knowledge-policy':{'consult','exploit','policy_expected_revision'},
 'verification-profile':{'provider','provider_instance_id','connection_id','account_id','model_id','model_options'},
}


def identifier(value):
    if not isinstance(value,str) or not _IDENT.fullmatch(value):
        raise ProductError('invalid_identifier','Identifiant invalide.',400)
    return value


def names(values):
    if (not isinstance(values,(list,tuple)) or len(values)>1000 or any(
            not isinstance(value,str) or not value or len(value)>512 or any(ord(c)<32 for c in value) for value in values)
            or len(set(values)) != len(values)):
        raise ProductError('invalid_scope','Périmètre invalide.',400)
    return tuple(sorted(set(values)))


def label(value,maximum=100):
    if not isinstance(value,str) or not 1<=len(value.strip())<=maximum or any(ord(c)<32 for c in value):
        raise ProductError('invalid_label','Libellé invalide.',400)
    return value.strip()


def effective_workspace_label(config,row):
    """Use the persisted name; only an untouched legacy default follows config."""
    if row['revision']==1 and row['label']==row['id']:
        template=next((workspace for workspace in config.workspaces if workspace.id==row['id']),None)
        if template is not None:return template.label or template.id
    return row['label']


def resolve_persisted_workspace(config,row,*,connector_registry=None):
    """Pure filesystem read of a persisted workspace for runtime and operations.

    This function never installs a schema, creates a directory, starts a runtime
    or repairs a missing volume. Missing materialization blocks backup/startup.
    The connector configuration is canonical; row.sources is a separate ACL.
    """
    if row['status']!='active':return None
    templates={workspace.id:workspace for workspace in config.workspaces}
    if row['id'] in templates:
        return replace(templates[row['id']],label=effective_workspace_label(config,row))
    template=templates.get(row['template_id'])
    if template is None:raise ProductError('workspace_template_unavailable','Modèle opérateur indisponible.',503)
    root=Path(config.state)/'managed-workspaces'
    private=root/hashlib.sha256(row['id'].encode()).hexdigest()
    for path in (root,private,*(private/name for name in ('public','state','conversations','documents','config'))):
        if path.is_symlink() or not path.is_dir():
            raise ProductError('workspace_materialization_missing','Le volume privé de cet espace est absent ou invalide.',503)
    def read(path,maximum):
        try:
            descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(descriptor,'rb') as stream:
                import stat
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):raise ValueError('regular file required')
                data=stream.read(maximum+1)
                if len(data)>maximum:raise ValueError('bounded configuration required')
                return data
        except (OSError,ValueError):
            raise ProductError('workspace_materialization_missing','La configuration persistée de cet espace est indisponible.',503) from None
    try:manifest=json.loads(read(private/'.workspace-manifest.json',16_384))
    except (ValueError,TypeError):raise ProductError('workspace_manifest_invalid','Manifeste d’espace invalide.',503) from None
    canonical=set(manifest.get('sources',[]))
    if (manifest.get('version')!=1 or manifest.get('workspace_id')!=row['id'] or manifest.get('template_id')!=row['template_id']
            or not canonical<=set(template.sources) or not set(json.loads(row['sources']))<=canonical):
        raise ProductError('workspace_manifest_invalid','Le manifeste ne correspond pas au périmètre enregistré.',503)
    path=private/'config'/'harness.toml'
    if hashlib.sha256(read(path,1_100_000)).hexdigest()!=manifest.get('config_sha256'):
        raise ProductError('workspace_configuration_conflict','La configuration matérialisée a changé.',409)
    from harness.config import Config
    loaded=Config.load(path,connector_registry=connector_registry)
    if set(loaded.sources)!=canonical or loaded.state!=(private/'state').resolve():
        raise ProductError('workspace_configuration_conflict','Les autorités de cet espace ne sont pas isolées.',409)
    return replace(template,id=row['id'],label=effective_workspace_label(config,row),config_path=path,exposed_root=private/'public',sources=tuple(sorted(canonical)),
        managed=True,owner_users=(row['owner_id'],),groups=(),users=(),documents_root=private/'documents',
        conversation_files_root=private/'conversations',source_namespaces={key:value for key,value in template.source_namespaces.items() if key in canonical})


class AdminService:
    def __init__(self,store,config,auth,providers=None,*,policy_reader=None,policy_writer=None,connector_registry=None):
        self.store,self.config,self.auth,self.providers=store,config,auth,providers
        if connector_registry is None:
            from harness.connectors import default_registry
            connector_registry=default_registry()
        self.connector_registry=connector_registry
        self._static_workspace=config.workspace
        self._templates={workspace.id:workspace for workspace in config.workspaces}
        self.policy_reader,self.policy_writer=policy_reader,policy_writer
        self._bootstrap()

    @contextmanager
    def _db(self,*,write=False):
        # IAM is a trusted service port. Its callers pass verified principals;
        # these privileges are never inherited by a model-facing SQL context.
        with state_scope(service=True):
            transaction=getattr(self.store,'db' if write else 'read_db')
            with transaction() as db:yield db

    @staticmethod
    def _permissions(db,profile_ids):
        result=set()
        for profile in profile_ids:
            row=db.execute('SELECT permissions FROM authz_profiles WHERE id=?',(profile,)).fetchone()
            if row is None:raise ProductError('unknown_profile','Profil inconnu.',400)
            try:result.update(validate_permissions(json.loads(row['permissions'])))
            except (ValueError,TypeError):raise ProductError('profile_contract_invalid','Profil incompatible.',503) from None
        return frozenset(result)

    def _admin_scopes(self,db,user):
        if self.auth.is_operator(user):
            return {row[0] for row in db.execute("SELECT id FROM authz_workspaces WHERE status='active'")}
        identity=db.execute('SELECT status FROM authz_users WHERE id=?',(user.user_id,)).fetchone()
        if identity is None or identity['status']!='active':return set()
        result=set()
        for assignment in db.execute("SELECT * FROM authz_assignments WHERE user_id=? AND status='active'",(user.user_id,)):
            workspace=db.execute("SELECT * FROM authz_workspaces WHERE id=?",(assignment['workspace_id'],)).fetchone()
            member=db.execute('SELECT status FROM collab_memberships WHERE workspace_id=? AND user_id=?',
                              (assignment['workspace_id'],user.user_id)).fetchone()
            managed=(self._templates[workspace['id']].managed if workspace and workspace['id'] in self._templates else True)
            if (workspace is not None and workspace['status']=='active' and (not managed or member is not None)
                    and (member is None or member['status']=='active')
                    and 'product.admin' in self._permissions(db,json.loads(assignment['profile_ids']))):
                result.add(assignment['workspace_id'])
        return result

    def _admit(self,db,user,workspace_id,permission):
        if workspace_id not in self._admin_scopes(db,user):
            raise ProductError('administration_scope_denied','Cet espace n’est pas administrable avec vos droits.',403)
        if not self.auth.is_operator(user):
            row=db.execute('SELECT profile_ids FROM authz_assignments WHERE workspace_id=? AND user_id=?',
                            (workspace_id,user.user_id)).fetchone()
            if row is None or permission not in self._permissions(db,json.loads(row[0])):
                raise ProductError('permission_denied','Permission administrative manquante.',403)

    def _administrators(self,db):
        result={}
        for row in db.execute("SELECT a.* FROM authz_assignments a JOIN authz_users u ON u.id=a.user_id "
                              "JOIN authz_workspaces w ON w.id=a.workspace_id WHERE a.status='active' AND u.status='active' AND w.status='active'"):
            member=db.execute('SELECT status FROM collab_memberships WHERE workspace_id=? AND user_id=?',
                              (row['workspace_id'],row['user_id'])).fetchone()
            managed=self._templates[row['workspace_id']].managed if row['workspace_id'] in self._templates else True
            if (not managed or member is not None) and (member is None or member['status']=='active') and {'product.admin','identity.manage'}<=self._permissions(db,json.loads(row['profile_ids'])):
                result.setdefault(row['workspace_id'],set()).add(row['user_id'])
        return result

    def _bootstrap(self):
        from .auth import user_identifier
        with self._db(write=True) as db:
            db.execute('INSERT OR IGNORE INTO authz_meta VALUES(1,1)')
            for key,(label,permissions) in TEMPLATES.items():
                db.execute('INSERT OR IGNORE INTO authz_profiles VALUES(?,?,?,?,1)',
                           (key,label,encode(sorted(permissions)),1))
            for workspace in self.config.workspaces:
                connections=self._configured_connections(workspace.id)
                if not workspace.managed:
                    db.execute('''INSERT INTO collab_session_scopes(session_id,workspace_id,sources_json,revision,created_at)
                        SELECT s.id,s.workspace_id,?,1,s.created_at FROM sessions s
                        WHERE s.workspace_id=? AND NOT EXISTS(SELECT 1 FROM collab_session_scopes frozen WHERE frozen.session_id=s.id)''',
                        (encode(workspace.sources),workspace.id))
                identity=getattr(self.auth,'identity',None)
                owners=[v if self.config.authentication_mode=='local' or len(v)==64 and all(c in '0123456789abcdef' for c in v)
                        else identity.resolve_oidc_user_id(self.config.issuer,v,db=db) if identity
                        else user_identifier(self.config.issuer,v) for v in workspace.owner_users]
                owner=owners[0] if owners else ''
                db.execute('INSERT OR IGNORE INTO authz_workspaces VALUES(?,?,?,?,?,?,?,1)',
                           (workspace.id,workspace.label or workspace.id,'active',workspace.id,encode(workspace.sources),encode(connections),owner))
                if workspace.managed:
                    rows=db.execute('SELECT * FROM collab_memberships WHERE workspace_id=?',(workspace.id,)).fetchall()
                    for row in rows:
                        profiles={'owner':['admin'],'curator':['user','steward'],'analyst':['user'],'viewer':['viewer']}[row['role']]
                        db.execute('INSERT OR IGNORE INTO authz_users VALUES(?,?,?)',
                                   (row['user_id'],row['user_id'][:12],'active'))
                        db.execute('INSERT OR IGNORE INTO authz_assignments VALUES(?,?,?,?,?,1,?)',
                                   (workspace.id,row['user_id'],encode(profiles),row['sources_json'],row['connections_json'],row['status']))
                for owner in owners:
                    db.execute('INSERT OR IGNORE INTO authz_users VALUES(?,?,?)',(owner,owner[:12],'active'))
                    db.execute("INSERT OR IGNORE INTO authz_assignments VALUES(?,?,?,?,?,1,'active')",
                               (workspace.id,owner,encode(['admin']),encode(workspace.sources),encode(connections)))

    def _configured_connections(self,workspace_id,*,db=None):
        if workspace_id in self._templates:
            ceiling=None;configured_id=workspace_id
        else:
            if db is None:
                with self._db() as connection:
                    return self._configured_connections(workspace_id,db=connection)
            row=db.execute('SELECT template_id,status FROM authz_workspaces WHERE id=?',(workspace_id,)).fetchone()
            if row is None or row['status']!='active' or row['template_id'] not in self._templates:return ()
            configured_id=row['template_id']
            parent=db.execute('SELECT connections,status FROM authz_workspaces WHERE id=?',(configured_id,)).fetchone()
            if parent is None or parent['status']!='active':return ()
            ceiling=set(json.loads(parent['connections']))
        return tuple(sorted(c.id for c in getattr(self.providers,'api_connections',{}).values()
                            if configured_id in c.workspace_ids and (ceiling is None or c.id in ceiling)
                            and (not getattr(c,'tenant_id','') or c.tenant_id==self.config.tenant_id)))

    def connection_in_scope(self,binding,connection):
        """Resolve delegation only from current persisted IAM and static ceilings."""
        if binding.get('tenant_id')!=self.config.tenant_id:return False
        actor_id,workspace_id=binding.get('user_id'),binding.get('workspace_id')
        if not connection.in_identity_scope(actor_id,self.config.tenant_id):return False
        registered=getattr(self.providers,'api_connections',{}).get(connection.id)
        if registered!=connection:return False
        effective=self.require(actor_id,workspace_id,'connection.use')
        return connection.id in effective['connections']

    def observe(self,user):
        display_name=label(user.display_name,200)
        provision=[workspace for workspace in self._templates.values() if not workspace.managed and self.auth.can_access(user,workspace)]
        with self._db() as db:
            existing=db.execute('SELECT display_name FROM authz_users WHERE id=?',(user.user_id,)).fetchone()
            if existing and existing['display_name']==display_name and all(db.execute(
                    'SELECT 1 FROM authz_assignments WHERE workspace_id=? AND user_id=?',(workspace.id,user.user_id)).fetchone()
                    for workspace in provision):return
        with self._db(write=True) as db:
            db.execute('INSERT OR IGNORE INTO authz_users VALUES(?,?,?)',(user.user_id,display_name,'active'))
            db.execute('UPDATE authz_users SET display_name=? WHERE id=? AND display_name<>?',(display_name,user.user_id,display_name))
            for workspace in provision:
                db.execute("INSERT OR IGNORE INTO authz_assignments VALUES(?,?,?,?,?,1,'active')",
                    (workspace.id,user.user_id,encode(['user']),encode(workspace.sources),
                     encode(self._configured_connections(workspace.id))))

    def effective(self,actor_id,workspace_id):
        from .access_evaluation import current,signature
        frame=current(self)
        key=(actor_id,workspace_id)
        if frame is not None and key in frame.facts:
            return dict(frame.facts[key][0])
        result=self._effective(actor_id,workspace_id)
        if frame is not None:frame.facts[key]=(dict(result),signature(result))
        return result

    def evaluation(self):
        from .access_evaluation import evaluate
        return evaluate(self)

    def _effective(self,actor_id,workspace_id):
        with self._db() as db:
            return self._effective_in_db(db,actor_id,workspace_id)

    def _effective_in_db(self,db,actor_id,workspace_id):
        configured=db.execute('SELECT * FROM authz_workspaces WHERE id=?',(workspace_id,)).fetchone()
        workspace=self._workspace_row(configured) if configured else self._templates.get(workspace_id)
        if workspace is None:raise ProductError('workspace_denied','Cet espace est indisponible.',403)
        user=db.execute('SELECT status FROM authz_users WHERE id=?',(actor_id,)).fetchone()
        if user is None or user['status']!='active':raise ProductError('identity_revoked','Ce compte est indisponible.',403)
        assignment=db.execute('SELECT * FROM authz_assignments WHERE workspace_id=? AND user_id=?',
                              (workspace_id,actor_id)).fetchone()
        revision=db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]
        if assignment and assignment['status']=='active':
            profile_ids=json.loads(assignment['profile_ids']);permissions=self._permissions(db,profile_ids)
            sources=set(json.loads(assignment['sources'])) & set(workspace.sources)
            sources &= set(json.loads(configured['sources'])) if configured else set()
            connections=set(json.loads(assignment['connections'])) & set(self._configured_connections(workspace_id,db=db))
            connections &= set(json.loads(configured['connections'])) if configured else set()
        else:
            raise ProductError('workspace_denied','Vous ne disposez pas de cet espace.',403)
        member=db.execute('SELECT revision,status,sources_json,connections_json FROM collab_memberships '
                          'WHERE workspace_id=? AND user_id=?',(workspace_id,actor_id)).fetchone()
        if workspace.managed:
            if not member or member['status']!='active':raise ProductError('workspace_denied','Accès retiré.',403)
            sources &= set(json.loads(member['sources_json']));connections &= set(json.loads(member['connections_json']))
        stamp=fingerprint({'revision':revision,'membership':dict(member) if member else None,
                           'actor':actor_id,'workspace':workspace_id,'sources':sorted(sources),'permissions':sorted(permissions)})
        return {'permissions':frozenset(permissions),'sources':tuple(sorted(sources)),
                'connections':tuple(sorted(connections)),'revision':int(stamp[:15],16),'workspace':workspace}

    def require_in_transaction(self,db,actor_id,workspace_id,permission):
        """Use an already locked trusted writer; never borrow another connection."""
        if permission not in PERMISSIONS:raise ProductError('unknown_permission','Permission inconnue.',400)
        effective=self._effective_in_db(db,actor_id,workspace_id)
        if permission not in effective['permissions']:
            raise ProductError('permission_denied','Vous n’avez pas les droits nécessaires.',403)
        return effective

    def require(self,actor_id,workspace_id,permission):
        if permission not in PERMISSIONS:raise ProductError('unknown_permission','Permission inconnue.',400)
        effective=self.effective(actor_id,workspace_id)
        if permission not in effective['permissions']:
            raise ProductError('permission_denied','Vous n’avez pas les droits nécessaires.',403)
        return effective

    def directory(self,actor,workspace_id):
        actor_id=actor.user_id if hasattr(actor,'user_id') else actor
        effective=self.effective(actor_id,workspace_id)
        if not {'knowledge.policy.manage','identity.manage'}&set(effective['permissions']):
            raise ProductError('directory_denied','Le répertoire de cet espace n’est pas accessible.',403)
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT u.id AS user_id,u.display_name,u.status FROM authz_users u "
                "JOIN authz_assignments a ON a.user_id=u.id WHERE a.workspace_id=? AND a.status='active' "
                "AND u.status='active' ORDER BY u.display_name,u.id",(workspace_id,))]

    def can_admin(self,user):
        with self._db() as db:
            scoped = bool(self._admin_scopes(db,user)) or self.auth.is_operator(user)
        identity = getattr(self.auth, 'identity', None)
        return scoped or bool(identity and identity.is_credential_admin(user))

    def lookup_account(self,user,workspace_id,query):
        """Exact public identity lookup for an admitted workspace administrator.

        This exposes no credentials or other-space memberships and grants no
        access; the assignment command performs its normal transactional checks.
        """
        self.require_admin(user)
        self.require(user.user_id,workspace_id,'identity.manage')
        if self.config.authentication_mode=='local':
            from .identity import normalize_username
            _,query=normalize_username(query)
            statement=('SELECT u.id,u.display_name,u.status FROM authz_users u JOIN local_credentials c '
                       'ON c.user_id=u.id WHERE c.tenant_id=? AND c.normalized_username=?')
            arguments=(self.config.tenant_id,query)
        else:
            identifier(query)
            statement='SELECT id,display_name,status FROM authz_users WHERE id=?'
            arguments=(query,)
        with self._db() as db:
            self._admit(db,user,workspace_id,'identity.manage')
            row=db.execute(statement,arguments).fetchone()
            if row is None:raise ProductError('identity_not_found','Compte introuvable.',404)
            assignments=[]
            assignment=db.execute('SELECT * FROM authz_assignments WHERE workspace_id=? AND user_id=?',
                                  (workspace_id,row['id'])).fetchone()
            if assignment:
                assignments=[{'workspace_id':workspace_id,'profile_ids':json.loads(assignment['profile_ids']),
                              'sources':json.loads(assignment['sources']),'connections':json.loads(assignment['connections']),
                              'active':assignment['status']=='active','status':assignment['status']}]
            return {**dict(row),'assignments':assignments}

    def require_admin(self,user):
        if not self.can_admin(user):raise ProductError('administration_denied','Administration non autorisée.',403)

    def workspace(self,workspace_id):
        from .access_evaluation import current
        frame=current(self)
        if frame is not None and workspace_id in frame.workspaces:return frame.workspaces[workspace_id]
        with self._db() as db:
            row=db.execute('SELECT * FROM authz_workspaces WHERE id=?',(workspace_id,)).fetchone()
        result=self._workspace_row(row) if row else self._templates.get(workspace_id)
        if frame is not None:frame.workspaces[workspace_id]=result
        return result

    def admission_label(self,workspace_id):
        """Retain the historical operator label in persisted admission hashes.

        Before editable names were resolved, static and materialized workspaces
        both inherited this template label, including None. Display-only renames
        must not require a new conversation binding or native account scope.
        """
        template=self._templates.get(workspace_id)
        if template is None:
            with self._db() as db:
                row=db.execute('SELECT template_id FROM authz_workspaces WHERE id=?',(workspace_id,)).fetchone()
            template=self._templates.get(row['template_id']) if row else None
        if template is None:
            raise ProductError('workspace_template_unavailable','Modèle opérateur indisponible.',503)
        return template.label

    def workspaces_for(self,user):
        with self._db() as db:
            ids=[row[0] for row in db.execute("SELECT workspace_id FROM authz_assignments WHERE user_id=? AND status='active' ORDER BY workspace_id",(user.user_id,))]
        result=[]
        for workspace_id in ids:
            try:
                effective=self.require(user.user_id,workspace_id,'conversation.read')
                result.append(effective['workspace'])
            except ProductError:continue
        return result

    def _workspace_row(self,row):
        return resolve_persisted_workspace(self.config,row,connector_registry=self.connector_registry)

    @staticmethod
    def _toml_value(value):
        if isinstance(value,str):return json.dumps(value,ensure_ascii=False)
        if type(value) is bool:return 'true' if value else 'false'
        if type(value) in (int,float) and math.isfinite(value):return str(value)
        if isinstance(value,list):return '['+', '.join(AdminService._toml_value(v) for v in value)+']'
        if isinstance(value,dict):return '{'+', '.join(AdminService._toml_value(k)+' = '+AdminService._toml_value(v) for k,v in value.items())+'}'
        raise ProductError('workspace_template_invalid','Valeur de configuration incompatible.',400)

    @staticmethod
    def _no_secrets(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key.lower().replace('_','').replace('-','') in {'password','passwd','token','apikey','secret','clientsecret','credentials'} and item:
                    raise ProductError('workspace_template_secret','Utilisez des références de secrets dans le modèle.',400)
                AdminService._no_secrets(item)
        elif isinstance(value,list):
            for item in value:AdminService._no_secrets(item)
        elif isinstance(value,str) and re.search(r'[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@',value):
            raise ProductError('workspace_template_secret','Utilisez des références de secrets dans le modèle.',400)

    def _materialize_workspace(self,row,template):
        from harness.config import Config
        from harness.compat.file_actions import _destination_directory
        if template.config_path is None:raise ProductError('workspace_template_required','Le modèle doit fournir une configuration opérateur.',400)
        base=Config.load(template.config_path,connector_registry=self.connector_registry)
        raw=tomllib.loads(Path(template.config_path).read_text())
        self._no_secrets(raw)
        sources=set(json.loads(row['sources']))
        if not sources<=set(template.sources) or not sources<=set(base.sources):
            raise ProductError('workspace_scope_denied','Le modèle ne couvre plus ces sources.',403)
        protected=raw.get('harness',{}).get('protected_sources',{})
        if any(key in sources and value not in sources for key,value in protected.items()):
            raise ProductError('workspace_protected_source_incomplete','Une source protégée conserve sa politique complète.',400)
        monitoring={target:settings for target,settings in raw.get('harness',{}).get('quality_monitoring',{}).items()
                    if target in sources}
        if any(settings['source'] not in sources for settings in monitoring.values()):
            raise ProductError('workspace_monitoring_source_incomplete',
                'Une source suivie conserve sa source de suivi qualité autorisée.',400)
        selected={}
        for name in sorted(sources):
            selected[name]=self.connector_registry.resolve_settings(name,raw['sources'][name],base.workspace)
        root=self.config.state/'managed-workspaces'
        if root.is_symlink():raise ProductError('workspace_storage_invalid','Stockage des espaces invalide.',503)
        root.mkdir(parents=True,exist_ok=True,mode=0o700)
        identity=hashlib.sha256(row['id'].encode()).hexdigest()
        with _destination_directory(root,(identity,)):pass
        private=root/identity
        for directory in ('public','state','conversations','documents','config'):
            with _destination_directory(private,(directory,)):pass
        harness=dict(raw.get('harness',{}),state=str(private/'state'),bootstrap_catalog=False)
        harness['protected_sources']={key:value for key,value in protected.items() if key in sources}
        if 'quality_monitoring' in harness:
            harness['quality_monitoring']=monitoring
        text='[harness]\n'+'\n'.join(self._toml_value(k)+' = '+self._toml_value(v) for k,v in harness.items())+'\n'
        for name,settings in selected.items():
            text+='\n[sources.'+self._toml_value(name)+']\n'+'\n'.join(self._toml_value(k)+' = '+self._toml_value(v) for k,v in settings.items())+'\n'
        data=text.encode('utf-8');created=False
        with _destination_directory(private,('config',)) as directory:
            try:descriptor=os.open('harness.toml',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=directory)
            except FileExistsError:
                descriptor=os.open('harness.toml',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=directory)
                with os.fdopen(descriptor,'rb') as stream:
                    if stream.read(len(data)+1)!=data:raise ProductError('workspace_configuration_conflict','Le modèle diffère de la configuration matérialisée ; réadmission opérateur requise.',409)
            else:
                created=True
                with os.fdopen(descriptor,'wb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
                os.fsync(directory)
        path=private/'config'/'harness.toml'
        try:Config.load(path,connector_registry=self.connector_registry)
        except (ValueError,OSError):
            if created:path.unlink(missing_ok=True)
            raise ProductError('workspace_template_invalid','Le modèle ne permet pas cette configuration isolée.',400) from None
        manifest=encode({'version':1,'workspace_id':row['id'],'template_id':template.id,'sources':sorted(sources),
                         'config_sha256':hashlib.sha256(data).hexdigest()}).encode('utf-8')
        with _destination_directory(private,()) as directory:
            try:descriptor=os.open('.workspace-manifest.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=directory)
            except FileExistsError:
                descriptor=os.open('.workspace-manifest.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=directory)
                with os.fdopen(descriptor,'rb') as stream:
                    if stream.read(len(manifest)+1)!=manifest:raise ProductError('workspace_manifest_conflict','Manifeste d’espace différent.',409)
            else:
                with os.fdopen(descriptor,'wb') as stream:stream.write(manifest);stream.flush();os.fsync(stream.fileno())
                os.fsync(directory)
        return resolve_persisted_workspace(self.config,row,connector_registry=self.connector_registry)

    def knowledge_policy(self,workspace_id,user=None):
        return (self.policy_reader(user,workspace_id) if self.policy_reader is not None else
                {'consult':[],'exploit':[],'revision':0,'configured':False})

    def verification_profile(self,workspace_id):
        with self._db() as db:
            row=db.execute('SELECT content FROM authz_verification_profiles WHERE workspace_id=?',(workspace_id,)).fetchone()
        return json.loads(row[0]) if row else {}

    def state(self,user):
        self.require_admin(user)
        identity = getattr(self.auth, 'identity', None)
        credential_admin = bool(identity and identity.is_credential_admin(user))
        with self._db() as db:
            scope=self._admin_scopes(db,user)
            result={'revision':db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0],
                    'permissions':[{'id':key,'label':label} for key,label in PERMISSIONS.items()],
                    'profiles':[],'users':[],'workspaces':[],'policies':[],'verification_profiles':[]}
            operator = self.auth.is_operator(user)
            for row in db.execute('SELECT * FROM authz_profiles ORDER BY id'):
                dependencies={assignment['workspace_id'] for assignment in db.execute('SELECT workspace_id,profile_ids FROM authz_assignments')
                              if row['id'] in json.loads(assignment['profile_ids'])}
                if not row['system'] and dependencies and not dependencies&scope:continue
                targets = dependencies or scope
                editable = not row['system'] and bool(targets) and targets <= scope
                if editable and not operator:
                    for target in targets:
                        assignment = db.execute('SELECT profile_ids FROM authz_assignments WHERE workspace_id=? AND user_id=?',
                                                (target, user.user_id)).fetchone()
                        if assignment is None or 'profile.manage' not in self._permissions(db, json.loads(assignment[0])):
                            editable = False
                            break
                result['profiles'].append({'id':row['id'],'label':row['label'],'permissions':json.loads(row['permissions']),
                                           'system':bool(row['system']),'revision':row['revision'], 'can_manage':editable})
            for row in db.execute('SELECT * FROM authz_users ORDER BY display_name,id'):
                item=dict(row);item['assignments']=[]
                for assignment in db.execute('SELECT * FROM authz_assignments WHERE user_id=? ORDER BY workspace_id',(row['id'],)):
                    if assignment['workspace_id'] not in scope:continue
                    item['assignments'].append({'workspace_id':assignment['workspace_id'],
                        'profile_ids':json.loads(assignment['profile_ids']),'sources':json.loads(assignment['sources']),
                        'connections':json.loads(assignment['connections']),'revision':assignment['revision'],
                        'status':assignment['status'],'active':assignment['status']=='active'})
                if item['assignments'] or credential_admin:result['users'].append(item)
            for row in db.execute('SELECT * FROM authz_workspaces ORDER BY id'):
                if row['id'] not in scope:continue
                workspace=self._workspace_row(row)
                assignment=db.execute('SELECT profile_ids FROM authz_assignments WHERE workspace_id=? AND user_id=?',
                    (row['id'],user.user_id)).fetchone()
                permissions = self._permissions(db,json.loads(assignment[0])) if assignment else frozenset()
                can_policy = 'knowledge.policy.manage' in permissions
                result['workspaces'].append({'id':row['id'],'label':workspace.label or workspace.id,'status':row['status'],
                    'managed':workspace.managed,'sources':sorted(set(workspace.sources)&set(json.loads(row['sources']))),'connections':json.loads(row['connections']),
                    'revision':row['revision'],'can_manage_policy':can_policy,
                    'permissions':sorted(permissions),
                    'actions':{'manage_members':operator or 'identity.manage' in permissions,
                               'manage_workspace':operator or 'workspace.manage' in permissions,
                               'manage_policy':can_policy,
                               'manage_verification':operator or 'verification.profile.manage' in permissions}})
            for row in db.execute('SELECT * FROM authz_verification_profiles ORDER BY workspace_id'):
                if row['workspace_id'] not in scope:continue
                result['verification_profiles'].append({'workspace_id':row['workspace_id'],**json.loads(row['content']),'revision':row['revision']})
            result['actions'] = {
                'manage_profiles':bool(scope) and (operator or all('profile.manage' in w['permissions'] for w in result['workspaces'])),
                'create_workspace':any(w['actions']['manage_workspace'] for w in result['workspaces']),
            }
        for workspace in result['workspaces']:
            policy=(self.knowledge_policy(workspace['id'],user) if workspace['can_manage_policy'] else
                    {'consult':[],'exploit':[],'revision':0,'accessible':False})
            result['policies'].append({'workspace_id':workspace['id'],**policy,
                                      'can_manage_policy':workspace['can_manage_policy']})
        result['source_catalog']=[{'id':key,'label':key} for key in sorted({s for w in result['workspaces'] for s in self.workspace(w['id']).sources})]
        configured_connections={connection_id for workspace_id in scope
            for connection_id in self._configured_connections(workspace_id)}
        result['connection_catalog']=[{'id':c.id,'label':c.label or c.id,'provider':c.driver,'mode':'enterprise_api'}
                                      for c in getattr(self.providers,'api_connections',{}).values()
                                      if c.id in configured_connections]
        return result

    def mutate(self,user,action,object_id,body):
        if (not isinstance(body,dict) or action not in _COMMAND_FIELDS
                or set(body)-(_COMMAND_FIELDS[action]|{'expected_revision','idempotency_key'})):
            raise ProductError('invalid_command','Paramètre administratif inconnu.',400)
        identifier(object_id)
        if action=='knowledge-policy':return self._mutate_policy(user,object_id,body)
        self.require_admin(user)
        key=body.get('idempotency_key');expected=body.get('expected_revision')
        if (not isinstance(key,str) or not 1<=len(key)<=256 or any(ord(c)<32 for c in key)
                or type(expected) is not int or expected<1):
            raise ProductError('invalid_command','Révision et clé de rejeu requises.',400)
        digest=fingerprint({'action':action,'object':object_id,'body':body})
        with self._db(write=True) as db:
            if self.store.is_postgres:db.lock_resources([('registry','product-administration')])
            self._admit_action(db,user,action,object_id,body)
            old=db.execute('SELECT input_hash,result FROM authz_operations WHERE actor_id=? AND key=?',(user.user_id,key)).fetchone()
            if old:
                if old['input_hash']!=digest:raise ProductError('idempotency_conflict','Cette action porte un autre contenu.',409)
                return json.loads(old['result'])
            revision=db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]
            if expected!=revision:raise ProductError('administration_conflict','La configuration a changé. Rechargez-la.',409)
            before=self._administrators(db)
            self._apply(db,user,action,object_id,body,revision+1)
            after=self._administrators(db)
            if any(members and not after.get(workspace) for workspace,members in before.items()):
                raise ProductError('last_administrator','Chaque espace conserve un administrateur actif.',409)
            db.execute('UPDATE authz_meta SET revision=? WHERE id=1',(revision+1,))
            db.execute('INSERT INTO authz_audit_events VALUES(?,?,?,?,?,?)',
                       (uuid4().hex,user.user_id,action,object_id,revision+1,self.store.clock()))
            result={'revision':revision+1,'status':'applied'}
            db.execute('INSERT INTO authz_operations VALUES(?,?,?,?)',(user.user_id,key,digest,encode(result)))
        return result

    def _admit_action(self,db,user,action,object_id,body):
        if action=='profile':
            targets={row['workspace_id'] for row in db.execute('SELECT * FROM authz_assignments')
                     if object_id in json.loads(row['profile_ids'])}
            scope = targets or self._admin_scopes(db,user)
            if not scope and not self.auth.is_operator(user):
                raise ProductError('administration_scope_denied','Aucun espace ne vous autorise à gérer ces profils.',403)
            for workspace in scope:self._admit(db,user,workspace,'profile.manage')
        elif action in ('user','assignment'):self._admit(db,user,body.get('workspace_id'),'identity.manage')
        elif action=='workspace':
            row=db.execute('SELECT template_id FROM authz_workspaces WHERE id=?',(object_id,)).fetchone()
            self._admit(db,user,object_id if row else body.get('template_workspace_id'),'workspace.manage')
        elif action=='verification-profile':self._admit(db,user,object_id,'verification.profile.manage')

    def _mutate_policy(self,user,workspace_id,body):
        self.require(user.user_id,workspace_id,'knowledge.policy.manage')
        key=body.get('idempotency_key');expected=body.get('expected_revision');policy_revision=body.get('policy_expected_revision')
        if (not isinstance(key,str) or not 1<=len(key)<=256 or any(ord(c)<32 for c in key)
                or type(expected) is not int or type(policy_revision) is not int or policy_revision<0):
            raise ProductError('invalid_command','Révisions et clé de politique requises.',400)
        consult=names(body.get('consult',[]));exploit=names(body.get('exploit',[]))
        if ('*' not in consult and ('*' in exploit or not set(exploit)<=set(consult))
                or '*' in consult and len(consult)>1 or '*' in exploit and len(exploit)>1):
            raise ProductError('invalid_policy','L’exploitation exige une audience de consultation cohérente.',400)
        with self._db() as db:
            if db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]!=expected:
                raise ProductError('administration_conflict','Les habilitations ont changé ; actualisez-les.',409)
        if self.policy_writer is None:raise ProductError('knowledge_policy_unavailable','L’autorité KM est indisponible.',503)
        return self.policy_writer(user,workspace_id,{'consult':list(consult),'exploit':list(exploit),
            'expected_revision':policy_revision,'idempotency_key':'admin-policy:'+user.user_id+':'+key})

    def _apply(self,db,user,action,object_id,body,revision):
        from .auth import user_identifier
        if action=='profile':
            identifier(object_id);profile_label=label(body.get('label'))
            try:permissions=validate_permissions(body.get('permissions'))
            except ValueError:raise ProductError('invalid_profile','Permission inconnue.',400) from None
            old=db.execute('SELECT system FROM authz_profiles WHERE id=?',(object_id,)).fetchone()
            if old and old['system']:raise ProductError('system_profile_immutable','Dupliquez ce template pour le personnaliser.',409)
            if not self.auth.is_operator(user):
                for assignment in db.execute("SELECT * FROM authz_assignments WHERE user_id=? AND status='active'",(user.user_id,)):
                    assigned=json.loads(assignment['profile_ids'])
                    if object_id in assigned:
                        previous=self._permissions(db,assigned)
                        replacement=set(permissions)|set(self._permissions(db,[key for key in assigned if key!=object_id]))
                        if not replacement<=previous:raise ProductError('self_escalation_denied','Vous ne pouvez pas augmenter vos propres privilèges.',403)
            db.execute('INSERT INTO authz_profiles VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
                       'label=excluded.label,permissions=excluded.permissions,revision=excluded.revision',
                       (object_id,profile_label,encode(permissions),0,revision))
            for assignment in db.execute('SELECT * FROM authz_assignments').fetchall():
                if object_id in json.loads(assignment['profile_ids']):self._project_assignment(db,user,assignment)
        elif action in ('user','assignment'):
            actor=object_id
            if action=='user':
                if self.config.authentication_mode=='local':
                    raise ProductError('local_identity_required','Créez le compte personnel avant son affectation.',409)
                subject=body.get('subject','')
                if not isinstance(subject,str) or not subject.strip() or len(subject)>512:
                    raise ProductError('invalid_identity','Identifiant IdP requis.',400)
                identity=getattr(self.auth,'identity',None)
                actor=(identity.resolve_oidc_user_id(self.config.issuer,subject,db=db) if identity
                       else user_identifier(self.config.issuer,subject))
                display_name=label(body.get('display_name'),200)
                db.execute('INSERT INTO authz_users VALUES(?,?,?) ON CONFLICT(id) DO NOTHING',
                           (actor,display_name,'active'))
            self._assign(db,user,actor,body,revision)
        elif action=='workspace':
            identifier(object_id)
            current=db.execute('SELECT * FROM authz_workspaces WHERE id=?',(object_id,)).fetchone()
            template=self._templates.get(body.get('template_workspace_id') or (current['template_id'] if current else ''))
            if template is None:raise ProductError('workspace_template_required','Choisissez un espace source approuvé.',400)
            if current and current['template_id']!=template.id:
                raise ProductError('workspace_template_immutable','Le modèle d’un espace existant ne peut pas être remplacé.',409)
            sources=names(body.get('sources',[]));connections=names(body.get('connections',[]))
            connection_boundary=set(self._configured_connections(object_id if current else template.id,db=db))
            if current is None:
                parent=db.execute('SELECT connections,status FROM authz_workspaces WHERE id=?',(template.id,)).fetchone()
                connection_boundary&=set(json.loads(parent['connections'])) if parent and parent['status']=='active' else set()
            if not set(sources)<=set(template.sources) or not set(connections)<=connection_boundary:
                raise ProductError('workspace_scope_denied','Le périmètre dépasse le modèle approuvé.',403)
            workspace_label=label(body.get('label',object_id),256);owner=body.get('owner_user_id') or (current['owner_id'] if current else user.user_id)
            identifier(owner)
            if db.execute("SELECT id FROM authz_users WHERE id=? AND status='active'",(owner,)).fetchone() is None:
                raise ProductError('workspace_owner_unknown','Le propriétaire doit être une identité préparée active.',400)
            if current and not set(sources)<=set(self._workspace_row(current).sources):
                raise ProductError('workspace_scope_denied','Un nouveau connecteur exige une configuration opérateur.',403)
            if current and not self.auth.is_operator(user):
                assignment=db.execute('SELECT * FROM authz_assignments WHERE workspace_id=? AND user_id=?',(object_id,user.user_id)).fetchone()
                if assignment:
                    own_sources=set(json.loads(assignment['sources']));own_connections=set(json.loads(assignment['connections']))
                    if (own_sources&set(sources)-set(json.loads(current['sources']))
                            or own_connections&set(connections)-set(json.loads(current['connections']))):
                        raise ProductError('self_escalation_denied','Le périmètre d’espace ne peut pas augmenter vos propres droits.',403)
            if current and owner!=current['owner_id']:
                raise ProductError('workspace_owner_immutable','Modifiez les affectations administrateur explicitement.',409)
            if not current and owner==user.user_id and not self.auth.is_operator(user):
                creator=db.execute('SELECT * FROM authz_assignments WHERE workspace_id=? AND user_id=?',(template.id,user.user_id)).fetchone()
                if (creator is None or not set(TEMPLATES['admin'][1])<=self._permissions(db,json.loads(creator['profile_ids']))
                        or not set(sources)<=set(json.loads(creator['sources'])) or not set(connections)<=set(json.loads(creator['connections']))):
                    raise ProductError('self_escalation_denied','Le nouvel espace ne peut pas augmenter vos privilèges.',403)
            db.execute('INSERT INTO authz_workspaces VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
                       'label=excluded.label,sources=excluded.sources,connections=excluded.connections,revision=excluded.revision',
                       (object_id,workspace_label,'active',template.id,encode(sources),encode(connections),owner,revision))
            updated=db.execute('SELECT * FROM authz_workspaces WHERE id=?',(object_id,)).fetchone()
            materialized=self._materialize_workspace(updated,template) if current is None else self._workspace_row(updated)
            if current is None:
                from .artifacts import filesystem_identity
                storage_key='conversation-files:'+object_id
                storage_identity=filesystem_identity(materialized.conversation_files_root)
                db.execute('INSERT INTO product_storage_locations VALUES(?,?,?) ON CONFLICT(location_key) DO NOTHING',
                           (storage_key,storage_identity,self.store.clock()))
                admitted=db.execute('SELECT storage_id FROM product_storage_locations WHERE location_key=?',(storage_key,)).fetchone()
                if admitted['storage_id']!=storage_identity:raise ProductError('shared_storage_required','Ce volume privé ne correspond pas à cet espace.',503)
                db.execute('INSERT INTO collab_workspaces VALUES(?,?,?,?,?,?,?)',
                    (object_id,self.config.tenant_id,1,encode(sources),encode(connections),self.store.clock(),materialized.policy_version))
                db.execute('INSERT INTO collab_workspace_policies VALUES(?,?,?,?,?)',
                    (object_id,materialized.policy_version,encode(sources),encode(connections),self.store.clock()))
                db.execute("INSERT INTO authz_assignments VALUES(?,?,?,?,?,?,'active')",
                    (object_id,owner,encode(['admin']),encode(sources),encode(connections),revision))
                self._project_assignment(db,user,db.execute('SELECT * FROM authz_assignments WHERE workspace_id=? AND user_id=?',(object_id,owner)).fetchone())
        elif action=='verification-profile':
            row=db.execute('SELECT * FROM authz_workspaces WHERE id=?',(object_id,)).fetchone()
            if row is None:raise ProductError('workspace_denied','Espace inconnu.',404)
            profile=self._validate_verification(user,self._workspace_row(row),body)
            db.execute('INSERT INTO authz_verification_profiles VALUES(?,?,?) ON CONFLICT(workspace_id) DO UPDATE SET '
                       'content=excluded.content,revision=excluded.revision',(object_id,encode(profile),revision))
        else:raise ProductError('invalid_command','Action inconnue.',400)

    def _validate_verification(self,user,workspace,body):
        from .frontend_catalog import validate_session_selection
        if self.providers is None:raise ProductError('provider_unavailable','Aucun fournisseur configuré.',503)
        if body.get('account_id'):
            raise ProductError('verification_account_forbidden','Chaque demandeur utilise son propre compte lors de la vérification.',400)
        connection=body.get('connection_id') or None
        if connection and connection not in self._configured_connections(workspace.id):
            raise ProductError('connection_denied','Connexion non autorisée dans cet espace.',403)
        selection=validate_session_selection(self.providers,workspace,user,provider=body.get('provider') or None,
            provider_instance_id=body.get('provider_instance_id') or None,connection_id=connection,
            model_id=body.get('model_id') or None,model_options=body.get('model_options',{}))
        if selection is None:raise ProductError('verification_selection_unvalidated','Cette sélection ne peut pas être qualifiée.',400)
        result={'provider':selection['driver_kind'],'provider_instance_id':selection['provider_instance_id'],
                'model_id':selection['model_id'],'model_options':selection['model_options']}
        if selection.get('connection_id'):result['connection_id']=selection['connection_id']
        return result

    def _assign(self,db,user,actor,body,revision):
        identifier(actor)
        row=db.execute('SELECT * FROM authz_workspaces WHERE id=?',(body.get('workspace_id'),)).fetchone()
        workspace=self._workspace_row(row) if row else None
        if workspace is None:raise ProductError('workspace_denied','Espace inconnu.',404)
        if db.execute('SELECT id FROM authz_users WHERE id=?',(actor,)).fetchone() is None:
            raise ProductError('identity_not_found','Cette identité doit être préparée avant affectation.',404)
        previous=db.execute('SELECT * FROM authz_assignments WHERE workspace_id=? AND user_id=?',(workspace.id,actor)).fetchone()
        profiles=names(body.get('profile_ids',json.loads(previous['profile_ids']) if previous else []))
        sources=names(body.get('sources',json.loads(previous['sources']) if previous else []))
        connections=names(body.get('connections',json.loads(previous['connections']) if previous else []))
        active=body.get('active',previous['status']=='active' if previous else True)
        if type(active) is not bool:raise ProductError('invalid_assignment','État invalide.',400)
        if (not set(sources)<=(set(workspace.sources)&set(json.loads(row['sources'])))
                or not set(connections)<=(set(self._configured_connections(workspace.id))&set(json.loads(row['connections'])))):
            raise ProductError('assignment_scope_denied','Droits sources ou connexions hors périmètre.',403)
        permissions=self._permissions(db,profiles)
        if actor==user.user_id and active and not self.auth.is_operator(user):
            old_permissions=self._permissions(db,json.loads(previous['profile_ids'])) if previous and previous['status']=='active' else frozenset()
            if (not permissions<=old_permissions or not set(sources)<=set(json.loads(previous['sources']) if previous else [])
                    or not set(connections)<=set(json.loads(previous['connections']) if previous else [])):
                raise ProductError('self_escalation_denied','Vous ne pouvez pas augmenter vos propres privilèges.',403)
        db.execute('INSERT INTO authz_assignments VALUES(?,?,?,?,?,?,?) ON CONFLICT(workspace_id,user_id) DO UPDATE SET '
                   'profile_ids=excluded.profile_ids,sources=excluded.sources,connections=excluded.connections,revision=excluded.revision,status=excluded.status',
                   (workspace.id,actor,encode(profiles),encode(sources),encode(connections),revision,'active' if active else 'revoked'))
        self._project_assignment(db,user,db.execute('SELECT * FROM authz_assignments WHERE workspace_id=? AND user_id=?',(workspace.id,actor)).fetchone())

    def _project_assignment(self,db,user,assignment):
        row=db.execute('SELECT * FROM authz_workspaces WHERE id=?',(assignment['workspace_id'],)).fetchone()
        workspace=self._workspace_row(row)
        if workspace.managed:
            actor=assignment['user_id'];sources=json.loads(assignment['sources']);connections=json.loads(assignment['connections'])
            permissions=self._permissions(db,json.loads(assignment['profile_ids']))
            role='owner' if 'product.admin' in permissions else 'curator' if {'conversation.execute','knowledge.certify'}<=permissions else 'analyst' if 'conversation.execute' in permissions else 'viewer'
            current=db.execute('SELECT revision FROM collab_memberships WHERE workspace_id=? AND user_id=?',(workspace.id,actor)).fetchone()
            member_revision=(current[0] if current else 0)+1
            db.execute('INSERT INTO collab_memberships VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(workspace_id,user_id) DO UPDATE SET '
                       'role=excluded.role,sources_json=excluded.sources_json,connections_json=excluded.connections_json,revision=excluded.revision,status=excluded.status,updated_at=excluded.updated_at',
                       (workspace.id,actor,role,encode(sources),encode(connections),member_revision,assignment['status'],self.store.clock()))
            db.execute("UPDATE collab_source_activations SET status='revoked' WHERE workspace_id=? AND user_id=?",(workspace.id,actor))
            db.execute('UPDATE collab_workspaces SET revision=revision+1 WHERE id=?',(workspace.id,))
            self.store._collab_audit(db,workspace.id,user.user_id,'membership.update',actor,member_revision)
