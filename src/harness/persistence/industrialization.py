"""Admission of the immutable, migration-owned 0003 industrialization contract."""
from .alembic.industrialization_0003 import (
    REVISION, contract_extension, install_product_policies, upgrade,
)

__all__ = ['REVISION', 'contract_extension', 'install_product_policies', 'upgrade']
