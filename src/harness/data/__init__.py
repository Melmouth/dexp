"""Structured data capabilities, independent of domain and model provider."""
from .service import DataService
from .sources import Source

__all__ = ['DataService', 'Source']
