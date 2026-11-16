"""Durable catalogue maintenance, identity indexing and private assistance."""
from alembic import context

revision='0004_catalog_maintenance'
down_revision='0003_product_industrialization'
branch_labels=None
depends_on=None


def upgrade():
    from harness.persistence.alembic.maintenance_0004 import upgrade as apply
    apply(context.config.attributes['adapter'])


def downgrade():
    raise RuntimeError('Additive service state requires a verified forward migration')
