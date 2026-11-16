"""Explicit, lossless reprise of pre-0.8 catalogue knowledge.

Old tables remain intact. A status, name, vote or score is never evidence of
exact consent. Only a trusted backend receipt verifier can enable personal use;
otherwise the historical item is visible for review and cannot be exploited.
"""
from __future__ import annotations

import json
from uuid import uuid4

from .context import KnowledgeError
from .service import canonical, digest, now, _text


def _operator(service, context):
    ctx = service._context(context)
    service._require(ctx, 'knowledge.migrate', caller='operator')
    return ctx


def _records(db, source_map, *, include_observed_relations=False):
    if type(include_observed_relations) is not bool:
        raise KnowledgeError('knowledge_legacy_invalid_option', 'Observed relation adoption requires an explicit boolean.')
    from harness.data.sources import parse_resource, resource_id
    from harness.data.relation_compatibility import is_simple_pair
    from harness.relations import validate_definition
    from harness.data.annotations import ANNOTATION_CATEGORIES
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    def rows(table):
        return [dict(row) for row in db.execute('SELECT * FROM ' + table)] if table in tables else []
    annotations, old_notes = rows('annotations'), rows('data_annotations')
    relations, old_joins = rows('relations'), rows('join_catalog')
    ann_map, join_map = rows('shared_annotation_map'), rows('shared_join_map')
    definitions, revisions = rows('relation_definitions'), rows('relation_revisions')
    validations = rows('relation_validations')
    resources = {row['id']: row for row in rows('resources')}
    annotation_by_id = {str(row['id']): row for row in annotations}
    relation_by_id = {str(row['id']): row for row in relations}
    definition_by_id = {row['id']: row for row in definitions}
    result = []
    claimed_annotations, claimed_relations, claimed_definitions = set(), set(), set()
    def source(value):
        return source_map.get(value, value or '__legacy_unresolved_source__')
    def mapped_uri(value):
        try:
            alias, schema, table = parse_resource(value)
            return resource_id(source(alias), schema, table)
        except (ValueError, TypeError):
            return value
    def linked_definition(identifier):
        declaration = definition_by_id[identifier]
        history = [row for row in revisions if row['relation_id'] == identifier]
        current = next((row for row in history if row['revision'] == declaration['current_revision']), None)
        if current is None:
            raise KnowledgeError('knowledge_legacy_integrity', 'A historical relation has no immutable current definition.', 409)
        content = json.loads(current['definition_json'])
        content = dict(content, source=mapped_uri(content['source']), target=mapped_uri(content['target']))
        complete = True
        try:
            content = validate_definition(content)
        except ValueError:
            complete = False
        snapshots = [{'table': 'relation_definitions', 'row': declaration}]
        snapshots.extend({'table': 'relation_revisions', 'row': row} for row in history)
        snapshots.extend({'table': 'relation_validations', 'row': row} for row in validations if row['relation_id'] == identifier)
        claimed_definitions.add(identifier)
        return content, snapshots, complete
    def attach(table, row, *, kind, content, scope, sources, category='', complete=True, snapshot=None):
        snapshots = snapshot or [{'table': table, 'row': row}]
        original_hash = digest(snapshots)
        result.append({'legacy_kind': table, 'legacy_id': str(row['id']), 'kind': kind,
            'content': content, 'scope': scope, 'sources': sorted(set(sources)), 'category': category,
            'created_by': row.get('created_by', ''), 'original_hash': original_hash,
            'snapshots': snapshots, 'complete': complete,
            'original_ids': [{'table': item['table'], 'id': str(item['row']['id']) if 'id' in item['row']
                else item['row']['relation_id'] + ':' + item['row']['revision']}
                for item in snapshots if 'id' in item['row'] or item['table'] == 'relation_revisions']})
    for note in old_notes:
        scope = {'scope': note['scope'], 'source': source(note['db']), 'namespace': note['schema_name']}
        if note['scope'] != 'schema':
            scope['resource'] = resource_id(source(note['db']), note['schema_name'], note['table_name'])
            if note.get('column_name'):
                scope['column'] = note['column_name']
        projected = [annotation_by_id[str(mapping['native_id'])] for mapping in ann_map
            if str(mapping['legacy_id']) == str(note['id']) and str(mapping['native_id']) in annotation_by_id]
        claimed_annotations.update(str(row['id']) for row in projected)
        attach('data_annotations', note, kind='annotation', content=note['content'], scope=scope,
            sources=[source(note['db'])], category=note['category'],
            complete=note['category'] in ANNOTATION_CATEGORIES and note['scope'] in ('schema', 'table', 'column'),
            snapshot=[{'table': 'data_annotations', 'row': note}]
                + [{'table': 'annotations', 'row': row} for row in projected])
    for note in annotations:
        if str(note['id']) in claimed_annotations:
            continue
        resource = resources.get(note['resource'])
        alias = source(resource['source']) if resource else '__legacy_unresolved_source__'
        attach('annotations', note, kind='annotation', content=note['text'],
            scope={'resource': mapped_uri(note['resource'])}, sources=[alias], category=note['kind'],
            complete=bool(resource) and note['kind'] in ANNOTATION_CATEGORIES)
    for join in old_joins:
        left = resource_id(source(join['source_db']), join['source_schema'], join['source_table'])
        right = resource_id(source(join['target_db']), join['target_schema'], join['target_table'])
        definition = {'schema_version': 1, 'name': 'Imported relation ' + str(join['id']),
            'source': left, 'target': right,
            'keys': [{'source': join['source_column'], 'target': join['target_column']}],
            'cardinality': join['cardinality'], 'description': '\n'.join(str(value) for value in
                (join.get('context', ''), join.get('notes', '')) if value),
            'provenance': {'ref': 'legacy.join:' + str(join['id']), 'method': 'declared'}}
        complete = not bool(join.get('is_scd2'))
        if complete:
            try:
                definition = validate_definition(definition)
            except ValueError:
                complete = False
        projected = [relation_by_id[str(mapping['native_id'])] for mapping in join_map
            if str(mapping['legacy_id']) == str(join['id']) and str(mapping['native_id']) in relation_by_id]
        claimed_relations.update(str(row['id']) for row in projected)
        snapshots = [{'table': 'join_catalog', 'row': join}] + [{'table': 'relations', 'row': row} for row in projected]
        linked = []
        for row in projected:
            identifier = 'legacy-join:' + row['id']
            if identifier in definition_by_id:
                retained, history, valid = linked_definition(identifier)
                snapshots.extend(history)
                linked.append((retained, valid))
        if linked:
            unique = {canonical(item): (item, valid) for item, valid in linked}
            if len(unique) == 1:
                definition, complete = next(iter(unique.values()))
                left, right = definition['source'], definition['target']
            else:
                complete = False
                definition = {'source': left, 'target': right, 'legacy_definition': join,
                    'retained_definitions': [item for item, _valid in linked],
                    'limits': ['Several retained complete definitions require explicit reconciliation; none is replaced by a pair.']}
        if not complete:
            definition = dict(definition, legacy_definition=join,
                limits=definition.get('limits', ['A temporal flag or incomplete historical pair is not an executable complete relation.']))
        all_sources = {source(join['source_db']), source(join['target_db'])}
        for candidate, _valid in linked:
            for key in ('source', 'target'):
                try:
                    all_sources.add(parse_resource(candidate[key])[0])
                except ValueError:
                    all_sources.add(source(resources[candidate[key]]['source'])
                        if candidate[key] in resources else '__legacy_unresolved_source__')
        attach('join_catalog', join, kind='relation', content=definition, scope={'source': left, 'target': right},
            sources=all_sources, complete=complete, snapshot=snapshots)
    for relation in relations:
        if str(relation['id']) in claimed_relations or relation['kind'] != 'join':
            continue
        left, right = mapped_uri(relation['source']), mapped_uri(relation['target'])
        sources = [source(resources[endpoint]['source']) if endpoint in resources else '__legacy_unresolved_source__'
            for endpoint in (relation['source'], relation['target'])]
        details = json.loads(relation['details_json'])
        complete = is_simple_pair(details) and not details.get('is_scd2')
        definition = {'source': left, 'target': right, 'legacy_definition': details}
        if complete:
            pair = details.get('columns', [details.get('source_column'), details.get('target_column')])
            try:
                definition = validate_definition({'schema_version': 1, 'name': 'Imported relation ' + relation['id'],
                    'source': left, 'target': right, 'keys': [{'source': pair[0], 'target': pair[1]}],
                    'cardinality': details.get('cardinality', 'unknown'),
                    'provenance': {'ref': 'legacy.relation:' + relation['id'], 'method': 'declared'}})
            except (ValueError, TypeError, IndexError):
                complete = False
        snapshots = [{'table': 'relations', 'row': relation}]
        identifier = 'legacy-join:' + relation['id']
        if identifier in definition_by_id:
            definition, history, complete = linked_definition(identifier)
            snapshots.extend(history)
            left, right = definition['source'], definition['target']
            for key in ('source', 'target'):
                try:
                    sources.append(parse_resource(definition[key])[0])
                except ValueError:
                    sources.append(source(resources[definition[key]]['source'])
                        if definition[key] in resources else '__legacy_unresolved_source__')
        attach('relations', relation, kind='relation', content=definition, scope={'source': left, 'target': right},
            sources=sources, complete=complete, snapshot=snapshots)
    for relation in definitions:
        observed=relation['id'].startswith('observation:')
        if relation['id'] in claimed_definitions or observed and not include_observed_relations:
            continue
        definition, snapshots, complete = linked_definition(relation['id'])
        sources = []
        try:
            definition = validate_definition(definition)
            sources = [parse_resource(definition[key])[0] for key in ('source', 'target')]
        except ValueError:
            complete = False
            sources = ['__legacy_unresolved_source__']
        attach('relation_definitions', relation, kind='relation', content=definition,
            scope={key: definition[key] for key in ('source', 'target')}, sources=sources, complete=complete,
            snapshot=snapshots)
        if observed:result[-1]['observed_only']=True
    return sorted(result, key=lambda item: (item['legacy_kind'], item['legacy_id']))


