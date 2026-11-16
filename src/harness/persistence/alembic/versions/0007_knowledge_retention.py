"""Authorize private capitalization receipts without creating knowledge."""
from alembic import context

revision = '0007_knowledge_retention'
down_revision = '0006_module_synergy'
branch_labels = None
depends_on = None


def upgrade():
    from harness.persistence.alembic.retention_0007 import upgrade as migrate
    migrate(context.config.attributes['adapter'])


def downgrade():
    raise RuntimeError('Capitalization receipts require a verified forward migration')
