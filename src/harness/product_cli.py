"""Operator entry point for the remote product; no implicit source/model access."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def main(argv=None, *, connector_registry=None) -> int:
    parser = argparse.ArgumentParser(prog='harness-product', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    from harness.product.identity_operator import add_arguments as identity_arguments, COMMANDS as IDENTITY_COMMANDS
    identity_arguments(commands)
    commands.add_parser('manifest', help='Read canonical versions and release limitations')
    serve = commands.add_parser('serve', help='Start product services using explicit operator configuration')
    serve.add_argument('--config', type=Path, required=True)
    doctor = commands.add_parser('doctor', help='Validate local configuration without network calls')
    doctor.add_argument('--config', type=Path, required=True)
    from harness.product.connector_templates import add_arguments as workspace_arguments
    workspace_arguments(commands.add_parser('prepare-workspace',
        help='Prepare a NEW workspace using existing sources; no collection, service, secret or model access'))
    gateway=commands.add_parser('prepare-gateway',help='Prepare a separate local LiteLLM gateway from declared models; no upstream credential or inference')
    gateway.add_argument('--providers',type=Path,required=True)
    gateway.add_argument('--connection-id',required=True)
    gateway.add_argument('--python',type=Path,required=True,help='Python of the separately installed pinned LiteLLM environment')
    gateway.add_argument('--output',type=Path,required=True)
    gateway.add_argument('--upstream-key-file',type=Path,required=True)
    gateway.add_argument('--master-key-file',type=Path)
    for name in ('serve-gateway','discover-gateway-models'):
        command=commands.add_parser(name,help='Explicit gateway operation; upstream credentials stay in its isolated process')
        command.add_argument('--config',type=Path,required=True)
    migration=commands.add_parser('migrate-state',help='Explicitly install PostgreSQL product/workspace schemas; no source or model access')
    migration.add_argument('--config',type=Path,required=True)
    repair = commands.add_parser('repair-knowledge-audiences',
        help='Preview explicit certified KM audience repairs; apply only with stopped writers and a new backup')
    repair.add_argument('--config', type=Path, required=True)
    repair.add_argument('--workspace-id', required=True)
    repair.add_argument('--actor-user-id', required=True, help='Existing human with knowledge review and policy permissions')
    repair.add_argument('--plan', type=Path, required=True, help='Exact IDs, version/state revisions and explicit consultation/exploitation policy')
    repair.add_argument('--apply', action='store_true', help='Apply the reviewed plan; otherwise only inspect it')
    repair.add_argument('--quiescent', action='store_true', help='Confirm every state writer is stopped')
    repair.add_argument('--backup-output', type=Path, help='New complete backup directory; required before a mutation')
    repair.add_argument('--idempotency-key', default='', help='Stable key for exact resumable policy commands')
    repair.add_argument('--binary-dir', type=Path, help='PostgreSQL client executable directory for the backup')
    for name in ('knowledge-inventory','migrate-knowledge'):
        command=commands.add_parser(name,help='Inspect or explicitly adopt retained knowledge without contacting sources or models')
        command.add_argument('--config',type=Path,required=True)
        command.add_argument('--workspace-id',required=True)
        command.add_argument('--operator-id',required=True)
        command.add_argument('--include-observed-relations',action='store_true',
            help='Explicitly retain technical relation observations as historical items requiring review; never accepted')
        if name=='migrate-knowledge':
            command.add_argument('--quiescent',action='store_true',required=True)
            command.add_argument('--idempotency-key',required=True)
            command.add_argument('--identity-map',type=Path)
            command.add_argument('--source-map',type=Path)
            command.add_argument('--acceptance-receipts',type=Path)
    reset=commands.add_parser('reset-knowledge',help='Offline operator purge of one workspace KM with mandatory new backup; preserve sources and conversations')
    reset.add_argument('--config',type=Path,required=True)
    reset.add_argument('--workspace-id',required=True)
    reset.add_argument('--operator-id',required=True)
    reset.add_argument('--idempotency-key',required=True)
    reset.add_argument('--backup-output',type=Path,required=True)
    reset.add_argument('--legacy-database',type=Path,action='append',default=[],
        help='Explicitly adopt one additional KM database path relative to the workspace state; archives and secrets forbidden')
    reset.add_argument('--quiescent',action='store_true',required=True)
    reset.add_argument('--confirm-reset-knowledge',action='store_true',required=True)
    reset.add_argument('--retire-conversations',action='store_true',
        help='Also remove this workspace’s conversations from the active product while retaining their audit history')
    reset_preview=commands.add_parser('preview-reset',help='Inspect the local conversation and KM reset scope')
    reset_preview.add_argument('--config',type=Path,required=True)
    reset_preview.add_argument('--workspace-id',required=True)
    recovery=commands.add_parser('recover-knowledge-reset',help='Verify the complete rollback of a failed SQLite reset before releasing its maintenance marker')
    recovery.add_argument('--config',type=Path,required=True)
    recovery.add_argument('--workspace-id',required=True)
    recovery.add_argument('--operator-id',required=True)
    recovery_identity=recovery.add_mutually_exclusive_group(required=True)
    recovery_identity.add_argument('--idempotency-key')
    recovery_identity.add_argument('--journal-id',help='Exact SHA-256 receipt name retained in the maintenance marker when the original key is unavailable')
    recovery.add_argument('--quiescent',action='store_true',required=True)
    recovery.add_argument('--confirm-verified-rollback',action='store_true',required=True)
    recovery.add_argument('--reviewed-backup-manifest-sha256',help='Explicit operator attestation for a historical unpinned receipt only')
    recovery.add_argument('--reviewed-extra-manifest-sha256',help='Explicit operator attestation for a historical unpinned receipt only')
    importing=commands.add_parser('import-state',help='Import a quiescent SQLite authority into an explicitly migrated empty PostgreSQL authority')
    importing.add_argument('--config',type=Path,required=True)
    importing.add_argument('--source',type=Path,required=True)
    importing.add_argument('--workspace-id')
    importing.add_argument('--logical-database',required=True)
    importing.add_argument('--quiescent',action='store_true',required=True)
    importing.add_argument('--identity-map',type=Path,help='Explicit injective historical identity mapping as a JSON object')
    importing.add_argument('--dry-run',action='store_true',help='Preview mapping and integrity without changing the target')
    pg_restore=commands.add_parser('restore-state',help='Restore PostgreSQL and private objects to absent target namespaces; never overwrite active state')
    pg_restore.add_argument('--config',type=Path,required=True)
    pg_restore.add_argument('--backup',type=Path,required=True)
    pg_restore.add_argument('--binary-dir',type=Path)
    policy=commands.add_parser('apply-workspace-policy',help='Apply an explicit versioned workspace configuration with compare-and-swap')
    policy.add_argument('--config',type=Path,required=True)
    policy.add_argument('--workspace-id',required=True)
    policy.add_argument('--actor-user-id',required=True)
    policy.add_argument('--expected-revision',type=int,required=True)
    connections=commands.add_parser('apply-provider-connections',help='Explicitly replace API connection metadata from the operator configuration with compare-and-swap')
    connections.add_argument('--config',type=Path,required=True)
    connections.add_argument('--expected-revision',type=int,required=True)
    connections.add_argument('--operator-id',required=True)
    adoption=commands.add_parser('adopt-workspace-state',help='Explicitly admit a reviewed historical namespace without changing its source data')
    adoption.add_argument('--config',type=Path,required=True)
    adoption.add_argument('--workspace-id',required=True)
    adoption.add_argument('--operator-id',required=True)
    adoption.add_argument('--review-reference',required=True)
    adoption.add_argument('--expected-previous-scope')
    adoption.add_argument('--confirm-reviewed-state',action='store_true',required=True)
    cleanup=commands.add_parser('clear-native-quarantine',help='Release an account only after the operator has stopped its orphaned SDK processes on the owning host')
    cleanup.add_argument('--config',type=Path,required=True)
    cleanup.add_argument('--account-scope',required=True)
    cleanup.add_argument('--operator-id',required=True)
    cleanup.add_argument('--confirm-host-cleanup',action='store_true',required=True)
    prepare = commands.add_parser('prepare-provider', help='Prepare a DISABLED native profile from a local binary; no login or inference')
    prepare.add_argument('--provider', choices=('codex', 'claude'), required=True)
    prepare.add_argument('--executable', required=True)
    prepare.add_argument('--model', required=True)
    prepare.add_argument('--output', type=Path, required=True)
    prepare.add_argument('--expected-sha256')
    prepare.add_argument('--native-workspace-id')
    initialize = commands.add_parser('initialize-catalog', help='Explicit operator metadata bootstrap; server must be stopped')
    initialize.add_argument('--config', type=Path, required=True)
    initialize.add_argument('--workspace-id', required=True)
    initialize.add_argument('--confirm-source-access', action='store_true', required=True)
    initialize.add_argument('--idempotency-key')
    for name in ('verify', 'activate'):
        command = commands.add_parser(name, help='Verify publisher signature and managed product files')
        command.add_argument('--bundle', type=Path, required=True)
        command.add_argument('--public-key', type=Path)
        command.add_argument('--qualification', action='store_true', help='Explicitly allow unsigned engineering artifacts')
        if name == 'activate':
            command.add_argument('--prefix', type=Path, required=True)
            command.add_argument('--state-schema', type=int, default=1)
    backup = commands.add_parser('backup', help='Back up quiescent local or PostgreSQL product state; exclude native credentials')
    state_source = backup.add_mutually_exclusive_group(required=True)
    state_source.add_argument('--state', type=Path, help='One explicit state root')
    state_source.add_argument('--config', type=Path, help='Include product AND every configured workspace state root')
    backup.add_argument('--output', type=Path, required=True)
    backup.add_argument('--quiescent', action='store_true', help='Operator confirms all state writers are stopped')
    backup.add_argument('--binary-dir',type=Path,help='Explicit PostgreSQL client executable directory')
    restore = commands.add_parser('restore', help='Restore to a NEW inspection directory, never overwrite active state')
    restore.add_argument('--backup', type=Path, required=True)
    restore.add_argument('--target', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        from harness.product_release import (
            activate_bundle, backup_config_state, backup_state, product_manifest, restore_state, verify_bundle,
        )
        if args.command in IDENTITY_COMMANDS:
            from harness.product.identity_operator import execute
            result=execute(args)
        elif args.command == 'manifest':
            result = product_manifest()
        elif args.command == 'prepare-workspace':
            from harness.product.connector_templates import prepare_from_arguments
            result = prepare_from_arguments(args)
        elif args.command=='prepare-gateway':
            from harness.product.gateway import prepare_gateway
            result=prepare_gateway(args.providers,args.connection_id,python=args.python,output=args.output,
                upstream_key_file=args.upstream_key_file,master_key_file=args.master_key_file)
        elif args.command=='serve-gateway':
            from harness.product.gateway import launch_gateway
            launch_gateway(args.config)
            return 0
        elif args.command=='discover-gateway-models':
            from harness.product.gateway import discover_gateway_models
            result=discover_gateway_models(args.config)
        elif args.command == 'repair-knowledge-audiences':
            from harness.product.knowledge_repair import read_plan, repair_audiences
            result = repair_audiences(args.config, args.workspace_id, actor_id=args.actor_user_id,
                plan=read_plan(args.plan), apply=args.apply, quiescent=args.quiescent,
                backup_output=args.backup_output, idempotency_key=args.idempotency_key,
                binary_dir=args.binary_dir, connector_registry=connector_registry)
        elif args.command in ('knowledge-inventory','migrate-knowledge'):
            from harness.product.knowledge_operator import migrate_knowledge
            options={'operator_id':args.operator_id,'inventory_only':args.command=='knowledge-inventory',
                     'include_observed_relations':args.include_observed_relations}
            if args.command=='migrate-knowledge':
                options.update(quiescent=args.quiescent,idempotency_key=args.idempotency_key)
                for argument,key in (('identity_map','actor_map'),('source_map','source_map'),('acceptance_receipts','receipts')):
                    path=getattr(args,argument)
                    if path:
                        if path.is_symlink() or path.stat().st_size>4_000_000:raise ValueError('Invalid operator mapping file')
                        value=json.loads(path.read_text())
                        if not isinstance(value,dict):raise ValueError('An operator mapping must be a JSON object')
                        options[key]=value
            result=migrate_knowledge(args.config,args.workspace_id,connector_registry=connector_registry,**options)
        elif args.command == 'reset-knowledge':
            from harness.product.knowledge_reset import reset_knowledge
            result=reset_knowledge(args.config,args.workspace_id,operator_id=args.operator_id,
                idempotency_key=args.idempotency_key,backup_output=args.backup_output,
                quiescent=args.quiescent,confirm_reset_knowledge=args.confirm_reset_knowledge,
                legacy_databases=args.legacy_database,reset_conversations=args.retire_conversations,
                connector_registry=connector_registry)
        elif args.command == 'preview-reset':
            from harness.product.knowledge_reset import preview_reset
            result=preview_reset(args.config,args.workspace_id,connector_registry=connector_registry)
        elif args.command == 'recover-knowledge-reset':
            from harness.product.knowledge_reset_recovery import recover_reset
            result=recover_reset(args.config,args.workspace_id,idempotency_key=args.idempotency_key,
                journal_id=args.journal_id,
                operator_id=args.operator_id,quiescent=args.quiescent,
                confirm_verified_rollback=args.confirm_verified_rollback,connector_registry=connector_registry,
                reviewed_backup_manifest_sha256=args.reviewed_backup_manifest_sha256,
                reviewed_extra_manifest_sha256=args.reviewed_extra_manifest_sha256)
        elif args.command == 'migrate-state':
            from harness.product.config import ProductConfig
            from harness.persistence.migrations import migrate_product
            result=migrate_product(ProductConfig.load(args.config),connector_registry=connector_registry)
        elif args.command == 'import-state':
            from harness.product.config import ProductConfig
            from harness.persistence.migrations import import_sqlite
            config=ProductConfig.load(args.config)
            settings=config.persistence
            if settings is None or settings.mode!='postgres':
                raise ValueError('Explicit PostgreSQL target configuration is required')
            if args.workspace_id:
                if config.workspace(args.workspace_id) is None:
                    raise ValueError('Unknown import workspace')
                settings=settings.scoped(config.tenant_id+'/'+args.workspace_id)
            else:
                settings=settings.scoped(config.tenant_id)
            if (Path(args.logical_database).is_absolute() or '..' in Path(args.logical_database).parts
                    or args.logical_database.startswith('.')):
                raise ValueError('Logical database must be a scope-relative known state name')
            identity_map=json.loads(args.identity_map.read_text()) if args.identity_map else None
            target=settings.database(args.logical_database)
            objects=None
            if not args.dry_run:
                from harness.persistence.migrations import plan_sqlite_import
                preview=plan_sqlite_import(args.source,target,actor_mapping=identity_map)
                if preview['private_objects_requiring_verification']:
                    from harness.persistence.backup import _objects
                    objects=_objects(config)
            result=import_sqlite(args.source,target,actor_mapping=identity_map,
                                 dry_run=args.dry_run,object_backend=objects)
        elif args.command in {'apply-provider-connections','adopt-workspace-state','clear-native-quarantine'}:
            from harness.product.config import ProductConfig
            from harness.product.store import ProductStore
            config=ProductConfig.load(args.config)
            settings=config.persistence.scoped(config.tenant_id) if config.persistence else None
            store=ProductStore(config.state,persistence=settings)
            try:
                if args.command=='apply-provider-connections':
                    from harness.product.providers import ProviderManager
                    from dataclasses import asdict
                    if config.provider_config is None:raise ValueError('An operator provider file is required')
                    providers=ProviderManager.from_file(config.provider_config)
                    result=store.replace_provider_connections([asdict(value) for value in providers.api_connections.values()],
                        expected_revision=args.expected_revision,actor_user_id=args.operator_id)
                elif args.command=='clear-native-quarantine':
                    result=store.clear_native_account_quarantine(args.account_scope,args.operator_id,
                                                               confirm_host_cleanup=args.confirm_host_cleanup)
                else:
                    from harness.product.runtime_bridge import RuntimeBridge
                    workspace=config.workspace(args.workspace_id)
                    if workspace is None:raise ValueError('Unknown workspace')
                    bridge=RuntimeBridge(config,store,connector_registry=connector_registry)
                    base,_public,scope,_current=bridge.inspect_scope(workspace)
                    state_key=('postgres:'+config.persistence.scoped(config.tenant_id+'/'+workspace.id).namespace
                               if config.persistence and config.persistence.mode=='postgres' else str(base.state))
                    result=store.adopt_runtime_scope(workspace.id,state_key,scope,operator_id=args.operator_id,
                        review_reference=args.review_reference,expected_previous_scope=args.expected_previous_scope)
            finally:store.close()
        elif args.command == 'apply-workspace-policy':
            from harness.product.config import ProductConfig
            from harness.product.providers import ProviderManager
            from harness.product.store import ProductStore
            config=ProductConfig.load(args.config)
            workspace=config.workspace(args.workspace_id)
            if workspace is None or not workspace.managed:
                raise ValueError('Explicit managed workspace is required')
            settings=config.persistence.scoped(config.tenant_id) if config.persistence else None
            store=ProductStore(config.state,persistence=settings)
            try:
                providers=ProviderManager.from_file(config.provider_config,account_registry=store) if config.provider_config else ProviderManager()
                connections=[c.id for c in providers.api_connections.values() if workspace.id in c.workspace_ids
                             and (not c.tenant_id or c.tenant_id==config.tenant_id)]
                result=store.reconcile_workspace_configuration(workspace.id,config.tenant_id,args.actor_user_id,
                    sources=workspace.sources,connections=connections,policy_version=workspace.policy_version,
                    expected_revision=args.expected_revision)
            finally:store.close()
        elif args.command == 'prepare-provider':
            from harness.product.native_profile_cli import prepare_native_profile
            result = prepare_native_profile(provider=args.provider, executable=args.executable,
                model=args.model, output=args.output, expected_sha256=args.expected_sha256,
                native_workspace_id=args.native_workspace_id)
        elif args.command == 'initialize-catalog':
            from harness.product_admin import initialize_catalog
            result = initialize_catalog(args.config, args.workspace_id,
                confirm_source_access=args.confirm_source_access, idempotency_key=args.idempotency_key,
                connector_registry=connector_registry)
        elif args.command in {'serve', 'doctor'}:
            from harness.product.config import ProductConfig
            config = ProductConfig.load(args.config)
            if args.command == 'serve':
                from harness.product.app import create_product_app
                from harness.product.server import run_product_server
                run_product_server(create_product_app(config,connector_registry=connector_registry),host=config.host,port=config.port)
                return 0
            from harness.product.auth import OIDCAuthenticator
            if config.authentication_mode=='oidc':
                OIDCAuthenticator(config)
            from harness.product.providers import ProviderManager
            from harness.config import Config
            manager = ProviderManager.from_file(config.provider_config) if config.provider_config else ProviderManager()
            workspaces = []
            for workspace in config.workspaces:
                state = 'not_configured'
                if workspace.config_path is not None:
                    base = Config.load(workspace.config_path,connector_registry=connector_registry)
                    if (not base.compatibility or base.authorization.mode != 'required'
                            or set(base.sources) != set(workspace.sources)
                            or not set(workspace.capabilities) <= set(base.grants)):
                        raise ValueError('Workspace is not admitted by the business profile')
                    state = 'configuration_valid_not_connected'
                workspaces.append({'id': workspace.id, 'status': state})
            if config.static_root is not None and not (config.static_root / 'index.html').is_file():
                raise ValueError('Built shared frontend is missing')
            result = {'configuration': 'valid', 'network_access_performed': False,
                      'api_version': product_manifest()['api_version'],
                      'source_services_started': False, 'workspaces': workspaces,
                      'providers': manager.status().get('providers', {}),
                      'model_catalog': manager.model_catalog(None,None)}
        elif args.command == 'verify':
            value = verify_bundle(args.bundle, args.public_key, qualification=args.qualification)
            result = {'integrity': 'verified', 'version': value['version'],
                      'publisher_signature_verified': 'signature' in value,
                      'production_authorization_inferred': False}
        elif args.command == 'activate':
            result = activate_bundle(args.bundle, args.prefix, public_key=args.public_key,
                                     qualification=args.qualification, current_state_schema=args.state_schema)
        elif args.command == 'backup':
            if args.config:
                from harness.product.config import ProductConfig
                config=ProductConfig.load(args.config)
                if config.persistence and config.persistence.mode=='postgres':
                    from harness.persistence.backup import backup_product
                    result=backup_product(config,args.output,quiescent=args.quiescent,binary_dir=args.binary_dir,
                        connector_registry=connector_registry)
                else:
                    from harness.persistence.backup import backup_sqlite_product
                    result=backup_sqlite_product(config,args.output,quiescent=args.quiescent,connector_registry=connector_registry)
            else:result=backup_state(args.state,args.output,quiescent=args.quiescent)
        elif args.command == 'restore-state':
            from harness.product.config import ProductConfig
            config=ProductConfig.load(args.config)
            if config.persistence and config.persistence.mode=='postgres':
                from harness.persistence.backup import restore_product
                result=restore_product(config,args.backup,binary_dir=args.binary_dir)
            else:
                from harness.persistence.backup import restore_sqlite_product
                result=restore_sqlite_product(config,args.backup,connector_registry=connector_registry)
        else:
            result = restore_state(args.backup, args.target)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command=='migrate-knowledge' and not result.get('result',{}).get('cutover_ready',False):
            return 2
        return 0
    except Exception as exc:
        # Config/provider errors can contain endpoint credentials. Never print raw
        # configuration or an exception which may include its secret-bearing URL.
        from harness.product_release import ProductReleaseError
        detail = str(exc) if isinstance(exc, ProductReleaseError) else 'Check local configuration and operator diagnostics.'
        if args.command in ('reset-knowledge', 'repair-knowledge-audiences'):
            from harness.knowledge import KnowledgeError
            from harness.product.store import ProductError
            if isinstance(exc, (ProductError, KnowledgeError)):
                detail = exc.code + ': ' + exc.message
        print('Product operation failed (' + type(exc).__name__ + '). ' + detail,
              file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
