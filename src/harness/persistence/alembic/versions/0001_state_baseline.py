"""Create or explicitly adopt the retained 0.6.1 relational authorities."""
from alembic import context

revision = '0001_state_baseline'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    adapter = context.config.attributes['adapter']
    if getattr(adapter, 'is_postgres', False):
        from harness.persistence.revisions import create_baseline
    else:
        from harness.persistence.sqlite_revisions import create_baseline
    create_baseline(adapter)


def downgrade():
    # A rollback of deployed application code can use the preserved tables.
    # Dropping business state is not an acceptable schema downgrade.
    raise RuntimeError('State baseline downgrade would destroy retained data; restore a verified backup instead')
