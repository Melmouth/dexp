"""Read-only KM views for a single trusted compatibility worker call.

Workers receive already authorized snapshots, never authority to accept, certify
or write business knowledge. Every rendered item records its exact dependency.
"""
from __future__ import annotations

import json

from harness.data.sources import parse_resource


class _View:
    def __init__(self, items, used):
        self.items, self.used = list(items), used

    def render(self, items):
        values = list(items)
        for item in values:
            dependency = item.get('dependency')
            if dependency:
                self.used[(dependency['id'], dependency['version_id'])] = dependency
        return '\n'.join(json.dumps({'kind': item['kind'], 'category': item['category'],
            'status': item['status'], 'content': item['content'], 'scope': item['scope']}, ensure_ascii=False)
            for item in values)

    def __getattr__(self, name):
        # No fallback to the original object, including future legacy helpers.
        raise PermissionError('This operation requires the canonical governed knowledge service.')


class AnnotationView(_View):
    @staticmethod
    def coordinates(item):
        scope = item['scope']
        if scope.get('resource'):
            db, schema, table = parse_resource(scope['resource'])
            return db, schema, table, scope.get('column', '')
        return scope.get('source', ''), scope.get('namespace', ''), '', ''

    def select(self, db='', schema_name='', table_name='', column_name='', scope='', category=''):
        result = []
        for item in self.items:
            source, schema, table, column = self.coordinates(item)
            if (db and db != source or schema_name and schema_name != schema
                    or table_name and table and table_name != table
                    or column_name and column and column_name != column
                    or scope and scope != item['scope'].get('scope', 'column' if column else 'table')
                    or category and category != item['category']):
                continue
            result.append(item)
        return result

    def lookup(self, db, schema_name, table_name='', column_name=''):
        return self.render(self.select(db, schema_name, table_name, column_name))

    def lookup_full(self, db='', schema_name='', table_name='', column_name=''):
        return self.lookup(db, schema_name, table_name, column_name)

    def lookup_batch(self, tables, columns=None):
        selected = {}
        for db, schema, table in tables:
            for item in self.select(db, schema, table):
                selected[item['id']] = item
        return self.render(selected.values())

    def search(self, query, limit=20, scope='', category='', db='', schema_name=''):
        from harness.data.search import terms
        words = terms(query)[1]
        items = [item for item in self.select(db, schema_name, scope=scope, category=category)
                 if any(word in item['content'].casefold() for word in words)]
        return self.render(items[:limit])

    def stats(self):
        return json.dumps({'total': len(self.items)}, ensure_ascii=False)


class RelationView(_View):
    def select(self, source_table='', target_table='', source_schema='', target_schema='', schema='', context='', min_confidence=0):
        result = []
        for item in self.items:
            definition = item['content']
            left, right = parse_resource(definition['source']), parse_resource(definition['target'])
            declaration = item.get('provenance', {})
            declaration = declaration.get('declaration', {}) if isinstance(declaration, dict) else {}
            confidence = declaration.get('confidence')
            if (source_table and source_table not in (left[2], definition['source'])
                    or target_table and target_table not in (right[2], definition['target'])
                    or source_schema and source_schema != left[1] or target_schema and target_schema != right[1]
                    or schema and schema not in (left[1], right[1])
                    or context and context.casefold() not in definition.get('description', '').casefold()
                    or min_confidence and (not isinstance(confidence, (float, int)) or confidence < min_confidence)):
                continue
            result.append(item)
        return result

    def lookup(self, source_table='', target_table='', source_schema='', target_schema=''):
        items = self.select(source_table, target_table, source_schema, target_schema)
        tables = {parse_resource(item['content'][side]) for item in items for side in ('source', 'target')}
        return self.render(items), tables

    def compact_summary(self, table, schema='', limit=10):
        items = [item for item in self.items if any(
            (coordinates := parse_resource(item['content'][side]))[2] == table
            and (not schema or coordinates[1] == schema) for side in ('source', 'target'))]
        return self.render(items[:limit])

    def list_all(self, schema='', context='', min_confidence=0):
        return self.render(self.select(schema=schema, context=context, min_confidence=min_confidence))

    def stats(self):
        return json.dumps({'total': len(self.items)}, ensure_ascii=False)


def install_worker_views(server, projection):
    if not isinstance(projection, dict) or set(projection) != {'annotations', 'relations'}:
        raise ValueError('Invalid governed knowledge projection')
    used = {}
    server.annot_store = AnnotationView(projection['annotations'], used)
    server.catalog = RelationView(projection['relations'], used)
    if getattr(server, 'checker', None) is not None:
        server.checker.catalog = server.catalog
    return used


def health_call(service, name, arguments, actor):
    """Retain the historical health entrypoints over complete governed rules."""
    items = service.knowledge.list(kind='relation', purpose='exploit', limit=200, context=actor)
    values, cursor = list(items['items']), items['next_cursor']
    while cursor:
        items = service.knowledge.list(kind='relation', purpose='exploit', limit=200, cursor=cursor, context=actor)
        values.extend(items['items'])
        cursor = items['next_cursor']
    requested = {value.strip() for value in arguments.get('join_ids', '').split(',') if value.strip()}
    selected = RelationView(values, {}).select(schema=arguments.get('schema', ''), context=arguments.get('context', ''))
    if requested:
        selected = [item for item in selected if item['id'] in requested]
    result = []
    for item in selected:
        if name == 'km_healthcheck':
            report = service.relationships.validate(relation_id=item['id'], revision=item['revision'])
        else:
            history = service.relationships.get(item['id'], item['revision'])['validation_history']['validations']
            report = history[0]['report'] if history else {'status': 'unmeasured', 'ok': False}
            if arguments.get('only_unhealthy') and report['status'] != 'invalid':
                continue
        result.append({'knowledge': item, 'report': report})
    return {'format': 'governed_relation_health', 'relations': result, 'total': len(result),
            'knowledge_dependencies': [entry['knowledge']['dependency'] for entry in result],
            'limitations': ['Technical checks apply to the exact relation and source snapshot; they do not certify business knowledge.']}
