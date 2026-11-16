"""Explicit compatibility bridge; legacy tools never load in the main process."""
from .bridge import LegacyBridge

__all__ = ['LegacyBridge']
