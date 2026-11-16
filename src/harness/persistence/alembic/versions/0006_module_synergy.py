"""Paged metadata generations and durable event consumers."""
from alembic import context
revision = '0006_module_synergy'
down_revision = '0005_conversation_artifacts'
branch_labels = None
depends_on = None


def upgrade():
    from harness.persistence.alembic.synergy_0006 import upgrade as migrate
    migrate(context.config.attributes['adapter'])


def downgrade():
    raise RuntimeError('Synergy state requires a verified forward migration')
