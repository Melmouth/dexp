"""Operator-owned quality settings, independent of SQL collection."""
from .settings import QualityRegistry

TOOLS = frozenset({'quality_set_threshold', 'quality_set_spof'})


def configure(registry: QualityRegistry, name, args):
    db = args.get('db', '')
    schema, table, column = (args.get(key, '') for key in ('schema_name', 'table_name', 'column_name'))
    if name == 'quality_set_spof':
        return registry.set_spof(db, schema, table, args['impact'], args.get('dependents', 0))
    scope, value, reason = args['scope'], args.get('value', 0), args.get('reason', '')
    if scope in {'freshness_sla', 'freshness_override'}:
        critical = float(reason) if reason else value * 2
        if scope == 'freshness_sla':
            return registry.set_freshness_sla(schema, value, critical)
        if not schema or not table:
            raise ValueError('A schema and table are required')
        return registry.set_freshness_override(db, schema, table, value, critical, reason)
    if scope == 'completeness':
        if not schema or not table or not column:
            raise ValueError('A schema, table and column are required')
        from harness.data.sources import identifier
        for name in (schema, table, column):
            identifier(name)
        return registry.set_completeness_threshold(db, schema, table, column, value)
    if scope == 'freshness_schema_default':
        if not schema or not reason:
            raise ValueError('A schema and configured frequency are required')
        return registry.set_freshness_schema_default(db, schema, reason)
    raise ValueError('Unsupported quality setting')
