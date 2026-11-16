"""Explicit state administration; importing this module never connects."""
import argparse
import json
from pathlib import Path


def main(argv=None):
    parser=argparse.ArgumentParser(prog='python -m harness.persistence')
    sub=parser.add_subparsers(dest='operation',required=True)
    workspace=sub.add_parser('migrate-workspace');workspace.add_argument('--config',type=Path,required=True)
    product=sub.add_parser('migrate-product');product.add_argument('--config',type=Path,required=True)
    local=sub.add_parser('migrate-local')
    local.add_argument('--source',type=Path,required=True)
    local.add_argument('--logical-name',required=True)
    for operation in ('import-sqlite','backup','restore'):
        command=sub.add_parser(operation)
        command.add_argument('--settings',type=Path,required=True,help='JSON containing environment references only')
        command.add_argument('--source',type=Path,required=operation!='backup')
        if operation=='import-sqlite':command.add_argument('--logical-name',required=True)
        if operation=='backup':
            command.add_argument('--quiescent',action='store_true',required=True)
            command.add_argument('--logical-name',action='append',required=True)
            command.add_argument('--destination',type=Path,required=True)
        if operation in ('backup','restore'):command.add_argument('--binary-dir',type=Path)
    args=parser.parse_args(argv)
    from .migrations import migrate_workspace,migrate_product,migrate_local,import_sqlite
    if args.operation=='migrate-workspace':
        from harness.config import Config
        result=migrate_workspace(Config.load(args.config))
    elif args.operation=='migrate-product':
        from harness.product.config import ProductConfig
        result=migrate_product(ProductConfig.load(args.config))
    elif args.operation=='migrate-local':
        result=migrate_local(args.source,args.logical_name)
    else:
        from . import PersistenceSettings
        settings=PersistenceSettings.parse(json.loads(args.settings.read_text()))
        if args.operation=='import-sqlite':result=import_sqlite(args.source,settings.database(args.logical_name))
        else:
            from .backup import backup_namespaces,restore_namespaces
            result=(backup_namespaces(settings,args.logical_name,args.destination,binary_dir=args.binary_dir,quiescent=args.quiescent)
                    if args.operation=='backup' else restore_namespaces(settings,args.source,binary_dir=args.binary_dir))
    print(json.dumps(result,sort_keys=True,ensure_ascii=False))


if __name__=='__main__':main()
