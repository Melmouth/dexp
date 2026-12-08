"""Stable product identities and exclusive local/OIDC authentication."""
from alembic import context

revision = '0008_product_identity'
down_revision = '0007_knowledge_retention'
branch_labels = None
depends_on = None

def upgrade():
    from harness.persistence.alembic.identity_0008 import upgrade as migrate
    migrate(context.config.attributes['adapter'])

def downgrade():
    raise RuntimeError('Product identities require a reviewed forward migration')
