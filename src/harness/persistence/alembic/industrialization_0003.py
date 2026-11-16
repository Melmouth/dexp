"""Frozen 0003 execution; schema, policies and fence are migration-owned.

No runtime service or compatibility compiler participates in replaying this
revision. Namespace and application-role identifiers are validated deployment
bindings; every executable schema/policy statement is stored in the snapshot.
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
import re
from types import MappingProxyType


REVISION = '0003_product_industrialization'
_ROOT = Path(__file__).parent
_FILES = ('industrialization_0003.json', 'fence_0003.py', 'policies_0003.py', 'industrialization_0003.py')


def _signature():
    return tuple((name, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        for name in _FILES for stat in [(_ROOT / name).stat()])


def _immutable(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _immutable(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_immutable(item) for item in value)
    return value


@lru_cache(maxsize=16)
def _validated(signature):
    raw = (_ROOT / 'industrialization_0003.json').read_bytes()
    value = json.loads(raw)
    if (value.get('schema_version') != 1 or value.get('revision') != REVISION
            or value.get('row_data_included') is not False or value.get('runtime_service_imports') is not False
            or set(value.get('migration_owned_sources', {})) != set(_FILES) - {'industrialization_0003.json'}):
        raise ValueError('Invalid frozen 0003 migration')
    for name, expected in value['migration_owned_sources'].items():
        if hashlib.sha256((_ROOT / name).read_bytes()).hexdigest() != expected:
            raise ValueError('Frozen 0003 migration source differs from its reviewed snapshot')
    if _signature() != signature:
        raise ValueError('Frozen migration files changed during admission')
    return _immutable(value), hashlib.sha256(raw).hexdigest()


def snapshot():
    return _validated(_signature())[0]


def contract_extension(target):
    # Every authority receives the obsolete-writer fence, also those which do
    # not acquire new business tables in this revision.
    return _validated(_signature())[1]


def _authority(adapter, value):
    from harness.persistence.revisions import baseline_for
    canonical, _objects = baseline_for(adapter.target.logical_name)
    if canonical == 'catalog.sqlite3':
        canonical = 'data/catalog.sqlite3'
    return value['authorities'].get(canonical)


def _expand(statement, adapter):
    schema = adapter.target.schema
    role = adapter.target.settings.application_role
    if not isinstance(schema, str) or not re.fullmatch(r'h_[a-f0-9]{40}', schema):
        raise ValueError('Invalid state namespace binding')
    if '__HARNESS_APPLICATION_ROLE__' in statement:
        if role is None:
            return None
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,62}', role):
            raise ValueError('Invalid application role binding')
        statement = statement.replace('__HARNESS_APPLICATION_ROLE__', role)
    return statement.replace('__HARNESS_SCHEMA__', schema)


def _namespace_policies(cursor, adapter, tables):
    schema, role = adapter.target.schema, adapter.target.settings.application_role
    # This fixed revision-specific policy is independent of future adapters.
    for table in tables:
        if not re.fullmatch(r'[a-z_][a-z0-9_]*', table):
            raise ValueError('Invalid frozen table identifier')
        qualified = '"' + schema + '"."' + table + '"'
        cursor.execute(f'ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY')
        cursor.execute(f'ALTER TABLE {qualified} FORCE ROW LEVEL SECURITY')
        cursor.execute(f'DROP POLICY IF EXISTS harness_namespace ON {qualified}')
        cursor.execute(f'''CREATE POLICY harness_namespace ON {qualified}
            USING(current_setting('harness.namespace',true)='{schema}')
            WITH CHECK(current_setting('harness.namespace',true)='{schema}')''')
        if role:
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,62}', role):
                raise ValueError('Invalid application role binding')
            cursor.execute(f'GRANT SELECT,INSERT,UPDATE,DELETE ON {qualified} TO "{role}"')
    if role:
        cursor.execute(f'GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA "{schema}" TO "{role}"')


def install_product_policies(adapter):
    value = snapshot()['authorities']['product.sqlite3']
    with adapter._raw.cursor() as cursor:
        for statement in value['postgres_policies']:
            bound = _expand(statement, adapter)
            if bound:
                cursor.execute(bound)


def upgrade(adapter):
    from harness.persistence.connection import migration_context
    from harness.persistence.revisions import contract_for
    from .fence_0003 import install as install_fence
    value = snapshot()
    authority = _authority(adapter, value)
    guard = getattr(adapter, 'schema_guard', None)
    if hasattr(adapter, 'schema_guard'):
        adapter.schema_guard = None
    try:
        with migration_context():
            if authority:
                if getattr(adapter, 'is_postgres', False):
                    with adapter._raw.cursor() as cursor:
                        for statement in authority['postgres']:
                            cursor.execute(_expand(statement, adapter))
                        _namespace_policies(cursor, adapter, authority['tables'])
                        for statement in authority['postgres_policies']:
                            bound = _expand(statement, adapter)
                            if bound:
                                cursor.execute(bound)
                    adapter._primary.clear()
                    adapter._generated.clear()
                else:
                    for statement in authority['sqlite']:
                        adapter.core.exec_driver_sql(statement)
            install_fence(adapter)
            values = contract_for(adapter.target)
            if getattr(adapter, 'is_postgres', False):
                with adapter._raw.cursor() as cursor:
                    cursor.execute('UPDATE harness_schema_contracts SET baseline_sha256=%s,revision=%s WHERE id=1',
                                   (values[2], REVISION))
            else:
                adapter.core.exec_driver_sql('UPDATE harness_schema_contracts SET baseline_sha256=?,revision=? WHERE id=1',
                                            (values[2], REVISION))
    finally:
        if hasattr(adapter, 'schema_guard'):
            adapter.schema_guard = guard