def inventory(service, *, include_observed_relations=False, context=None):
    ctx = _operator(service, context)
    with service._db(ctx) as db:
        records = _records(db, {}, include_observed_relations=include_observed_relations)
        mapped = {(row['legacy_kind'], row['legacy_id']) for row in db.execute('SELECT * FROM knowledge_legacy_map')}
    return {'items': [{'legacy_kind': row['legacy_kind'], 'legacy_id': row['legacy_id'],
        'kind': row['kind'], 'sources': row['sources'], 'original_hash': row['original_hash'],
        'created_by': row['created_by'], 'complete': row['complete'], 'observed_only':row.get('observed_only',False),
        'imported': (row['legacy_kind'], row['legacy_id']) in mapped} for row in records],
        'total': len(records), 'inventory_hash': digest([row['original_hash'] for row in records])}


def import_legacy(service, *, idempotency_key, source_map=None, actor_map=None, proof_verifier=None,
                  include_observed_relations=False, context=None):
    ctx = _operator(service, context)
    _text(idempotency_key, 'migration idempotency key', 256)
    source_map, actor_map = source_map or {}, actor_map or {}
    for mapping in (source_map, actor_map):
        if not isinstance(mapping, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                or not k or not v or len(k) > 512 or len(v) > 512 for k, v in mapping.items()):
            raise KnowledgeError('knowledge_legacy_invalid_mapping', 'Migration mappings must be explicit identities.')
    if proof_verifier is not None and not callable(proof_verifier):
        raise KnowledgeError('knowledge_legacy_proof_invalid', 'A receipt verifier must be trusted backend code.')
    with service._db(ctx, write=True) as db:
        records = _records(db, source_map, include_observed_relations=include_observed_relations)
        unmapped = {(row['legacy_kind'], row['legacy_id']): row for row in _records(db, {},
            include_observed_relations=include_observed_relations)} if source_map else {}
        inputs={'records':[row['original_hash'] for row in records],'sources':source_map,'actors':actor_map}
        if include_observed_relations:inputs['include_observed_relations']=True
        fingerprint = digest(inputs)
        receipt = db.execute('''SELECT * FROM knowledge_receipts WHERE tenant_id=? AND workspace_id=?
            AND actor_id=? AND idempotency_key=?''', (ctx.tenant_id, ctx.workspace_id, ctx.actor_id, idempotency_key)).fetchone()
        if receipt:
            if receipt['operation'] != 'legacy_import' or receipt['fingerprint'] != fingerprint:
                raise KnowledgeError('idempotency_conflict', 'The legacy inventory changed; use a new reviewed migration operation.', 409)
            return dict(json.loads(receipt['result_json']), replayed=True)
        result = {'created': 0, 'revised': 0, 'unchanged': 0, 'personal': 0, 'historical': 0,
            'certified': 0, 'items': [], 'inventory_hash': fingerprint, 'cutover_ready': True}
        for record in records:
            previous = db.execute('SELECT object_id FROM knowledge_legacy_map WHERE legacy_kind=? AND legacy_id=?',
                (record['legacy_kind'], record['legacy_id'])).fetchone()
            mapped_actor = actor_map.get(record['legacy_kind'] + ':' + record['legacy_id']) or actor_map.get(record['created_by'])
            requester = mapped_actor or 'legacy-unassigned:' + digest([record['legacy_kind'], record['legacy_id']])[:24]
            original_scope = unmapped.get((record['legacy_kind'], record['legacy_id']))
            proof = None
            if proof_verifier is not None:
                try:
                    proof = proof_verifier(dict(original_scope or record))
                except Exception:
                    raise KnowledgeError('knowledge_legacy_proof_failed', 'The historical acceptance receipt could not be verified.', 409) from None
            if proof is not None and (not isinstance(proof, dict) or not mapped_actor
                    or proof.get('actor_id') != mapped_actor or proof.get('original_hash') != record['original_hash']
                    or not isinstance(proof.get('receipt_id'), str) or not proof['receipt_id']):
                raise KnowledgeError('knowledge_legacy_proof_invalid', 'The receipt does not prove this exact content, scope and requester.', 409)
            remapped_scope = original_scope is not None and (
                record['scope'] != original_scope['scope'] or record['sources'] != original_scope['sources'])
            accepted = bool(proof and record['complete'] and not remapped_scope and not record.get('observed_only'))
            legacy = {'kind': record['legacy_kind'], 'id': record['legacy_id'], 'original_hash': record['original_hash'],
                'snapshots': record['snapshots'], 'original_ids': record['original_ids'],
                'review_required': not accepted, 'original_author': record['created_by'],
                'acceptance_receipt': proof, 'complete': record['complete'], 'source_mapping': source_map,
                'observed_only':record.get('observed_only',False),
                'review_reason': 'technical_observation_requires_review' if record.get('observed_only') else
                    'source_scope_changed' if remapped_scope else 'exact_acceptance_required' if not proof else
                    'complete_definition_required' if not record['complete'] else ''}
            if previous:
                row = service._row(db, previous['object_id'], ctx)
                old = service._version(db, row['latest_version_id'])
                previous_legacy = service._legacy(old)
                if (previous_legacy and previous_legacy['original_hash'] == record['original_hash']
                        and previous_legacy.get('source_mapping', {}) == source_map
                        and row['requester_id'] == requester and (old['acceptance'] == 'accepted') == accepted):
                    result['unchanged'] += 1
                    accepted = old['acceptance'] == 'accepted'
                    result['personal' if accepted else 'historical'] += 1
                    result['cutover_ready'] = result['cutover_ready'] and accepted
                    result['items'].append({'id': row['id'], 'legacy_kind': record['legacy_kind'],
                        'legacy_id': record['legacy_id'], 'status': 'personal' if accepted else 'historical'})
                    continue
                if row['requester_id'] != requester:
                    raise KnowledgeError('knowledge_legacy_requester_immutable',
                        'A new verified requester requires a separate linked object; historical ownership cannot be rewritten.', 409)
                parent = row['latest_version_id']
                result['revised'] += 1
            else:
                identifier = 'legacy:' + digest([ctx.tenant_id, ctx.workspace_id, record['legacy_kind'], record['legacy_id']])[:40]
                created = now()
                statement='''INSERT INTO knowledge_objects
                    (id,tenant_id,workspace_id,kind,requester_id,session_id,task_id,latest_version_id,
                    state_revision,policy_revision,lifecycle,created_at,updated_at)
                    VALUES(?,?,?,?,?,'','','',1,1,?,?,?)'''
                parameters=(identifier, ctx.tenant_id, ctx.workspace_id, record['kind'], requester,
                    'active' if accepted else 'archived', created, created)
                if getattr(db,'is_postgres',False):
                    # Do not request an implicit RETURNING rowid here. The
                    # read policy's STABLE lookup cannot see a historical row
                    # until this INSERT statement has completed. The unchanged
                    # operator INSERT policy remains the admission authority.
                    from sqlalchemy import text
                    for index in range(len(parameters)):
                        statement=statement.replace('?',':p'+str(index),1)
                    db.execute(text(statement),{'p'+str(index):value for index,value in enumerate(parameters)})
                else:db.execute(statement,parameters)
                # Preserve the old source-scoped consultation surface. This is
                # an explicitly historical lane, never certified exploitation.
                db.execute('INSERT INTO knowledge_policies VALUES(?,?,?,?,?)',
                    (identifier, 1, canonical({'consult': ['*'], 'exploit': []}), ctx.actor_id, created))
                row = {'id': identifier, 'state_revision': 0, 'policy_revision': 1,
                    'requester_id': requester, 'session_id': '', 'latest_version_id': ''}
                parent = None
                result['created'] += 1
            value = {'kind': record['kind'], 'content': record['content'], 'scope': record['scope'],
                'sources': record['sources'], 'category': record['category'], 'provenance': {'legacy_import': legacy}}
            if record['kind'] == 'relation' and not record['complete']:
                # Incomplete definitions are kept byte-for-byte in the immutable
                # snapshot, not passed through the executable relation compiler.
                vid = uuid4().hex
                db.execute('INSERT INTO knowledge_versions VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (vid, row['id'], digest(value), parent, record['category'], canonical(record['content']),
                     canonical(record['scope']), canonical(record['sources']), canonical(value['provenance']), ctx.actor_id, now()))
                db.execute("INSERT INTO knowledge_version_states(version_id,acceptance,certification,reason) VALUES(?,'proposed','none','')", (vid,))
            else:
                vid = service._add_version(db, row['id'], value, ctx.actor_id, parent)
            if accepted:
                db.execute('''UPDATE knowledge_version_states SET acceptance='accepted',certification='pending',
                    accepted_by=?,accepted_at=? WHERE version_id=?''', (requester, now(), vid))
            state_revision = max(row['state_revision'] + 1, 1)
            db.execute('''UPDATE knowledge_objects SET latest_version_id=?,personal_version_id=?,lifecycle=?,
                state_revision=?,updated_at=? WHERE id=?''',
                (vid, vid if accepted else row.get('personal_version_id'),
                 'active' if accepted or row.get('personal_version_id') else 'archived', state_revision, now(), row['id']))
            row = service._row(db, row['id'], ctx)
            for original in record['original_ids']:
                db.execute('INSERT INTO knowledge_legacy_map VALUES(?,?,?) ON CONFLICT(legacy_kind,legacy_id) DO NOTHING',
                    (original['table'], original['id'], row['id']))
            service._event(db, ctx, row, 'legacy_imported', vid)
            result['personal' if accepted else 'historical'] += 1
            result['cutover_ready'] = result['cutover_ready'] and accepted
            result['items'].append({'id': row['id'], 'legacy_kind': record['legacy_kind'],
                'legacy_id': record['legacy_id'], 'status': 'personal' if accepted else 'historical'})
        db.execute('INSERT INTO knowledge_receipts VALUES(?,?,?,?,?,?,?,?)',
            (ctx.tenant_id, ctx.workspace_id, ctx.actor_id, idempotency_key, 'legacy_import', fingerprint, canonical(result), now()))
        return result
