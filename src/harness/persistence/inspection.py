"""Logical authority inspection, independent from backend filesystem locations."""
from contextlib import closing
import hashlib

from . import connect


def namespace_is_empty(settings):
    """Conservative adoption gate; local directories cannot prove a PG empty."""
    from psycopg2 import sql
    expected=hashlib.sha256(settings.namespace.encode()).hexdigest()
    from .revisions import INFRASTRUCTURE
    metadata=set(INFRASTRUCTURE)|{'meta','graph_meta','relation_meta','registry_meta',
              'model_pricing','model_alias','model_rse','carbon_intensity','abbreviations'}
    # The canonical runtime schema exists after the explicit migration. Its
    # connection supplies the restricted application role, never operator creds.
    with closing(connect(settings.database('runtime.db'))) as db:
        with db._raw.cursor() as cursor:
            cursor.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'h_%' AND has_schema_privilege(current_user,oid,'USAGE')")
            schemas=[row[0] for row in cursor.fetchall()]
            for schema in schemas:
                cursor.execute("SELECT set_config('harness.namespace',%s,false)",(schema,))
                cursor.execute('SELECT to_regclass(%s)',(schema+'.harness_state_migrations',))
                if not cursor.fetchone()[0]:continue
                cursor.execute(sql.SQL('SELECT namespace_hash FROM {}.harness_state_migrations LIMIT 1').format(sql.Identifier(schema)))
                row=cursor.fetchone()
                if not row or row[0]!=expected:continue
                cursor.execute("SELECT relname FROM pg_class WHERE relnamespace=%s::regnamespace AND relkind='r'",(schema,))
                tables=[row[0] for row in cursor.fetchall() if row[0] not in metadata]
                # The application connection must select each logical scope
                # before its forced namespace policy permits visibility.
                cursor.execute("SELECT set_config('harness.namespace',%s,false)",(schema,))
                for table in tables:
                    cursor.execute(sql.SQL('SELECT 1 FROM {}.{} LIMIT 1').format(sql.Identifier(schema),sql.Identifier(table)))
                    if cursor.fetchone():return False
    return True
