"""Offline diagnostics for the reconstructed application, with no service probes."""
import importlib.util
import os
from pathlib import Path
import sys

from harness import __version__


def diagnose(config, runtime, *, legacy=False):
    dependencies = {name: importlib.util.find_spec(name) is not None
                    for name in ('psycopg2', 'requests', 'openpyxl', 'reportlab', 'mcp')}
    sources = []
    for name, settings in config.sources.items():
        driver = settings['driver']
        if driver == 'postgres':
            configured = bool(os.environ.get(settings['location']))
            ready = configured and dependencies['psycopg2']
            check = 'environment_reference_and_dependency'
        elif driver in ('sqlite', 'snapshot'):
            path = Path(settings['location'])
            path = path if path.is_absolute() else config.workspace / path
            configured = ready = path.is_file()
            check = 'file_presence_only'
        else:
            # Custom kinds may have neither a path nor SQL access. Their trusted
            # configuration validator has already run; no probe is inferred.
            configured, ready, check = True, None, 'not_probed'
        sources.append({'name': name, 'driver': driver, 'configured': configured,
                        'local_requirements_met': ready, 'check': check,
                        'connection_tested': False, 'discovery_tested': False})
    issues = []
    if any(source['local_requirements_met'] is False for source in sources):
        issues.append('Some configured sources have missing local prerequisites')
    # Exercise the journal without changing tasks or application records.
    runtime.store.list_runs(limit=1)
    return {'ok': not issues, 'version': __version__, 'python': sys.version.split()[0],
            'state': str(config.state), 'journal_readable': True,
            'capabilities': len(runtime.registry), 'optional_dependencies': dependencies,
            'sources': sources, 'issues': issues,
            'scope': 'Local configuration only; no database, ETL or model connection was tested'}
