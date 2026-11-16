"""Prepare explicit source configurations without creating or collecting sources."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile

from harness.config import Config
from harness.connectors import default_registry, validate_name


TEMPLATES = ("sqlite", "snapshot", "sqlite-snapshot", "nifi-export", "nifi-live", "powerbi", "composite")


def add_arguments(parser):
    parser.add_argument('--template', choices=TEMPLATES, required=True)
    parser.add_argument('--output', type=Path, required=True, help='NEW configuration directory; never a source directory')
    parser.add_argument('--source', required=True, help='Existing local source file, or HTTPS API origin for nifi-live')
    parser.add_argument('--source-name', default='data', help='Stable source alias; must equal the snapshot producer when applicable')
    parser.add_argument('--workspace-id', default='business')
    parser.add_argument('--metadata-source', type=Path, help='Existing canonical graph for sqlite-snapshot')
    parser.add_argument('--metadata-source-name', default='flow')
    parser.add_argument('--source-namespace', help='Stable nonsecret endpoint/role/scope identity; required for NiFi')
    parser.add_argument('--token-env', help='NiFi API token environment VARIABLE NAME; its value is never read')
    parser.add_argument('--sql-dialect', choices=('sqlite', 'postgres'), help='Explicit NiFi SQL parser dialect')
    parser.add_argument('--root-group', help='Exact NiFi process-group scope; required for a live API')
    parser.add_argument('--mapping', nargs=3, action='append', default=[], metavar=('DATABASE', 'SCHEMA', 'SOURCE'),
                        help='Explicit NiFi/Power BI dataset identity mapping; does not grant SQL access')


def _existing_file(value):
    path = Path(value).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError('Source must be an existing regular local file')
    return str(path)


def _toml(value):
    if type(value) is bool:
        return 'true' if value else 'false'
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return '[' + ', '.join(_toml(item) for item in value) + ']'
    if isinstance(value, dict):
        return '{' + ', '.join(_toml(key) + ' = ' + _toml(item) for key, item in value.items()) + '}'
    raise ValueError('Unsupported template configuration value')


def prepare_workspace(*, template, output, source, source_name='data', workspace_id='business',
                      metadata_source=None, metadata_source_name='flow', source_namespace=None,
                      token_env=None, sql_dialect=None, root_group=None, mapping=()):
    """Write a NEW operator directory; only stat existing local source files.

    No source bytes, environment secret, model account or network endpoint are
    read. The generated workspace fragment must be merged into the operator's
    authenticated server configuration before explicit catalog initialization.
    """
    if template not in TEMPLATES:
        raise ValueError('Unknown connector template')
    validate_name(source_name)
    from .config import Workspace
    Workspace(workspace_id)  # Validate the server identifier without runtime IO.
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError('Template output must be a new directory')
    if any(path.is_symlink() for path in (output.parent, *output.parents)):
        raise ValueError('Template output ancestors must not be symlinks')
    output = output.resolve()
    nifi = template.startswith('nifi-')
    if not nifi and (source_namespace is not None or token_env is not None or sql_dialect is not None or root_group is not None
                    or (mapping and template != 'powerbi')):
        raise ValueError('NiFi options apply only to its explicit templates')
    if template != 'sqlite-snapshot' and metadata_source is not None:
        raise ValueError('metadata-source applies only to sqlite-snapshot')
    driver = 'sqlite' if template.startswith('sqlite') else template if template in {'powerbi','composite'} else 'snapshot'
    settings = {'driver': driver, 'location': _existing_file(source)} if not nifi else {
        'driver': 'nifi', 'location': str(source) if template == 'nifi-live' else _existing_file(source),
        'include_sql': False,
    }
    if nifi:
        from harness.graph.signals import validate_public_text
        source_namespace = validate_public_text(source_namespace, 'source namespace', maximum=256)
        if sql_dialect is None:
            raise ValueError('NiFi templates require an explicit SQL parser dialect')
        settings['sql_dialect'] = sql_dialect
        if mapping:
            settings['mappings'] = [dict(zip(('database', 'schema', 'source'), row)) for row in mapping]
        if template == 'nifi-live':
            if not token_env or not root_group:
                raise ValueError('nifi-live requires a token environment variable name and exact root group')
            settings.update(token_env=token_env, root_group=root_group)
        elif token_env is not None or root_group is not None:
            raise ValueError('An export cannot declare live credentials')
    if template == 'powerbi':
        settings.update(include_code=False, mappings=[dict(zip(('database','schema','source'), row)) for row in mapping])
    sources = {source_name: settings}
    if template == 'sqlite-snapshot':
        validate_name(metadata_source_name)
        if metadata_source is None or metadata_source_name == source_name:
            raise ValueError('A separate metadata file and distinct producer alias are required')
        sources[metadata_source_name] = {'driver': 'snapshot', 'location': _existing_file(metadata_source)}
    registry = default_registry()
    for name, declaration in sources.items():
        registry.validate(name, declaration)
    harness = {'name': 'Data Explorer', 'state': str(output / 'state'), 'compatibility': True,
               'bootstrap_catalog': False, 'grants': ['read', 'legacy', 'data.write']}
    text = '[harness]\n' + '\n'.join(_toml(key) + ' = ' + _toml(value) for key, value in harness.items())
    text += '\n\n[harness.authorization]\nmode = "required"\n'
    for name, declaration in sources.items():
        text += '\n[sources.' + _toml(name) + ']\n'
        text += '\n'.join(_toml(key) + ' = ' + _toml(value) for key, value in declaration.items()) + '\n'
    workspace = {'id': workspace_id, 'config_path': str(output / 'harness.toml'),
                 'exposed_root': str(output / 'public'), 'groups': [], 'users': [],
                 'capabilities': ['read', 'legacy'], 'sources': list(sources),
                 'profile': 'business-remote', 'policy_version': '1'}
    if source_namespace:
        workspace['source_namespaces'] = {source_name: source_namespace}
    # Stage and validate before publishing a complete fresh operator directory.
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.prepare-workspace-', dir=output.parent))
    try:
        temporary.chmod(0o700)
        (temporary / 'harness.toml').write_text(text, encoding='utf-8')
        Config.load(temporary / 'harness.toml', connector_registry=registry)
        (temporary / 'workspace.json').write_text(json.dumps(workspace, ensure_ascii=False, indent=2) + '\n')
        (temporary / 'public').mkdir(mode=0o700)
        (temporary / 'README.md').write_text(
            'Configuration Data Explorer préparée ; aucune collecte effectuée.\n\n'
            'Ajouter workspace.json aux workspaces du serveur authentifié et accorder explicitement '
            'ses groupes ou utilisateurs. Configurer séparément les connexions modèle retenues.\n'
            'Exécuter doctor, puis initialize-catalog --confirm-source-access serveur arrêté. '
            'Les chemins sources désignent des fichiers existants et restent externes à cet espace.\n'
            'Un snapshot déclare des métadonnées historiques et ne mesure aucune donnée SQL. '
            'Pour un template combiné, son producteur doit utiliser les alias et identités de jeux '
            'de données exacts de la source SQL, sans inventer de rapprochement.\n', encoding='utf-8')
        for path in temporary.iterdir():
            if path.is_file():
                path.chmod(0o600)
        # mkdir is exclusive even if another process created the destination.
        output.mkdir(mode=0o700)
        try:
            for path in temporary.iterdir():
                os.rename(path, output / path.name)
        except BaseException:
            shutil.rmtree(output)
            raise
    finally:
        shutil.rmtree(temporary)
    return {'prepared': True, 'template': template, 'config_path': str(output / 'harness.toml'),
            'workspace_fragment': str(output / 'workspace.json'), 'sources': list(sources),
            'sources_created': False, 'sources_collected': False, 'source_services_started': False, 'models_called': 0}


def prepare_from_arguments(args):
    names = ('template', 'output', 'source', 'source_name', 'workspace_id', 'metadata_source',
             'metadata_source_name', 'source_namespace', 'token_env', 'sql_dialect', 'root_group', 'mapping')
    return prepare_workspace(**{name: getattr(args, name) for name in names})
