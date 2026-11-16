"""Bind a relational authority to its reviewed baseline and actor policies."""
from alembic import context

revision = '0002_state_contracts'
down_revision = '0001_state_baseline'
branch_labels = None
depends_on = None


def upgrade():
    adapter = context.config.attributes['adapter']
    if getattr(adapter, 'is_postgres', False):
        from harness.persistence.revisions import install_contract
    else:
        from harness.persistence.sqlite_revisions import install_contract
    install_contract(adapter)


def downgrade():
    raise RuntimeError('Removing state admission and actor policies requires a reviewed backup restore')
