"""Operator-only product archives with exact authorities and hash manifests."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import re
import stat
import time
from uuid import uuid4
from contextlib import contextmanager


RESTORE_MARKER='.harness-restore-in-progress'


@contextmanager
def _restore_gate(config,identity):
    root=Path(config.state)
    if root.is_symlink():raise ValueError('Restore product root cannot be a symlink')
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    marker=root/RESTORE_MARKER
    receipt={'version':1,'archive_sha256':identity}
    if marker.exists() or marker.is_symlink():
        if marker.is_symlink() or json.loads(marker.read_text())!=receipt:
            raise ValueError('An unfinished different restoration requires operator reconciliation')
    else:
        descriptor=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(descriptor,'w') as stream:json.dump(receipt,stream);stream.flush();os.fsync(stream.fileno())
    try:yield
    except BaseException:raise
    else:marker.unlink()


def _archive_objects(config,entries,destination,backend=None):
    by_key={}
    for item in entries:
        _validate_object_entry(item)
        if item['key'] in by_key and by_key[item['key']]!=item:raise ValueError('Private object identity collision')
        by_key[item['key']]=item
    entries=[by_key[key] for key in sorted(by_key)]
    (destination/'objects').mkdir(mode=0o700)
    if entries:
        backend=_objects(config,backend)
        for item in entries:
            value=backend.get(item['key'],item['bytes'])
            if len(value)!=item['bytes'] or hashlib.sha256(value).hexdigest()!=item['sha256']:
                raise ValueError('Private object integrity failed; no backup was declared successful')
            target=destination/'objects'/item['key'];target.write_bytes(value);target.chmod(0o600)
    return entries


def _validate_object_entry(item):
    if (not isinstance(item,dict) or set(item)!={'key','sha256','bytes'} or not isinstance(item['key'],str)
            or not re.fullmatch('[a-f0-9]{32}',item['key']) or not isinstance(item['sha256'],str)
            or not re.fullmatch('[a-f0-9]{64}',item['sha256']) or type(item['bytes']) is not int
            or not 0<=item['bytes']<=256*1024*1024):raise ValueError('Invalid private object archive inventory')


def _validate_objects(source,entries):
    seen=set()
    for item in entries:
        _validate_object_entry(item)
        if item['key'] in seen:raise ValueError('Duplicate private object archive identity')
        seen.add(item['key'])
        if _file_hash(source/'objects'/item['key'])!=(item['sha256'],item['bytes']):raise ValueError('Private object archive integrity mismatch')


def _restore_objects(config,source,entries,backend=None):
    if not entries:return
    backend=_objects(config,backend)
    for item in entries:
        value=(source/'objects'/item['key']).read_bytes()
        try:backend.put(item['key'],value)
        except FileExistsError:
            if backend.get(item['key'],item['bytes'])!=value:raise ValueError('Restore object collision') from None


def _environment(settings):
    from psycopg2.extensions import parse_dsn
    reference=settings.migration_dsn_env or settings.dsn_env
    value=os.environ.get(reference or '')
    if not value:raise ValueError('Operator state connection is unavailable')
    parsed=parse_dsn(value)
    # Credentials remain environment values, never command arguments or logs.
    environment={key:value for key,value in os.environ.items() if not key.startswith('PG')}
    mappings={'host':'PGHOST','hostaddr':'PGHOSTADDR','port':'PGPORT','dbname':'PGDATABASE',
              'user':'PGUSER','password':'PGPASSWORD','sslmode':'PGSSLMODE','sslcert':'PGSSLCERT',
              'sslkey':'PGSSLKEY','sslrootcert':'PGSSLROOTCERT','options':'PGOPTIONS',
              'service':'PGSERVICE','connect_timeout':'PGCONNECT_TIMEOUT'}
    if set(parsed)-set(mappings):raise ValueError('Unsupported PostgreSQL archive connection option')
    environment.update({mappings[key]:value for key,value in parsed.items()})
    return environment,value


def _binary(name,binary_dir=None):
    path=Path(binary_dir)/name if binary_dir else shutil.which(name)
    if not path or not Path(path).is_file():raise ValueError('PostgreSQL operator executable is unavailable')
    return str(path)


def _scopes(config,workspaces=None):
    settings=config.persistence
    if settings is None or settings.mode!='postgres':raise ValueError('PostgreSQL product configuration is required')
    workspaces=config.workspaces if workspaces is None else workspaces
    return [settings.scoped(config.tenant_id),*[settings.scoped(config.tenant_id+'/'+workspace.id) for workspace in workspaces]]


def _persisted_workspaces(config,cursor,product_schema,*,connector_registry=None):
    """Operator inventory; never instantiate AdminService or repair a volume."""
    from psycopg2 import sql
    from harness.product.admin_service import resolve_persisted_workspace
    cursor.execute('SELECT to_regclass(%s)',(product_schema+'.authz_workspaces',))
    records=[]
    if cursor.fetchone()[0]:
        cursor.execute(sql.SQL('SELECT id,label,status,template_id,sources,connections,owner_id,revision FROM {}.authz_workspaces ORDER BY id').format(sql.Identifier(product_schema)))
        columns=[item.name for item in cursor.description]
        records=[dict(zip(columns,row)) for row in cursor.fetchall()]
    workspaces={workspace.id:workspace for workspace in config.workspaces}
    for record in records:
        workspace=resolve_persisted_workspace(config,dict(record,status='active'),connector_registry=connector_registry)
        if workspace is None:raise ValueError('A historical workspace lacks a usable configuration')
        workspaces[workspace.id]=workspace
    return tuple(workspaces[key] for key in sorted(workspaces)),records


def _managed_root(config,workspace_id):
    return Path(config.state)/'managed-workspaces'/hashlib.sha256(workspace_id.encode()).hexdigest()


def _backup_workspace_definitions(config,workspaces,records,destination):
    static={workspace.id for workspace in config.workspaces}
    managed=[]
    for workspace in workspaces:
        if workspace.id in static:continue
        root=_managed_root(config,workspace.id)
        item={'workspace_id':workspace.id,'files':[],'directories':[]}
        paths=[root/'config'/'harness.toml',root/'.workspace-manifest.json']
        for directory in ('public','documents'):
            for path in sorted((root/directory).rglob('*')):
                if path.is_symlink():raise ValueError('Managed workspace files cannot be symlinks')
                if set(path.relative_to(root).parts)&{'workers','credentials','auth','secrets','.codex','.claude'}:
                    raise ValueError('Managed workspace data contains a forbidden credential path')
                if path.is_dir():item['directories'].append(path.relative_to(root).as_posix())
                else:paths.append(path)
        for path in paths:
            digest,size=_file_hash(path)
            relative=path.relative_to(root).as_posix()
            archive='workspace-files/'+str(sum(len(entry['files']) for entry in managed)+len(item['files']))
            _copy_exclusive(path,destination/archive)
            if _file_hash(destination/archive)!=(digest,size):raise ValueError('Managed configuration changed during backup')
            item['files'].append({'path':relative,'archive':archive,'sha256':digest,'bytes':size})
        managed.append(item)
    return {'records':records,'managed':managed}


def _workspace_restore_plan(config,source,definitions):
    """Verify archive bytes and plan new paths before creating anything."""
    from dataclasses import replace
    import tomllib
    from harness.product.admin_service import AdminService,identifier,names
    if not isinstance(definitions,dict) or set(definitions)!={'records','managed'}:
        raise ValueError('Invalid persisted workspace inventory')
    static={workspace.id:workspace for workspace in config.workspaces}
    workspaces=dict(static);records={};managed={}
    expected_record={'id','label','status','template_id','sources','connections','owner_id','revision'}
    for record in definitions['records']:
        if not isinstance(record,dict) or set(record)!=expected_record:raise ValueError('Invalid workspace record')
        identifier(record['id'])
        if (type(record['revision']) is not int or record['revision']<1
                or any(not isinstance(record[key],str) for key in ('label','status','template_id','sources','connections','owner_id'))):
            raise ValueError('Invalid workspace record fields')
        names(json.loads(record['sources']));names(json.loads(record['connections']))
        if record['id'] in records:raise ValueError('Duplicate workspace record')
        if record['template_id'] not in static or record['status'] not in {'active','inactive','archived'}:
            raise ValueError('Restore requires the original approved workspace template')
        records[record['id']]=record
    for item in definitions['managed']:
        if not isinstance(item,dict) or set(item)!={'workspace_id','files','directories'}:raise ValueError('Invalid managed workspace archive')
        name=item['workspace_id']
        if name in managed or name in static or name not in records:raise ValueError('Managed workspace archive identity mismatch')
        files={};archives=set()
        for entry in item['files']:
            if set(entry)!={'path','archive','sha256','bytes'}:raise ValueError('Invalid managed file metadata')
            relative,archive=Path(entry['path']),Path(entry['archive'])
            if (relative.is_absolute() or '..' in relative.parts or entry['path'] in files or archive.is_absolute()
                    or '..' in archive.parts or len(archive.parts)!=2 or archive.parts[0]!='workspace-files'
                    or entry['archive'] in archives or not re.fullmatch('[a-f0-9]{64}',entry['sha256'])
                    or type(entry['bytes']) is not int or entry['bytes']<0):raise ValueError('Managed file archive scope mismatch')
            if relative.as_posix() not in {'.workspace-manifest.json','config/harness.toml'} and relative.parts[0] not in {'public','documents'}:
                raise ValueError('Managed archive contains an unapproved private path')
            if _file_hash(source/archive)!=(entry['sha256'],entry['bytes']):raise ValueError('Managed file archive integrity mismatch')
            archives.add(entry['archive']);files[entry['path']]=entry
        if not {'.workspace-manifest.json','config/harness.toml'}<=set(files):raise ValueError('Managed configuration archive is incomplete')
        if any(files[key]['bytes']>1_100_000 for key in ('.workspace-manifest.json','config/harness.toml')):
            raise ValueError('Managed configuration exceeds its admission limit')
        for value in item['directories']:
            relative=Path(value)
            if relative.is_absolute() or '..' in relative.parts or not relative.parts or relative.parts[0] not in {'public','documents'}:
                raise ValueError('Managed directory archive scope mismatch')
        raw_manifest=json.loads((source/files['.workspace-manifest.json']['archive']).read_text())
        configuration=(source/files['config/harness.toml']['archive']).read_bytes()
        raw=tomllib.loads(configuration.decode('utf-8'))
        if not isinstance(raw_manifest,dict) or not isinstance(raw.get('harness'),dict) or not isinstance(raw.get('sources',{}),dict):
            raise ValueError('Invalid managed workspace configuration')
        AdminService._no_secrets(raw)
        canonical=set(raw.get('sources',{}));record=records[name];template=static[record['template_id']]
        if (raw_manifest.get('version')!=1 or raw_manifest.get('workspace_id')!=name
                or raw_manifest.get('template_id')!=template.id or set(raw_manifest.get('sources',[]))!=canonical
                or raw_manifest.get('config_sha256')!=hashlib.sha256(configuration).hexdigest()
                or not canonical<=set(template.sources) or not set(json.loads(record['sources']))<=canonical):
            raise ValueError('Managed workspace configuration does not match its authority')
        root=_managed_root(config,name)
        old_state=Path(raw.get('harness',{}).get('state',''))
        suffix=Path('managed-workspaces')/hashlib.sha256(name.encode()).hexdigest()/'state'
        if not old_state.is_absolute() or tuple(old_state.parts[-3:])!=suffix.parts:
            raise ValueError('Managed workspace state was not isolated')
        raw.setdefault('harness',{})['state']=str(root/'state')
        text='[harness]\n'+'\n'.join(AdminService._toml_value(k)+' = '+AdminService._toml_value(v) for k,v in raw['harness'].items())+'\n'
        for alias,settings in raw.get('sources',{}).items():
            text+='\n[sources.'+AdminService._toml_value(alias)+']\n'+'\n'.join(AdminService._toml_value(k)+' = '+AdminService._toml_value(v) for k,v in settings.items())+'\n'
        relocated=text.encode('utf-8')
        new_manifest=dict(raw_manifest,config_sha256=hashlib.sha256(relocated).hexdigest(),
                          restored_from_config_sha256=hashlib.sha256(configuration).hexdigest())
        managed[name]={'root':root,'files':files,'directories':item['directories'],'config':relocated,
                       'manifest':(json.dumps(new_manifest,sort_keys=True,separators=(',',':'))+'\n').encode('utf-8')}
        workspaces[name]=replace(template,id=name,config_path=root/'config'/'harness.toml',exposed_root=root/'public',
            conversation_files_root=root/'conversations',documents_root=root/'documents',sources=tuple(sorted(canonical)),
            managed=True,owner_users=(record['owner_id'],),users=(),groups=(),
            source_namespaces={key:value for key,value in template.source_namespaces.items() if key in canonical})
    if set(records)-set(static)!=set(managed):raise ValueError('Persisted workspace definitions are incomplete')
    return tuple(workspaces[key] for key in sorted(workspaces)),managed,records


def _restore_workspace_definitions(config,source,plan):
    from harness.compat.file_actions import _destination_directory
    for value in plan.values():
        root=value['root'];parent=root.parent
        if parent.is_symlink():raise ValueError('Managed workspace restore cannot follow a symlink')
        targets={relative:(value['config'] if relative=='config/harness.toml' else value['manifest'] if relative=='.workspace-manifest.json'
                           else None) for relative in value['files']}
        # Validate every existing destination before creating a new directory.
        for relative,data in targets.items():
            path=root/relative
            if any(candidate.is_symlink() for candidate in (root,*path.parents) if candidate==root or candidate.is_relative_to(root)):
                raise ValueError('Managed workspace restore cannot follow a symlink')
            entry=value['files'][relative]
            expected=(hashlib.sha256(data).hexdigest(),len(data)) if data is not None else (entry['sha256'],entry['bytes'])
            if path.exists() and _file_hash(path)!=expected:
                raise ValueError('Managed workspace restore collision')
        parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        with _destination_directory(parent,(root.name,)):pass
        for directory in ('state','public','conversations','documents','config',*value['directories']):
            with _destination_directory(root,Path(directory).parts):pass
        for relative,data in targets.items():
            path=Path(relative)
            if data is None:
                target=root/path
                if not target.exists():_copy_exclusive(source/value['files'][relative]['archive'],target)
                continue
            with _destination_directory(root,path.parts[:-1]) as directory:
                try:descriptor=os.open(path.name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=directory)
                except FileExistsError:continue
                with os.fdopen(descriptor,'wb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
                os.fsync(directory)


def _inventory(db,scopes):
    from psycopg2 import sql
    expected={hashlib.sha256(scope.namespace.encode()).hexdigest():scope.namespace for scope in scopes}
    result=[]
    with db.cursor() as cursor:
        cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'h_%'")
        for (schema,) in cursor.fetchall():
            cursor.execute("SELECT set_config('harness.namespace',%s,false)",(schema,))
            cursor.execute('SELECT to_regclass(%s)',(schema+'.harness_state_migrations',))
            if not cursor.fetchone()[0]:continue
            cursor.execute(sql.SQL('SELECT namespace_hash,logical_name FROM {}.harness_state_migrations').format(sql.Identifier(schema)))
            rows=cursor.fetchall()
            if len(rows)!=1 or rows[0][0] not in expected:continue
            hashed,logical=rows[0]
            scope=next(scope for scope in scopes if scope.namespace==expected[hashed])
            if scope.database(logical).schema!=schema:raise ValueError('State namespace identity mismatch')
            result.append({'namespace':scope.namespace,'namespace_hash':hashed,'logical_name':logical,'schema':schema})
    if {row['namespace'] for row in result}!={scope.namespace for scope in scopes}:
        raise ValueError('An expected product/workspace authority is missing; backup would be incomplete')
    return sorted(result,key=lambda row:row['schema'])


@contextmanager
def _frozen(db,inventory):
    with db.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout='5s'")
        for row in inventory:
            key=int.from_bytes(hashlib.sha256(row['schema'].encode()).digest()[:8],'big',signed=True)
            cursor.execute('SELECT pg_advisory_xact_lock(%s)',(key,))
        try:yield
        finally:db.rollback()


def _objects(config,backend=None):
    from harness.product.artifacts import ObjectStorageConfig,FileObjects,S3Objects
    if backend is not None:return backend
    settings=config.object_storage or ObjectStorageConfig()
    return S3Objects(settings) if settings.driver=='s3' else FileObjects(settings.root or config.state/'private'/'objects')


def _file_hash(path):
    if path.is_symlink():raise ValueError('Backup files cannot be symlinks')
    descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    digest=hashlib.sha256()
    with os.fdopen(descriptor,'rb') as stream:
        before=os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1:raise ValueError('Backup requires regular, unaliased files')
        while chunk:=stream.read(1024*1024):digest.update(chunk)
        after=os.fstat(stream.fileno())
        if (before.st_ino,before.st_dev,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_dev,after.st_size,after.st_mtime_ns):
            raise ValueError('A file changed during the quiescent backup')
    return digest.hexdigest(),before.st_size


def _copy_exclusive(source,target):
    target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    descriptor=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    source_descriptor=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(source_descriptor,'rb') as original,os.fdopen(descriptor,'wb') as destination:
        shutil.copyfileobj(original,destination,1024*1024)
        destination.flush();os.fsync(destination.fileno())


def _location_roots(config,workspaces=None):
    from harness.product.artifacts import ObjectStorageConfig
    objects=config.object_storage or ObjectStorageConfig()
    result={}
    if objects.driver=='filesystem':result['objects']=Path(objects.root or config.state/'private'/'objects')
    workspaces=config.workspaces if workspaces is None else workspaces
    result.update({'conversation-files:'+workspace.id:Path(workspace.conversation_files_root or config.state/'private'/'conversations') for workspace in workspaces})
    static={workspace.id for workspace in config.workspaces}
    for workspace in workspaces:
        if workspace.id not in static:continue
        for name,path in (('public',workspace.exposed_root),('documents',workspace.documents_root)):
            if path is not None and Path(path).is_relative_to(config.state):
                result['workspace-'+name+':'+workspace.id]=Path(path)
    return result


def _backup_private_files(config,cursor,product_schema,destination,workspaces=None):
    from psycopg2 import sql
    from harness.product.file_scope import _identity
    cursor.execute(sql.SQL('SELECT location_key,storage_id FROM {}.product_storage_locations').format(sql.Identifier(product_schema)))
    workspaces=config.workspaces if workspaces is None else workspaces
    locations=dict(cursor.fetchall())
    cursor.execute(sql.SQL('SELECT id,workspace_id FROM {}.sessions').format(sql.Identifier(product_schema)))
    sessions=cursor.fetchall()
    return _backup_private_rows(config,destination,workspaces,locations,sessions)


def _backup_private_rows(config,destination,workspaces,locations,sessions,*,require_admitted=True):
    from harness.product.file_scope import _identity
    roots=_location_roots(config,workspaces)
    if set(locations)-set(roots):raise ValueError('An admitted private storage location is missing from operator configuration')
    configured={workspace.id for workspace in workspaces}
    if any(workspace not in configured for _session,workspace in sessions):raise ValueError('A historical workspace must remain configured for a complete backup')
    markers=[];files=[]
    for key,identity in locations.items():
        root=roots[key]
        marker=root/'.harness-storage-id'
        if root.is_symlink() or marker.is_symlink() or not marker.is_file() or marker.read_text()!=identity:
            raise ValueError('Private storage identity does not match its admitted location')
        markers.append({'location_key':key,'storage_id':identity})
    for key,root in roots.items():
        if key=='objects':continue
        if not key.startswith('conversation-files:'):
            if not root.exists():continue
            subtrees=[root]
        else:
            workspace=key.split(':',1)[1]
            subtrees=[root/_identity(workspace)/_identity(session) for session,owner_workspace in sessions if workspace==owner_workspace]
            if require_admitted and key not in locations and any(path.exists() for path in subtrees):
                raise ValueError('Private conversation files lack their admitted storage identity')
        for subtree in subtrees:
            if subtree.is_symlink():raise ValueError('Private conversation files cannot be symlinks')
            if not subtree.exists():continue
            for path in sorted(subtree.rglob('*')):
                if path.is_symlink():raise ValueError('Private conversation files cannot be symlinks')
                if path.is_dir():continue
                if any(part in {'workers','credentials','auth','secrets','.codex','.claude'} for part in path.relative_to(root).parts):
                    raise ValueError('A private workspace data directory contains a forbidden credential path')
                digest,size=_file_hash(path)
                relative=path.relative_to(root).as_posix()
                archive='working/'+str(len(files))
                _copy_exclusive(path,destination/archive)
                if _file_hash(destination/archive)!=(digest,size):raise ValueError('Private file changed during backup')
                files.append({'location_key':key,'path':relative,'archive':archive,'sha256':digest,'bytes':size})
    return markers,files


def _restore_private_files(config,source,manifest,workspaces=None,*,validate_only=False):
    roots=_location_roots(config,workspaces)
    entries=[]
    seen=set();markers=[]
    for item in manifest['working_files']:
        if not isinstance(item,dict) or set(item)!={'location_key','path','archive','sha256','bytes'}:
            raise ValueError('Invalid private file archive metadata')
        key=item['location_key'];relative=Path(item['path']);archive=Path(item['archive'])
        if (key not in roots or key=='objects' or relative.is_absolute() or not relative.parts or '..' in relative.parts
                or set(relative.parts)&{'workers','credentials','auth','secrets','.codex','.claude'}
                or archive.is_absolute() or '..' in archive.parts or len(archive.parts)!=2 or archive.parts[0]!='working'
                or (key,item['path']) in seen or type(item['bytes']) is not int or item['bytes']<0
                or not isinstance(item['sha256'],str) or not re.fullmatch('[a-f0-9]{64}',item['sha256'])):
            raise ValueError('Private file archive scope mismatch')
        seen.add((key,item['path']))
        original=source/archive
        if _file_hash(original)!=(item['sha256'],item['bytes']):raise ValueError('Private file archive integrity mismatch')
        target=roots[key]/relative
        if roots[key].is_symlink() or any(parent.is_symlink() for parent in target.parents if parent.is_relative_to(roots[key])):
            raise ValueError('Private restore paths cannot contain symlinks')
        if target.exists() and _file_hash(target)!=(item['sha256'],item['bytes']):raise ValueError('Private file restore collision')
        readonly=key.startswith('conversation-files:') and len(relative.parts)>3 and relative.parts[2]=='input'
        entries.append((original,target,readonly))
    for item in manifest['storage_locations']:
        if not isinstance(item,dict) or set(item)!={'location_key','storage_id'}:raise ValueError('Invalid private storage metadata')
        key,identity=item['location_key'],item['storage_id']
        if key not in roots or not re.fullmatch(r'[a-f0-9]{32}',identity):raise ValueError('Private storage archive identity mismatch')
        root=roots[key]
        if root.is_symlink():raise ValueError('Private restore storage cannot be a symlink')
        marker=root/'.harness-storage-id'
        if marker.exists() or marker.is_symlink():
            if marker.is_symlink() or marker.read_text()!=identity:raise ValueError('Private storage identity collision')
        markers.append((root,marker,identity))
    if validate_only:return
    for root,marker,identity in markers:
        root.mkdir(parents=True,exist_ok=True,mode=0o700)
        if not marker.exists():
            descriptor=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(descriptor,'w') as stream:stream.write(identity)
    for original,target,readonly in entries:
        if not target.exists():_copy_exclusive(original,target)
        if readonly:
            descriptor=os.open(target,os.O_RDONLY|os.O_NOFOLLOW)
            try:os.fchmod(descriptor,0o400)
            finally:os.close(descriptor)


def _grant_restored_application(cursor,config,inventory):
    from psycopg2 import sql
    from .revisions import INFRASTRUCTURE
    role=config.persistence.application_role
    if not role:raise ValueError('Restore requires an explicit restricted application_role for privilege readmission')
    cursor.execute('SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=%s',(role,))
    flags=cursor.fetchone()
    if not flags or flags!=(False,False):raise ValueError('Restore application role must be non-superuser and non-BYPASSRLS')
    actor=sql.Identifier(role)
    for authority in inventory:
        schema=authority['schema'];name=sql.Identifier(schema)
        cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(name,actor))
        cursor.execute(sql.SQL('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {} TO {}').format(name,actor))
        cursor.execute(sql.SQL('GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}').format(name,actor))
        cursor.execute("SELECT relname,relkind,relrowsecurity,relforcerowsecurity,pg_has_role(%s,relowner,'MEMBER') FROM pg_class WHERE relnamespace=%s::regnamespace AND relkind IN('r','v')",(role,schema))
        for table,kind,enabled,forced,owner in cursor.fetchall():
            if owner:raise ValueError('Restore application role must not own or assume ownership of state tables')
            if kind=='r' and not (enabled and forced):raise ValueError('Restored authoritative table lacks forced row security')
            if kind=='v' or table in INFRASTRUCTURE:
                cursor.execute(sql.SQL('GRANT SELECT ON {}.{} TO {}').format(name,sql.Identifier(table),actor))
                cursor.execute(sql.SQL('REVOKE INSERT,UPDATE,DELETE ON {}.{} FROM {}').format(name,sql.Identifier(table),actor))
            else:
                cursor.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON {}.{} TO {}').format(name,sql.Identifier(table),actor))


def backup_product(config,destination,*,quiescent=False,object_backend=None,binary_dir=None,connector_registry=None):
    """Freeze all configured logical authorities and archive immutable objects."""
    import psycopg2
    from psycopg2 import sql
    if not quiescent:raise ValueError('Stop all state writers and explicitly confirm quiescence')
    if (config.state/RESTORE_MARKER).exists():raise ValueError('An unfinished restoration cannot be backed up as complete')
    destination=Path(destination).resolve()
    if destination.exists() or destination.is_relative_to(config.state):raise ValueError('Backup destination must be new and outside product state')
    _scopes(config)  # Validate the selected persistence backend before any write.
    environment,dsn=_environment(config.persistence)
    destination.mkdir(mode=0o700,parents=True)
    archive=destination/'state.dump'
    with closing(psycopg2.connect(dsn)) as db:
        product_schema=config.persistence.scoped(config.tenant_id).database('product.sqlite3').schema
        with db.cursor() as cursor:
            cursor.execute("SELECT set_config('harness.namespace',%s,false)",(product_schema,))
            workspaces,workspace_records=_persisted_workspaces(config,cursor,product_schema,connector_registry=connector_registry)
        scopes=_scopes(config,workspaces)
        inventory=_inventory(db,scopes)
        with _frozen(db,inventory),db.cursor() as cursor:
            objects=[];counts=[]
            product_schema=next(row['schema'] for row in inventory if row['logical_name']=='product.sqlite3' and row['namespace']==scopes[0].namespace)
            cursor.execute("SELECT set_config('harness.namespace',%s,false)",(product_schema,))
            definitions=_backup_workspace_definitions(config,workspaces,workspace_records,destination)
            locations,working=_backup_private_files(config,cursor,product_schema,destination,workspaces)
            for authority in inventory:
                schema=authority['schema']
                cursor.execute("SELECT set_config('harness.namespace',%s,false)",(schema,))
                cursor.execute("SELECT relname FROM pg_class WHERE relnamespace=%s::regnamespace AND relkind='r'",(schema,))
                for (table,) in cursor.fetchall():
                    if table in {'private_auth_state','provider_logins','local_auth_tokens'}:continue
                    cursor.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier(schema),sql.Identifier(table)))
                    counts.append({'schema':schema,'table':table,'rows':cursor.fetchone()[0]})
                cursor.execute('SELECT to_regclass(%s)',(schema+'.private_artifacts',))
                if cursor.fetchone()[0]:
                    cursor.execute(sql.SQL('SELECT object_key,sha256,bytes,status FROM {}.private_artifacts').format(sql.Identifier(schema)))
                    for key,digest,size,status in cursor.fetchall():
                        if status!='ready':raise ValueError('An unfinished artifact publication requires reconciliation before backup')
                        if not re.fullmatch(r'[a-f0-9]{32}',key) or not re.fullmatch(r'[a-f0-9]{64}',digest) or not 0<=size<=256*1024*1024:raise ValueError('Invalid artifact metadata')
                        objects.append({'key':key,'sha256':digest,'bytes':size})
                cursor.execute('SELECT to_regclass(%s)',(schema+'.conversation_documents',))
                if cursor.fetchone()[0]:
                    cursor.execute(sql.SQL('SELECT object_key,sha256,bytes,upload_status FROM {}.conversation_documents').format(sql.Identifier(schema)))
                    for key,digest,size,status in cursor.fetchall():
                        if status!='ready':raise ValueError('An unfinished document publication requires reconciliation before backup')
                        if not re.fullmatch(r'[a-f0-9]{32}',key) or not re.fullmatch(r'[a-f0-9]{64}',digest) or not 0<size<=256*1024*1024:
                            raise ValueError('Invalid document input metadata')
                        objects.append({'key':key,'sha256':digest,'bytes':size})
            objects=_archive_objects(config,objects,destination,object_backend)
            command=[_binary('pg_dump',binary_dir),'--format=custom','--no-owner','--no-privileges','--file',str(archive)]
            for item in inventory:
                command.extend(['--schema',item['schema'],'--exclude-table-data='+item['schema']+'.private_auth_state','--exclude-table-data='+item['schema']+'.provider_logins','--exclude-table-data='+item['schema']+'.local_auth_tokens'])
            process=subprocess.run(command,env=environment,capture_output=True,timeout=300)
            if process.returncode:raise RuntimeError('PostgreSQL product archive failed; no backup was declared successful')
    archive.chmod(0o600)
    manifest={'version':4,'authorities':inventory,'counts':counts,'objects':objects,'archive':'state.dump',
              'workspace_definitions':definitions,
              'storage_locations':locations,'working_files':working,
              'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'native_credentials_included':False,
              'encryption_keys_included':False,'ephemeral_login_state_included':False}
    path=destination/'manifest.json';path.write_text(json.dumps(manifest,sort_keys=True,indent=2)+'\n');path.chmod(0o600)
    return {'status':'backed_up','authorities':len(inventory),'objects':len(objects),'working_files':len(working),
            'managed_workspaces':len(definitions['managed']),'sha256':manifest['sha256'],
            'native_credentials_included':False,'encryption_keys_included':False}


def restore_product(config,source,*,object_backend=None,binary_dir=None):
    """Restore into absent namespaces on an operator-selected target database."""
    import psycopg2
    from psycopg2 import sql
    source=Path(source)
    raw_manifest=(source/'manifest.json').read_bytes()
    manifest=json.loads(raw_manifest)
    expected={'version','authorities','counts','objects','archive','sha256','native_credentials_included','encryption_keys_included','ephemeral_login_state_included','storage_locations','working_files'}
    if manifest.get('version')==4:expected.add('workspace_definitions')
    if set(manifest)!=expected or manifest['version'] not in (3,4) or manifest['archive']!='state.dump':raise ValueError('Invalid product archive manifest')
    if any(manifest[key] is not False for key in ('native_credentials_included','encryption_keys_included','ephemeral_login_state_included')):
        raise ValueError('Product archives must exclude credentials and ephemeral authentication')
    workspaces,workspace_plan,workspace_records=_workspace_restore_plan(config,source,manifest.get('workspace_definitions',{'records':[],'managed':[]}))
    scopes=_scopes(config,workspaces);names={scope.namespace:scope for scope in scopes}
    inventory=manifest['authorities'];schemas=[]
    for item in inventory:
        scope=names.get(item.get('namespace'))
        if scope is None or scope.database(item['logical_name']).schema!=item['schema']:raise ValueError('Product archive scope mismatch')
        schemas.append(item['schema'])
    if len(set(schemas))!=len(schemas) or {item['namespace'] for item in inventory}!=set(names):raise ValueError('Incomplete or duplicated product archive inventory')
    archive=source/'state.dump'
    if archive.is_symlink() or hashlib.sha256(archive.read_bytes()).hexdigest()!=manifest['sha256']:raise ValueError('Product archive integrity mismatch')
    _validate_objects(source,manifest['objects'])
    _restore_private_files(config,source,manifest,workspaces,validate_only=True)
    environment,dsn=_environment(config.persistence)
    with closing(psycopg2.connect(dsn)) as db,db.cursor() as cursor:
        cursor.execute('SELECT nspname FROM pg_namespace WHERE nspname=ANY(%s)',(schemas,))
        if cursor.fetchone():raise ValueError('Restore target namespaces must be absent; existing state is never overwritten')
    with _restore_gate(config,hashlib.sha256(raw_manifest).hexdigest()):
        _restore_workspace_definitions(config,source,workspace_plan)
        _restore_private_files(config,source,manifest,workspaces)
        _restore_objects(config,source,manifest['objects'],object_backend)
        database=environment.get('PGDATABASE','postgres')
        if '=' in database or '://' in database:raise ValueError('Archive database name must be a plain identifier')
        process=subprocess.run([_binary('pg_restore',binary_dir),'--single-transaction','--exit-on-error','--no-owner','--no-privileges','--dbname',database,str(archive)],
                               env=environment,capture_output=True,timeout=300)
        if process.returncode:raise RuntimeError('Product restore failed and its transaction was rolled back')
        with closing(psycopg2.connect(dsn)) as db,db.cursor() as cursor:
            if _inventory(db,scopes)!=inventory:raise ValueError('Restored authority inventory verification failed')
            for item in manifest['counts']:
                if item['schema'] not in schemas:raise ValueError('Unexpected archive table scope')
                cursor.execute("SELECT set_config('harness.namespace',%s,false)",(item['schema'],))
                cursor.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier(item['schema']),sql.Identifier(item['table'])))
                if cursor.fetchone()[0]!=item['rows']:raise ValueError('Restored table count verification failed')
            # Restoring bytes is not authorization to resume a native SDK, replay a
            # pending approval, or claim a computation which belonged to a lost
            # process. Preserve immutable journal/binding/evidence payloads and add
            # a distinct operator provenance record for these control projections.
            product_schema=next(item['schema'] for item in inventory if item['logical_name']=='product.sqlite3' and item['namespace']==scopes[0].namespace)
            cursor.execute("SELECT set_config('harness.namespace',%s,false)",(product_schema,))
            if manifest['version']==4:
                cursor.execute(sql.SQL('SELECT id,label,status,template_id,sources,connections,owner_id,revision FROM {}.authz_workspaces ORDER BY id').format(sql.Identifier(product_schema)))
                columns=[item.name for item in cursor.description]
                restored_records={row['id']:row for row in (dict(zip(columns,values)) for values in cursor.fetchall())}
                if restored_records!=workspace_records:raise ValueError('Restored workspace definitions do not match the verified archive')
            cursor.execute(sql.SQL('SELECT id,account_scope,host_id,generation FROM {}.native_login_dispatch WHERE status=\'running\'').format(sql.Identifier(product_schema)))
            native=cursor.fetchall()
            cursor.execute(sql.SQL("SELECT l.task_id,l.scope,coalesce(d.host_id,'unknown'),l.generation FROM {}.native_account_leases l LEFT JOIN {}.task_dispatch d ON d.task_id=l.task_id").format(sql.Identifier(product_schema),sql.Identifier(product_schema)))
            native.extend(cursor.fetchall())
            for job,scope,host,generation in native:
                cursor.execute(sql.SQL('''INSERT INTO {}.native_account_quarantine(scope,host_id,job_id,reason,generation,created_at)
                    VALUES(%s,%s,%s,'restore_requires_host_cleanup',%s,%s) ON CONFLICT(scope) DO UPDATE
                    SET reason=excluded.reason,cleared_at=NULL,cleared_by=NULL''').format(sql.Identifier(product_schema)),
                    (scope,host,job,generation,time.time()))
            cursor.execute(sql.SQL("UPDATE {}.native_login_dispatch SET status='interrupted',owner=NULL,expires_at=0,error_code='restore_requires_reauthentication' WHERE status IN('queued','running')").format(sql.Identifier(product_schema)))
            cursor.execute(sql.SQL("UPDATE {}.provider_accounts SET content=jsonb_set(content::jsonb,'{{connection_status}}','\"needs_reauthentication\"')::text").format(sql.Identifier(product_schema)))
            cursor.execute(sql.SQL("SELECT id,session_id FROM {}.tasks WHERE status IN('queued','running','waiting','finalizing')").format(sql.Identifier(product_schema)))
            interrupted=cursor.fetchall()
            cursor.execute(sql.SQL("UPDATE {}.tasks SET status='interrupted',error_code='restore_requires_reconciliation' WHERE status IN('queued','running','waiting','finalizing')").format(sql.Identifier(product_schema)))
            cursor.execute(sql.SQL("UPDATE {}.task_dispatch SET status='interrupted',owner=NULL,expires_at=0,checkpoint=NULL,cancel_requested=1 WHERE status IN('queued','running')").format(sql.Identifier(product_schema)))
            for task,session in interrupted:
                cursor.execute(sql.SQL("INSERT INTO {}.events(session_id,task_id,type,payload,created_at) VALUES(%s,%s,'task.interrupted',%s,%s)").format(sql.Identifier(product_schema)),
                    (session,task,json.dumps({'code':'restore_requires_reconciliation','message':'Cette demande a été interrompue lors de la restauration. Vérifiez les opérations déjà effectuées avant de la relancer.'}),time.time()))
            cursor.execute(sql.SQL("UPDATE {}.decisions SET status='superseded' WHERE status='pending'").format(sql.Identifier(product_schema)))
            cursor.execute(sql.SQL('DELETE FROM {}.native_account_leases').format(sql.Identifier(product_schema)))
            cursor.execute('SELECT to_regclass(%s)',(product_schema+'.local_auth_tokens',))
            if cursor.fetchone()[0]:
                cursor.execute(sql.SQL('DELETE FROM {}.local_auth_tokens').format(sql.Identifier(product_schema)))
            for authority in inventory:
                schema=authority['schema'];cursor.execute("SELECT set_config('harness.namespace',%s,false)",(schema,))
                cursor.execute('SELECT to_regclass(%s)',(schema+'.action_authorizations',))
                if cursor.fetchone()[0]:
                    cursor.execute(sql.SQL('UPDATE {}.action_authorizations SET revoked_at=%s WHERE revoked_at IS NULL').format(sql.Identifier(schema)),(time.time(),))
                    cursor.execute(sql.SQL("UPDATE {}.idempotency SET status='uncertain' WHERE status<>'completed'").format(sql.Identifier(schema)))
            cursor.execute("SELECT set_config('harness.namespace',%s,false)",(product_schema,))
            cursor.execute(sql.SQL('INSERT INTO {}.state_import_provenance VALUES(%s,%s,%s,%s)').format(sql.Identifier(product_schema)),
                (uuid4().hex,manifest['sha256'],json.dumps({'operation':'restore','native_sessions_require_reauthentication':True,
                    'inflight_ownership_interrupted':True,'pending_approvals_superseded':True,'historical_payloads_rewritten':False},sort_keys=True),time.time()))
            _grant_restored_application(cursor,config,inventory)
            db.commit()
        return {'status':'restored','authorities':len(schemas),'objects':len(manifest['objects']),'working_files':len(manifest['working_files']),
                'managed_workspaces':len(workspace_plan),
                'requires_explicit_readmission':True,'native_credentials_restored':False,'encryption_keys_restored':False}


def _local_state_roots(config,workspaces,plan=None,*,connector_registry=None):
    from harness.config import Config
    static={workspace.id for workspace in config.workspaces}
    roots={'product':Path(config.state)}
    for workspace in workspaces:
        if workspace.id not in static and plan is not None:
            state=_managed_root(config,workspace.id)/'state'
        else:
            base=Config.load(workspace.config_path,connector_registry=connector_registry) if workspace.config_path else None
            state=base.state if base is not None else config.state/'workspaces'/workspace.id
        roots['workspace:'+workspace.id]=Path(state)
    return roots


def _local_workspace_inventory(config,connection,*,connector_registry=None):
    from harness.product.admin_service import resolve_persisted_workspace
    tables={row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    records=([dict(row) for row in connection.execute('SELECT id,label,status,template_id,sources,connections,owner_id,revision FROM authz_workspaces ORDER BY id')]
             if 'authz_workspaces' in tables else [])
    workspaces={workspace.id:workspace for workspace in config.workspaces}
    for row in records:workspaces[row['id']]=resolve_persisted_workspace(config,dict(row,status='active'),connector_registry=connector_registry)
    return tuple(workspaces[key] for key in sorted(workspaces)),records,tables


def _local_sqlite_authorities(roots):
    """Enumerate every recognized local database under the admitted roots."""
    from harness.persistence.revisions import baseline_inventory
    primary=roots['product']/'product.sqlite3'
    if primary.is_symlink() or not primary.is_file():raise ValueError('Product authority is missing')
    files=[('product','product.sqlite3',primary)];seen={primary}
    logical=set(baseline_inventory()['schemas'])|set(baseline_inventory()['aliases'])
    for scope,root in roots.items():
        if root.is_symlink() or not root.is_dir():raise ValueError('An expected workspace state root is missing')
        if scope=='product':continue
        found=False
        for name in sorted(logical-{'product.sqlite3'}):
            path=root/name
            if path.is_symlink():raise ValueError('Managed database cannot be a symlink')
            if path.is_file():
                found=True
                if path in seen:raise ValueError('Two workspaces share a physical state authority')
                seen.add(path);files.append((scope,name,path))
        if not found:raise ValueError('A workspace authority is not initialized; run explicit migrate-state before backup')
    return files


def backup_sqlite_product(config,destination,*,quiescent=False,object_backend=None,connector_registry=None):
    """Complete local product archive; old database-only archives stay distinct."""
    import sqlite3
    from contextlib import ExitStack
    from harness.persistence import PersistenceSettings
    from harness.product_release import snapshot_sqlite_database
    if PersistenceSettings.parse(config.persistence).mode!='sqlite':raise ValueError('Explicit SQLite configuration required')
    if not quiescent:raise ValueError('Stop all writers and explicitly confirm quiescence')
    if (config.state/RESTORE_MARKER).exists():raise ValueError('An unfinished restoration cannot be backed up as complete')
    destination=Path(destination).resolve()
    if destination.exists() or destination.is_relative_to(config.state):raise ValueError('Backup destination must be new and outside state')
    primary=config.state/'product.sqlite3'
    if primary.is_symlink() or not primary.is_file():raise ValueError('Product authority is missing')
    with ExitStack() as stack:
        import fcntl
        locked=set()
        def lock(root):
            marker=root/'.owner.lock'
            if marker in locked or not marker.exists():return
            if marker.is_symlink():raise ValueError('State ownership cannot be a symlink')
            stream=stack.enter_context(marker.open('rb'))
            try:fcntl.flock(stream,fcntl.LOCK_SH|fcntl.LOCK_NB)
            except BlockingIOError:raise ValueError('Product server is active; stop writers before backup') from None
            locked.add(marker)
        lock(config.state)
        connection=stack.enter_context(closing(sqlite3.connect(primary.as_uri()+'?mode=ro',uri=True)))
        connection.row_factory=sqlite3.Row
        workspaces,records,tables=_local_workspace_inventory(config,connection,connector_registry=connector_registry)
        roots=_local_state_roots(config,workspaces,connector_registry=connector_registry)
        if any(destination.is_relative_to(root) for root in roots.values()):raise ValueError('Backup must be outside every state root')
        for scope,root in roots.items():
            if root.is_symlink() or not root.is_dir():raise ValueError('An expected workspace state root is missing')
            lock(root)
        files=_local_sqlite_authorities(roots)
        destination.mkdir(parents=True,mode=0o700)
        (destination/'databases').mkdir(mode=0o700)
        inventory=[]
        for index,(scope,logical_name,path) in enumerate(files):
            archive='databases/'+str(index)+'.sqlite3';target=destination/archive
            snapshot_sqlite_database(path,target,exclude_ephemeral=scope=='product')
            digest,size=_file_hash(target)
            inventory.append({'scope':scope,'logical_name':logical_name,'archive':archive,'sha256':digest,'bytes':size})
        definitions=_backup_workspace_definitions(config,workspaces,records,destination)
        locations=dict(connection.execute('SELECT location_key,storage_id FROM product_storage_locations')) if 'product_storage_locations' in tables else {}
        sessions=[tuple(row) for row in connection.execute('SELECT id,workspace_id FROM sessions')]
        markers,working=_backup_private_rows(config,destination,workspaces,locations,sessions,require_admitted=False)
        entries=[]
        for table,status in (('private_artifacts','status'),('conversation_documents','upload_status')):
            if table not in tables:continue
            for row in connection.execute('SELECT object_key,sha256,bytes,'+status+' AS status FROM '+table):
                if row['status']!='ready':raise ValueError('An unfinished publication requires reconciliation before backup')
                entries.append({'key':row['object_key'],'sha256':row['sha256'],'bytes':row['bytes']})
        objects=_archive_objects(config,entries,destination,object_backend)
        manifest={'version':4,'kind':'sqlite_product','databases':inventory,'workspace_definitions':definitions,
                  'objects':objects,'storage_locations':markers,'working_files':working,
                  'native_credentials_included':False,'encryption_keys_included':False,'ephemeral_login_state_included':False}
        from harness.product_release import _atomic_json
        _atomic_json(destination/'manifest.json',manifest)
    return {'status':'backed_up','kind':'sqlite_product','databases':len(inventory),'objects':len(objects),
            'working_files':len(working),'managed_workspaces':len(definitions['managed']),
            'native_credentials_included':False,'encryption_keys_included':False}


def _reconcile_local_authority(path,*,product=False,archive_sha256=''):
    import sqlite3
    from harness.persistence.revisions import HEAD
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory=sqlite3.Row
        tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        revision=db.execute('SELECT version_num FROM alembic_version').fetchone()[0] if 'alembic_version' in tables else None
        if revision not in (None,'0001_state_baseline','0002_state_contracts','0003_product_industrialization','0004_catalog_maintenance','0005_conversation_artifacts','0006_module_synergy','0007_knowledge_retention',HEAD):
            raise ValueError('Unknown SQLite state revision')
        # Offline reconciliation precedes explicit migration. Its trusted
        # connection must satisfy the archived fence, never disable that fence
        # or pretend the restored authority already runs the new schema.
        db.create_function('harness_writer_revision',0,lambda:revision or HEAD)
        if product:
            native=[]
            if 'native_login_dispatch' in tables:
                native.extend(tuple(row) for row in db.execute("SELECT id,account_scope,host_id,generation FROM native_login_dispatch WHERE status='running'"))
            if 'native_account_leases' in tables:
                native.extend(tuple(row) for row in db.execute("SELECT l.task_id,l.scope,coalesce(d.host_id,'unknown'),l.generation FROM native_account_leases l LEFT JOIN task_dispatch d ON d.task_id=l.task_id"))
            if 'native_account_quarantine' in tables:
                for job,scope,host,generation in native:
                    if scope:db.execute("INSERT INTO native_account_quarantine(scope,host_id,job_id,reason,generation,created_at) "
                        "VALUES(?,?,?,'restore_requires_host_cleanup',?,?) ON CONFLICT(scope) DO UPDATE SET "
                        "reason=excluded.reason,cleared_at=NULL,cleared_by=NULL",(scope,host,job,generation,time.time()))
            active=[tuple(row) for row in db.execute("SELECT id,session_id FROM tasks WHERE status IN('queued','running','waiting','finalizing')")]
            db.execute("UPDATE tasks SET status='interrupted',error_code='restore_requires_reconciliation' WHERE status IN('queued','running','waiting','finalizing')")
            for table in ('private_auth_state','provider_logins','local_auth_tokens','native_session_state'):
                if table in tables:db.execute('DELETE FROM '+table)
            if 'task_dispatch' in tables:db.execute("UPDATE task_dispatch SET status='interrupted',owner=NULL,expires_at=0,checkpoint=NULL,cancel_requested=1 WHERE status IN('queued','running')")
            if 'native_login_dispatch' in tables:db.execute("UPDATE native_login_dispatch SET status='interrupted',owner=NULL,expires_at=0,error_code='restore_requires_reauthentication' WHERE status IN('queued','running')")
            if 'native_account_leases' in tables:db.execute('DELETE FROM native_account_leases')
            if 'collab_source_activations' in tables:db.execute("UPDATE collab_source_activations SET status='revoked'")
            if 'decisions' in tables:db.execute("UPDATE decisions SET status='superseded' WHERE status='pending'")
            if 'provider_accounts' in tables:
                for row in db.execute('SELECT user_id,workspace_id,provider,account_id,content FROM provider_accounts').fetchall():
                    content=json.loads(row['content']);content['connection_status']='needs_reauthentication'
                    db.execute('UPDATE provider_accounts SET content=? WHERE user_id=? AND workspace_id=? AND provider=? AND account_id=?',
                        (json.dumps(content),row['user_id'],row['workspace_id'],row['provider'],row['account_id']))
            for task,session in active:
                db.execute("INSERT INTO events(session_id,task_id,type,payload,created_at) VALUES(?,?,'task.interrupted',?,?)",
                    (session,task,json.dumps({'code':'restore_requires_reconciliation','message':'Traitement interrompu lors de la restauration.'}),time.time()))
            if 'state_import_provenance' in tables:
                db.execute('INSERT INTO state_import_provenance VALUES(?,?,?,?)',(uuid4().hex,archive_sha256,
                    json.dumps({'operation':'restore','inflight_ownership_interrupted':True,'pending_approvals_superseded':True,
                                'historical_payloads_rewritten':False}),time.time()))
        if 'action_authorizations' in tables:db.execute('UPDATE action_authorizations SET revoked_at=? WHERE revoked_at IS NULL',(time.time(),))
        if 'idempotency' in tables:db.execute("UPDATE idempotency SET status='uncertain' WHERE status<>'completed'")
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Restored SQLite integrity verification failed')


def restore_sqlite_product(config,source,*,object_backend=None,connector_registry=None):
    import sqlite3
    from harness.persistence import PersistenceSettings
    from harness.persistence.revisions import baseline_inventory,HEAD
    if PersistenceSettings.parse(config.persistence).mode!='sqlite':raise ValueError('Explicit SQLite target configuration required')
    source=Path(source).resolve()
    raw=(source/'manifest.json').read_bytes();manifest=json.loads(raw)
    expected={'version','kind','databases','workspace_definitions','objects','storage_locations','working_files',
              'native_credentials_included','encryption_keys_included','ephemeral_login_state_included'}
    if set(manifest)!=expected or manifest['version']!=4 or manifest['kind']!='sqlite_product':raise ValueError('Invalid complete SQLite archive')
    if any(manifest[key] is not False for key in ('native_credentials_included','encryption_keys_included','ephemeral_login_state_included')):
        raise ValueError('Product archives must exclude credentials and ephemeral authentication')
    workspaces,plan,records=_workspace_restore_plan(config,source,manifest['workspace_definitions'])
    roots=_local_state_roots(config,workspaces,plan,connector_registry=connector_registry)
    logical=set(baseline_inventory()['schemas'])|set(baseline_inventory()['aliases'])
    entries=[];seen=set();primary=None;needs_migration=False
    for item in manifest['databases']:
        if set(item)!={'scope','logical_name','archive','sha256','bytes'} or item['scope'] not in roots or item['logical_name'] not in logical:
            raise ValueError('Invalid SQLite authority inventory')
        relative=Path(item['archive'])
        if relative.is_absolute() or '..' in relative.parts or len(relative.parts)!=2 or relative.parts[0]!='databases':raise ValueError('SQLite archive scope mismatch')
        archived=source/relative
        if _file_hash(archived)!=(item['sha256'],item['bytes']):raise ValueError('SQLite archive integrity mismatch')
        target=roots[item['scope']]/item['logical_name']
        if target in seen or target.exists() or target.is_symlink():raise ValueError('Restore target authorities must be absent; existing data is never overwritten')
        if item['scope']=='product':
            if item['logical_name']!='product.sqlite3' or primary is not None:raise ValueError('Product authority identity mismatch')
            primary=target
        seen.add(target)
        with closing(sqlite3.connect(archived.as_uri()+'?mode=ro',uri=True)) as db, db:
            tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            revision=db.execute('SELECT version_num FROM alembic_version').fetchone()[0] if 'alembic_version' in tables else None
            if revision not in (None,'0001_state_baseline','0002_state_contracts','0003_product_industrialization','0004_catalog_maintenance','0005_conversation_artifacts','0006_module_synergy','0007_knowledge_retention',HEAD):raise ValueError('Unknown SQLite state revision')
            needs_migration |= revision!=HEAD
            if 'harness_schema_contracts' in tables:
                if config.persistence is not None:
                    scope=config.tenant_id if item['scope']=='product' else config.tenant_id+'/'+item['scope'].split(':',1)[1]
                    expected_settings=config.persistence.scoped(scope)
                else:expected_settings=PersistenceSettings()
                contract=db.execute('SELECT namespace_hash,logical_name FROM harness_schema_contracts WHERE id=1').fetchone()
                if contract!=(hashlib.sha256(expected_settings.namespace.encode()).hexdigest(),item['logical_name']):
                    raise ValueError('SQLite target namespace differs; preserve its declared identity or use explicit migration')
        entries.append((archived,target,item['scope']=='product'))
    if primary is None or {item['scope'] for item in manifest['databases']}!=set(roots):raise ValueError('Incomplete SQLite authority inventory')
    _validate_objects(source,manifest['objects'])
    _restore_private_files(config,source,manifest,workspaces,validate_only=True)
    created=[]
    with _restore_gate(config,hashlib.sha256(raw).hexdigest()):
        try:
            _restore_workspace_definitions(config,source,plan)
            _restore_private_files(config,source,manifest,workspaces)
            _restore_objects(config,source,manifest['objects'],object_backend)
            for archived,target,is_product in entries:
                _copy_exclusive(archived,target);created.append(target)
                _reconcile_local_authority(target,product=is_product,archive_sha256=hashlib.sha256(raw).hexdigest())
            with closing(sqlite3.connect(primary)) as db, db:
                db.row_factory=sqlite3.Row
                restored={row['id']:dict(row) for row in db.execute('SELECT id,label,status,template_id,sources,connections,owner_id,revision FROM authz_workspaces')} if records else {}
                if restored!=records:raise ValueError('Restored workspace definitions do not match archive')
        except BaseException:
            for path in created:
                for suffix in ('','-wal','-shm'):Path(str(path)+suffix).unlink(missing_ok=True)
            raise
    return {'status':'restored','kind':'sqlite_product','databases':len(entries),'objects':len(manifest['objects']),
            'working_files':len(manifest['working_files']),'managed_workspaces':len(plan),'requires_explicit_migration':needs_migration,
            'requires_explicit_readmission':True,'native_credentials_restored':False,'encryption_keys_restored':False}


def backup_namespaces(settings,logical_names,destination,*,binary_dir=None,quiescent=False):
    import psycopg2
    from psycopg2 import sql
    if not quiescent:raise ValueError('Stop state writers and explicitly confirm quiescence')
    if settings.mode!='postgres' or not logical_names or len(set(logical_names))!=len(logical_names):
        raise ValueError('An explicit unique PostgreSQL state inventory is required')
    directory=Path(destination)
    directory.mkdir(mode=0o700,parents=True,exist_ok=False)
    archive=directory/'state.dump'
    schemas=[settings.database(name).schema for name in logical_names]
    environment,dsn=_environment(settings)
    expected=hashlib.sha256(settings.namespace.encode()).hexdigest()
    with closing(psycopg2.connect(dsn)) as db,db.cursor() as cursor:
        for logical,schema in zip(logical_names,schemas):
            cursor.execute(sql.SQL('SELECT namespace_hash,logical_name FROM {}.harness_state_migrations').format(sql.Identifier(schema)))
            if cursor.fetchall()!=[(expected,logical)]:raise ValueError('Archive scope does not match its declared authority')
    command=[_binary('pg_dump',binary_dir),'--format=custom','--no-owner','--no-privileges','--file',str(archive)]
    for schema in schemas:command.extend(['--schema',schema])
    process=subprocess.run(command,env=environment,capture_output=True,timeout=300)
    if process.returncode:raise RuntimeError('PostgreSQL state archive failed; no backup was declared successful')
    archive.chmod(0o600)
    manifest={'version':1,'namespace_hash':expected,'logical_names':list(logical_names),'schemas':schemas,
              'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'archive':'state.dump',
              'object_bytes_included':False,'native_credentials_included':False}
    (directory/'manifest.json').write_text(json.dumps(manifest,sort_keys=True,indent=2)+'\n')
    (directory/'manifest.json').chmod(0o600)
    return manifest


def restore_namespaces(settings,source,*,binary_dir=None):
    import psycopg2
    directory=Path(source)
    manifest=json.loads((directory/'manifest.json').read_text())
    allowed={'version','namespace_hash','logical_names','schemas','sha256','archive','object_bytes_included','native_credentials_included'}
    if set(manifest)!=allowed or manifest['version']!=1 or manifest['archive']!='state.dump':raise ValueError('Invalid state archive manifest')
    expected=hashlib.sha256(settings.namespace.encode()).hexdigest()
    schemas=[settings.database(name).schema for name in manifest['logical_names']]
    archive=directory/'state.dump'
    if (manifest['namespace_hash']!=expected or manifest['schemas']!=schemas
            or hashlib.sha256(archive.read_bytes()).hexdigest()!=manifest['sha256']):raise ValueError('State archive scope or integrity mismatch')
    environment,dsn=_environment(settings)
    with closing(psycopg2.connect(dsn)) as db,db.cursor() as cursor:
        cursor.execute('SELECT nspname FROM pg_namespace WHERE nspname=ANY(%s)',(schemas,))
        if cursor.fetchone():raise ValueError('Restore target namespaces must be absent; existing state is never overwritten')
    # --single-transaction rolls the entire archive back on failure. The DB
    # name is a non-secret literal; libpq obtains all credentials from env.
    database=environment.get('PGDATABASE','postgres')
    if '=' in database or '://' in database:raise ValueError('Archive database name must be a plain identifier')
    command=[_binary('pg_restore',binary_dir),'--single-transaction','--exit-on-error','--no-owner','--no-privileges',
             '--dbname',database,str(archive)]
    process=subprocess.run(command,env=environment,capture_output=True,timeout=300)
    if process.returncode:raise RuntimeError('PostgreSQL restore failed and its transaction was rolled back')
    return {'status':'restored','schemas':len(schemas),'requires_explicit_readmission':True,
            'object_bytes_restored':False,'native_credentials_restored':False}
