"""SQL grants cover a connection domain; discovery schemas are not SQL ACLs.

No source connection is opened to determine identity. Ambiguous credentials or
service-based libpq configuration fail closed for a partial source grant. Real
database roles/RLS must still restrict the database account itself; SQL parsing
cannot prove isolation across arbitrary database functions or DNS aliases.
"""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path

from .store import ProductError


def _host(value):
    if value.startswith('/'):
        return 'local'
    value = value.lower().rstrip('.')
    if value == 'localhost':
        return 'local'
    try:
        return 'local' if ipaddress.ip_address(value).is_loopback else str(ipaddress.ip_address(value))
    except ValueError:
        return value


def connection_domain(source):
    if getattr(source, 'driver', None) == 'sqlite':
        path = Path(source.location)
        try:
            stat = path.stat()
            return ('sqlite', stat.st_dev, stat.st_ino)
        except OSError:
            return None
    if getattr(source, 'driver', None) != 'postgres':
        return None
    dsn = os.environ.get(source.location)
    if not dsn:
        return None
    try:
        from psycopg2.extensions import parse_dsn
        parts = parse_dsn(dsn)
    except Exception:
        return None
    if parts.get('service') or os.environ.get('PGSERVICE') and not parts.get('host'):
        return None
    database = parts.get('dbname') or os.environ.get('PGDATABASE') or parts.get('user') or os.environ.get('PGUSER')
    if not database:
        return None
    hosts = parts.get('hostaddr') or parts.get('host') or os.environ.get('PGHOSTADDR') or os.environ.get('PGHOST') or 'local'
    ports = parts.get('port') or os.environ.get('PGPORT') or '5432'
    return ('postgres', tuple(sorted(_host(value or 'local') for value in hosts.split(','))),
            tuple(value or '5432' for value in ports.split(',')), database)


def validate_sql_source_scope(service, name, arguments, allowed_sources):
    name = name.removeprefix('legacy.')
    if name not in {'execute_sql', 'data.query'}:
        return
    arguments = arguments or {}
    requested = arguments.get('source' if name == 'data.query' else 'db')
    sources = getattr(service, 'sources', {})
    allowed = set(allowed_sources)
    policy = getattr(service, 'access_policy', None)
    if policy is not None:
        allowed -= {alias for alias in policy.protected_sources if not policy.allowed(alias)}
    if not set(sources) - allowed:
        return
    if requested not in allowed or requested not in sources:
        raise ProductError('sql_source_scope_denied', 'Choisissez une source explicitement autorisée.', 403)
    domain = connection_domain(sources[requested])
    if domain is None:
        raise ProductError('sql_source_domain_unverified',
            'L’isolation de cette connexion SQL ne peut pas être établie pour ce périmètre partiel.', 403)
    for alias, source in sources.items():
        if alias in allowed:
            continue
        other = connection_domain(source)
        if other is None or other == domain:
            raise ProductError('sql_source_domain_not_isolated',
                'Cette connexion SQL peut couvrir plusieurs sources dont certaines ne sont pas autorisées. '
                'Un schéma de découverte ne constitue pas une restriction SQL ; une connexion isolée doit être configurée.', 403)
