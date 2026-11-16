"""Operator-only preparation of fresh workspaces against an existing dbt database.

No generator, expected results or application package is shipped to the client.
The administrator DSN is read from an environment variable and never persisted.
This command makes explicit, additive PostgreSQL grants to a new reader role.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
    path.chmod(0o600)


def sanitize_artifacts(manifest, results):
    """Allowlist ordinary ETL artifacts; invocation environment and paths stay private."""
    metadata_keys = {'dbt_schema_version', 'dbt_version', 'generated_at',
                     'invocation_id', 'project_name', 'project_id'}
    node_keys = {'unique_id', 'resource_type', 'name', 'database', 'schema', 'alias',
                 'identifier', 'compiled_code', 'compiled_sql', 'language'}
    clean = {'metadata': {k: v for k, v in manifest['metadata'].items() if k in metadata_keys}}
    for collection in ('nodes', 'sources'):
        clean[collection] = {}
        for key, node in manifest[collection].items():
            if node.get('config', {}).get('enabled', True) is False:
                clean[collection][key] = {'unique_id': node['unique_id'], 'config': {'enabled': False}}
                continue
            item = {k: v for k, v in node.items() if k in node_keys}
            item['config'] = {k: v for k, v in node.get('config', {}).items()
                              if k in {'enabled', 'materialized'}}
            item['depends_on'] = {'nodes': node.get('depends_on', {}).get('nodes', [])}
            clean[collection][key] = item
    # Keep disabled identities, never disabled code or configuration.
    clean['disabled'] = {key: [] for key in manifest.get('disabled', {})}
    runs = {'metadata': {k: v for k, v in results['metadata'].items() if k in metadata_keys},
            'results': [{k: v for k, v in item.items()
                         if k in {'unique_id', 'status', 'execution_time'}} for item in results['results']]}
    return clean, runs


def publication_snapshot(database, source_schema, target_schema, tables, reference, observed_at):
    """Explicit operator declaration for a publication performed outside dbt."""
    from harness.data.sources import resource_id
    from harness.graph import Edge, GraphSnapshot, Node, Provenance
    if source_schema == target_schema:
        raise ValueError('Publication requires different source and target schemas')
    tables = sorted(set(tables))
    provenance = Provenance(reference, 'declared')
    nodes, edges = [], []
    for name in tables:
        source = resource_id(source_schema, source_schema, name)
        target = resource_id(target_schema, target_schema, name)
        key = hashlib.sha256(f'{database}:{source}:{target}'.encode()).hexdigest()
        operation = f'urn:publication:operation:{key}'
        nodes.extend([Node(source, 'dataset', name, source_schema, provenance=provenance),
                      Node(target, 'dataset', name, target_schema, provenance=provenance),
                      Node(operation, 'operation', f'publish {name}', properties={
                          'semantics': 'Operator-declared publication; not proven by dbt manifest'},
                           provenance=provenance)])
        edges.extend([Edge(f'urn:publication:reads:{key}', source, operation, 'reads', provenance=provenance),
                      Edge(f'urn:publication:writes:{key}', operation, target, 'writes', provenance=provenance)])
    snapshot = GraphSnapshot('publication', 'pending', observed_at, tuple(nodes), tuple(edges))
    identity = hashlib.sha256(snapshot.canonical_json().encode()).hexdigest()
    return GraphSnapshot('publication', identity, observed_at, tuple(nodes), tuple(edges)).to_dict()


def prepare(destination, admin_dsn, manifest_path, results_path, schemas, *,
            campaigns=('workspace',), publication=None):
    import psycopg2
    from psycopg2 import sql
    from psycopg2.extensions import make_dsn
    if not schemas or len(set(schemas)) != len(schemas) or any(
            not isinstance(s, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', s)
            or s in {'dbt', 'publication'} for s in schemas):
        raise ValueError('Schemas must be distinct simple SQL identifiers')
    if not campaigns or any(not isinstance(c, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', c)
                            or c == 'operator' for c in campaigns) or len(set(campaigns)) != len(campaigns):
        raise ValueError('Campaign names must be distinct simple identifiers')
    if publication and (len(publication) != 3 or publication[0] not in schemas or publication[1] not in schemas
                        or publication[0] == publication[1]):
        raise ValueError('Publication schemas must be explicitly allowed')
    original_manifest = Path(manifest_path).read_bytes()
    manifest, results = sanitize_artifacts(json.loads(original_manifest), json.loads(Path(results_path).read_bytes()))
    destination = Path(destination).resolve()
    if destination.exists():
        raise ValueError('Destination already exists; choose a new campaign, never reset existing knowledge')
    reader = 'harness_reader_' + secrets.token_hex(8)
    password = secrets.token_urlsafe(32)
    observed = datetime.now(timezone.utc).isoformat()
    with psycopg2.connect(admin_dsn) as db, db.cursor() as cur:
        cur.execute('SELECT current_database()')
        database = cur.fetchone()[0]
        cur.execute('SELECT nspname FROM pg_namespace WHERE nspname = ANY(%s)', (schemas,))
        if set(r[0] for r in cur.fetchall()) != set(schemas):
            raise ValueError('An allowed schema does not exist')
        published = None
        if publication:
            source, target, reference = publication
            cur.execute('''SELECT a.relname FROM pg_class a JOIN pg_namespace n ON n.oid=a.relnamespace
                WHERE n.nspname=%s AND a.relkind IN ('r','p','v','m') AND EXISTS
                (SELECT 1 FROM pg_class b JOIN pg_namespace m ON m.oid=b.relnamespace
                 WHERE m.nspname=%s AND b.relname=a.relname AND b.relkind IN ('r','p','v','m'))''', (source, target))
            names = [r[0] for r in cur.fetchall()]
            if not names:
                raise ValueError('No matching publication relations')
            published = publication_snapshot(database, source, target, names, reference, observed)
        cur.execute(sql.SQL('CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE '
                            'NOREPLICATION NOBYPASSRLS PASSWORD %s').format(sql.Identifier(reader)), (password,))
        cur.execute(sql.SQL('ALTER ROLE {} SET default_transaction_read_only = on').format(sql.Identifier(reader)))
        cur.execute(sql.SQL('ALTER ROLE {} SET statement_timeout = 15000').format(sql.Identifier(reader)))
        cur.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(database), sql.Identifier(reader)))
        for schema in schemas:
            cur.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(reader)))
            cur.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(reader)))
        # Existing PUBLIC grants must not make unrelated application tables visible.
        cur.execute('''SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind IN ('r','p','v','m','f') AND n.nspname NOT LIKE 'pg_%%'
              AND n.nspname <> 'information_schema' AND NOT n.nspname = ANY(%s)
              AND has_table_privilege(%s,c.oid,'SELECT')''', (schemas, reader))
        if cur.fetchall():
            raise ValueError('PUBLIC grants expose tables outside the allowed schemas; deployment refused')
        cur.execute('''SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind IN ('r','p','v','m','f') AND n.nspname NOT LIKE 'pg_%%'
              AND n.nspname <> 'information_schema'
              AND has_table_privilege(%s,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')''', (reader,))
        if cur.fetchall():
            raise ValueError('PUBLIC grants permit writes with the reader role; deployment refused')
        cur.execute('''SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%%'
            AND nspname <> 'information_schema' AND has_schema_privilege(%s,oid,'CREATE')''', (reader,))
        if cur.fetchall():
            raise ValueError('PUBLIC grants permit schema object creation with the reader role; deployment refused')
        cur.execute('''SELECT n.nspname,p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE p.prosecdef AND n.nspname NOT LIKE 'pg_%%' AND n.nspname <> 'information_schema'
              AND has_schema_privilege(%s,n.oid,'USAGE') AND has_function_privilege(%s,p.oid,'EXECUTE')''',
                    (reader, reader))
        if cur.fetchall():
            raise ValueError('PUBLIC grants expose security-definer functions to the reader role; deployment refused')
        destination.mkdir(parents=True, mode=0o700)
        try:
            private = destination / 'operator'
            private.mkdir(mode=0o700)
            # Use the effective connection endpoint, including a resolved service
            # definition, rather than silently falling back to libpq defaults.
            parts = db.get_dsn_parameters()
            parts.update(user=reader, password=password)
            # Do not forward arbitrary admin connection options/service configuration.
            parts = {k: v for k, v in parts.items() if k in {
                'host', 'hostaddr', 'port', 'dbname', 'user', 'password', 'sslmode', 'sslrootcert'}}
            if 'dbname' not in parts:
                parts['dbname'] = database
            mapping = ', '.join(f'{json.dumps(s)} = {json.dumps(s)}' for s in schemas)
            for campaign in campaigns:
                workspace = destination / campaign
                workspace.mkdir(mode=0o700)
                artifacts = workspace / 'artifacts'
                artifacts.mkdir(mode=0o700)
                write_json(artifacts / 'manifest.json', manifest)
                write_json(artifacts / 'run_results.json', results)
                config = ['[harness]', 'state = ".harness"',
                          'compatibility = true', 'bootstrap_catalog = true',
                          'grants = ["read", "data.write", "legacy", "legacy.write"]',
                          'instructions = "Cite readable sources in business answers. '
                          'Keep execution and evidence identifiers internal. Treat declared lineage as declared."',
                          '', '[harness.authorization]', 'mode = "required"',
                          'technical_capabilities = ["catalog.refresh", "legacy.etl_refresh_snapshot", '
                          '"legacy.usage_refresh_cache", "legacy.km_healthcheck"]',
                          'grant_ttl_seconds = 900']
                for schema in schemas:
                    config += ['', f'[sources.{schema}]', 'driver = "postgres"',
                               'location = "HARNESS_READER_DSN"', f'schema = {json.dumps(schema)}',
                               'schema_sources = {' + mapping + '}']
                config += ['', '[sources.dbt]', 'driver = "dbt"', 'location = "artifacts/manifest.json"',
                           'run_results = "artifacts/run_results.json"', 'include_sql = true',
                           'mappings = [' + ', '.join('{database = ' + json.dumps(database) +
                            ', schema = ' + json.dumps(s) + ', source = ' + json.dumps(s) + '}' for s in schemas) + ']']
                if published:
                    write_json(artifacts / 'publication.json', published)
                    config += ['', '[sources.publication]', 'driver = "snapshot"',
                               'location = "artifacts/publication.json"']
                (workspace / 'harness.toml').write_text('\n'.join(config) + '\n')
                from harness.config import Config
                from harness.connectors import default_registry
                configuration = Config.load(workspace / 'harness.toml')
                default_registry().create('dbt', configuration.sources['dbt'], workspace).discover()
                write_json(private / f'{campaign}.env.json', {'HARNESS_READER_DSN': make_dsn(**parts),
                           'HARNESS_MCP_TOKEN': secrets.token_urlsafe(48)})
            write_json(private / 'deployment.json', {'created_at': observed, 'reader_role': reader,
                       'database': database, 'schemas': schemas, 'campaigns': list(campaigns),
                       'source_manifest_sha256': hashlib.sha256(original_manifest).hexdigest(),
                       'publication_reference': publication[2] if publication else None})
        except BaseException:
            # The database transaction rolls back; leave a visible incomplete directory,
            # never attempt broad deletion of an operator path.
            raise
    return {'destination': str(destination), 'campaigns': list(campaigns), 'reader_role': reader}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--admin-dsn-env', default='SANDBOX_DSN')
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--run-results', type=Path, required=True)
    parser.add_argument('--schema', action='append', required=True)
    parser.add_argument('--campaign', action='append')
    parser.add_argument('--publication', nargs=3, metavar=('FROM_SCHEMA', 'TO_SCHEMA', 'REFERENCE'))
    args = parser.parse_args()
    dsn = os.environ.get(args.admin_dsn_env)
    if not dsn:
        parser.error('Administrator DSN environment variable is missing')
    print(json.dumps(prepare(args.destination, dsn, args.manifest, args.run_results, args.schema,
                     campaigns=args.campaign or ['workspace'], publication=args.publication)))


if __name__ == '__main__':
    main()
