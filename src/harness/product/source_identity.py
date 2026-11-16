"""Resolve source namespace identity locally without probing or retaining secrets."""
from __future__ import annotations

import os
from pathlib import Path

from .store import ProductError


def identities(sources,workspace_root,declared=None, *, connector_registry=None):
    declared=declared or {}
    result={}
    for name,settings in sources.items():
        driver=settings['driver']
        base={'driver':driver,'schema':settings.get('schema',''),'schema_sources':settings.get('schema_sources',{})}
        if 'schemas' in settings:
            base['schemas']=settings['schemas'] if isinstance(settings['schemas'],str) else sorted(settings['schemas'])
        if settings.get('temporal_timezone') is not None:
            base['temporal_timezone']=settings['temporal_timezone']
        if driver=='postgres':
            try:
                from psycopg2.extensions import parse_dsn
                value=os.environ.get(settings['location'])
                if not value:
                    raise ValueError('Missing source declaration')
                parsed=parse_dsn(value)
                # Service files and nested DSNs need an independently reviewed
                # resolver; never hash the opaque string (it contains passwords).
                if parsed.get('service') or os.environ.get('PGSERVICE'):
                    raise ValueError('Opaque libpq service')
                host=parsed.get('host') or os.environ.get('PGHOST')
                hostaddr=parsed.get('hostaddr') or os.environ.get('PGHOSTADDR')
                database=parsed.get('dbname') or os.environ.get('PGDATABASE')
                user=parsed.get('user') or os.environ.get('PGUSER')
                if not (host or hostaddr) or not database or not user or '://' in database or '=' in database:
                    raise ValueError('Ambiguous endpoint or principal')
                port=parsed.get('port') or os.environ.get('PGPORT') or '5432'
                base.update(host=host.lower() if host else None,hostaddr=hostaddr,port=port,
                            database=database,user=user,
                            target_session_attrs=parsed.get('target_session_attrs') or os.environ.get('PGTARGETSESSIONATTRS'))
            except Exception:
                raise ProductError('source_identity_unavailable',
                    'La cible et le rôle de cette source doivent être déclarés sans ambiguïté avant réutilisation des connaissances.',503) from None
        elif driver in {'sqlite','snapshot','dbt'}:
            locations={}
            for field in ('location','run_results'):
                if settings.get(field):
                    location=Path(settings[field])
                    locations[field]=str((location if location.is_absolute() else Path(workspace_root)/location).resolve())
            base.update(paths=locations,mappings=settings.get('mappings',[]))
        elif name in declared:
            base['operator_namespace']=declared[name]
        elif connector_registry is not None:
            from harness.connectors.identity import source_identity, ConnectorIdentityError
            try:
                connector = connector_registry.create(name, settings, Path(workspace_root))
                base['connector_identity'] = source_identity(connector)
            except ConnectorIdentityError as error:
                raise ProductError(error.code,
                    'L’identité publique du connecteur doit être déclarée avant adoption de son état.',503) from None
        else:
            raise ProductError('source_namespace_required',
                'Un espace de noms stable doit être déclaré pour ce connecteur avant adoption de son état.',503)
        if name in declared:
            base['operator_namespace']=declared[name]
        result[name]=base
    return result
