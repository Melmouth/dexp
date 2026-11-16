"""Alembic uses the explicitly admitted SQLAlchemy transaction supplied by IT."""
from alembic import context


configuration = context.config
connection = configuration.attributes['connection']
adapter = configuration.attributes['adapter']
target = adapter.target
postgres = getattr(adapter, 'is_postgres', False)
context.configure(connection=connection, version_table='alembic_version',
                  version_table_schema=target.schema if postgres else None,
                  compare_type=True, render_as_batch=not postgres, transactional_ddl=True)
with context.begin_transaction():
    context.run_migrations()
