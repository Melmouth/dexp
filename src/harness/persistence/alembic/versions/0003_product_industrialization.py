"""Governed knowledge, product profiles, private documents and durable metadata."""
from alembic import context

revision='0003_product_industrialization'
down_revision='0002_state_contracts'
branch_labels=None
depends_on=None


def upgrade():
    from harness.persistence.alembic.industrialization_0003 import upgrade as apply
    apply(context.config.attributes['adapter'])


def downgrade():
    raise RuntimeError('Governed product state cannot be discarded; use a verified forward migration')
