"""Load reference algorithms without executing the exported server bootstrap.

Server functions are compiled from their original AST, without decorators or
module-level initialization. Collaborators are explicitly provided by each test.
This compares retained function bodies, not deployment/bootstrap behavior.
"""
from __future__ import annotations

from tools.compatibility_baseline import baseline_path

import ast
from contextlib import contextmanager
import copy
import importlib
import importlib.util
from pathlib import Path
import socket
import sys
import types
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
DIRECTORIES = {'reference': baseline_path('scripts/data_analysis')}
CURRENT_MODULES = {
    'column_index':'harness.data.catalog_index',
    'quality_registry':'harness.analysis.settings', 'quality_engine':'harness.analysis.quality',
    'measure':'harness.analysis.measure', 'evidence_ledger':'harness.telemetry.evidence_ledger',
    'knowledge_manager':'harness.knowledge.join_store','annotation_store':'harness.knowledge.annotation_store',
    **{name:'harness.telemetry.'+name for name in ('cost_registry','usage_tracker','usage_render',
        'codeburn_bridge','mcp_perf','demonstrability_score')},
}


def _package(variant: str) -> str:
    directory = DIRECTORIES[variant]
    name = '_harness_parity_' + variant
    if name not in sys.modules:
        package = types.ModuleType(name)
        package.__path__ = [str(directory)]
        sys.modules[name] = package
    return name


def load_module(name: str, variant: str = 'reference'):
    """Load a leaf algorithm/module in a separate import namespace.

    No server/bootstrap is allowed. The two missing auth lines in the reference
    ETL module become explicit exceptions for loading purposes; authentication
    cannot be called or claimed as a differential comparison.
    """
    if variant == 'current':
        return importlib.import_module(CURRENT_MODULES[name])
    if name in {'server', 'mcp_logger'}:
        raise ValueError('Use AST functions for server; instrumentation is not a pure module')
    package = _package(variant)
    fullname = package + '.' + name
    if fullname in sys.modules:
        return sys.modules[fullname]
    path = DIRECTORIES[variant] / (name + '.py')
    source = path.read_text()
    if name == 'etl_nifi' and variant == 'reference':
        lines = source.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if line.startswith('[REDACTED'):
                next_indent = len(lines[index + 1]) - len(lines[index + 1].lstrip())
                lines[index] = (' ' * next_indent +
                    "raise RuntimeError('Reference authentication source is redacted')\n")
        source = ''.join(lines)
    spec = importlib.util.spec_from_file_location(fullname, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[fullname] = module
    try:
        exec(compile(source, str(path), 'exec'), module.__dict__)
    except BaseException:
        sys.modules.pop(fullname, None)
        raise
    return module


def load_server_functions(variant: str, overrides: dict | None = None):
    if variant != 'reference':
        raise ValueError('Current behavior must be tested through its owned service API')
    path = DIRECTORIES[variant] / 'server.py'
    tree = ast.parse(path.read_text())
    functions = []
    constants = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node = copy.deepcopy(node)
            node.decorator_list = []
            functions.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = value
    module = types.ModuleType(_package(variant) + '.server_functions')
    module.__file__ = str(path)
    module.__package__ = _package(variant)
    exec('import datetime, decimal, functools, inspect, json, logging, os, subprocess, sys, tempfile, threading, time\n'
         'from pathlib import Path\nfrom concurrent.futures import ThreadPoolExecutor, as_completed', module.__dict__)
    module.__dict__.update(constants)
    module.logger = module.logging.getLogger(module.__name__)
    module.__dict__.update(overrides or {})
    ast_module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), *functions], type_ignores=[])
    ast.fix_missing_locations(ast_module)
    exec(compile(ast_module, str(path), 'exec'), module.__dict__)
    module.__dict__.update(overrides or {})
    return module


@contextmanager
def deny_network():
    """Fail closed if an offline comparison accidentally attempts network I/O."""
    def forbidden(*args, **kwargs):
        raise AssertionError('Network is forbidden in differential parity tests')
    with patch.object(socket.socket, 'connect', forbidden), \
         patch.object(socket.socket, 'connect_ex', forbidden), \
         patch.object(socket, 'create_connection', forbidden):
        yield
