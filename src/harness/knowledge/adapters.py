"""Retained MCP names delegate to one governed service, never legacy writers."""
from __future__ import annotations

from .context import KnowledgeError


PROPOSAL_NAMES = frozenset({'knowledge.propose', 'data.annotate', 'legacy.doc_add', 'legacy.km_add', 'data.relate',
                            'legacy.quality_set_spof'})
HUMAN_ONLY_NAMES = frozenset({'data.confirm', 'legacy.doc_confirm', 'legacy.doc_delete', 'legacy.km_delete'})
READ_NAMES = frozenset({'knowledge.lookup', 'legacy.doc_lookup', 'legacy.doc_search',
                        'legacy.doc_search_batch', 'legacy.km_lookup', 'legacy.km_list', 'legacy.km_stats', 'legacy.km_find_path'})


def intercept_model_call(service, name, arguments, *, idempotency_key='', context=None, data_service=None):
    """Return ``(handled, data)`` for a trusted runtime capability adapter.

    The outer runtime still owns call idempotence, journalling and permission
    checks. The catalogue's receipt closes the crash window between its commit
    and that outer journal. Human acceptance and certification have no MCP route.
    """
    if name not in PROPOSAL_NAMES | HUMAN_ONLY_NAMES | READ_NAMES:
        return False, None
    ctx = service._context(context)
    if ctx.caller != 'model':
        raise KnowledgeError('knowledge_model_context_required', 'This adapter is reserved for authenticated model calls.', 403)
    args = dict(arguments)
    for_proposal = args.pop('for_proposal', False)
    if type(for_proposal) is not bool:
        raise KnowledgeError('knowledge_invalid', 'for_proposal must be a boolean.')
    if for_proposal and name not in READ_NAMES - {'legacy.km_stats', 'legacy.km_find_path'}:
        raise KnowledgeError('knowledge_invalid', 'This call does not support proposal discovery.')
    if name == 'legacy.doc_search_batch':
        if not for_proposal:
            return False, None
        rows = []
        for query in args['queries']:
            values = dict(args, **({'query': query} if isinstance(query, str) else query))
            values.pop('queries', None)
            values.pop('label', None)
            values['for_proposal'] = True
            handled, data = intercept_model_call(service, 'legacy.doc_search', values,
                idempotency_key=idempotency_key, context=ctx, data_service=data_service)
            rows.append({'query': values.get('query', ''), 'result': data})
        return True, {'results': rows, 'purpose': 'duplicate_prevention_only', 'business_acceptance': False}
    if name in HUMAN_ONLY_NAMES or name == 'legacy.km_add' and args.get('action'):
        raise KnowledgeError('knowledge_human_decision_required',
            'Use the requester or steward screen for human knowledge decisions.', 403)
    if name == 'knowledge.propose':
        return True, service.propose(**args, idempotency_key=idempotency_key, context=ctx)
    presentation = {key: args.pop(key) for key in ('title', 'summary', 'evidence', 'novelty_reason', 'compared_versions') if key in args}
    if name == 'legacy.quality_set_spof':
        from harness.data.sources import resource_id
        scope = {'scope': 'table', 'source': args['db'], 'namespace': args['schema_name'],
            'resource': resource_id(args['db'], args['schema_name'], args['table_name'])}
        dependents = args.get('dependents', 0)
        if type(dependents) is not int or dependents < 0:
            raise KnowledgeError('knowledge_invalid', 'Le nombre de dépendants doit être positif ou nul.')
        presentation.setdefault('title', 'Criticité métier : ' + args['table_name'])
        return True, service.propose(kind='annotation', content=args['impact'], category='warning',
            scope=scope, provenance={'origin': name, 'criticality': {'kind': 'spof',
                'dependents': dependents, 'declaration': dict(args)}},
            idempotency_key=idempotency_key, context=ctx, **presentation)
    if name in ('data.annotate', 'legacy.doc_add'):
        from harness.data.sources import resource_id
        if name == 'data.annotate':
            if args.get('confirmed'):
                raise KnowledgeError('knowledge_human_decision_required', 'A proposal cannot include acceptance.', 403)
            scope = {'resource': args['resource']}
            if 'data_scope' in args:
                value = args['data_scope']
                if not isinstance(value, dict) or set(value)-{'conditions','column'}:
                    raise KnowledgeError('knowledge_scope_invalid', 'Use the closed data_scope contract.')
                scope.update(value, scope='data')
            content, category = args['text'], args.get('kind', 'tip')
            provenance = args.get('provenance')
        else:
            kind = args.get('scope')
            if kind not in ('schema', 'table', 'column', 'data'):
                raise KnowledgeError('knowledge_invalid', 'Unknown historical annotation scope.')
            scope = {'scope': kind, 'source': args['db'], 'namespace': args['schema_name']}
            if kind != 'schema':
                scope['resource'] = resource_id(args['db'], args['schema_name'], args['table_name'])
                if kind == 'column' or kind == 'data' and args.get('column_name'):
                    if not args.get('column_name'):
                        raise KnowledgeError('knowledge_invalid', 'A column annotation requires its column.')
                    scope['column'] = args['column_name']
                if kind == 'data':
                    scope['conditions'] = args.get('conditions')
            if kind != 'data' and 'conditions' in args:
                raise KnowledgeError('knowledge_scope_invalid', 'Population conditions require scope=data.')
            content, category = args['content'], args['category']
            provenance = {'origin': name, 'source': args.get('source', 'user')}
        return True, service.propose(kind='annotation', content=content, category=category,
            scope=scope, provenance=provenance, idempotency_key=idempotency_key, context=ctx, **presentation)
    if name in ('legacy.km_add', 'data.relate'):
        if 'retain_existing' in args:
            if set(args)!={'assistance_id','retain_existing'} or presentation:
                raise KnowledgeError('knowledge_retention_invalid','La décision conserve le contrôle préparé ; ne mélangez pas décision et proposition.')
            return True,service.retain_existing(args['assistance_id'],args['retain_existing'],
                idempotency_key=idempotency_key,context=ctx)
        if 'assistance_id' in args:
            if set(args) != {'assistance_id'} or 'evidence' in presentation:
                raise KnowledgeError('knowledge_assistance_invalid', 'Le contrôle préparé conserve sa définition et ses preuves exactes.')
            return True, service.propose_assisted(args['assistance_id'], idempotency_key=idempotency_key,
                context=ctx, **presentation)
        from harness.data.sources import resource_id
        if 'definition' in args:
            definition = args['definition']
        elif name == 'legacy.km_add':
            if args.get('is_scd2'):
                raise KnowledgeError('knowledge_complete_relation_required',
                    'Provide the complete temporal relation; an SCD2 flag does not define its validity rule.')
            definition = {'schema_version': 1, 'name': args['source_table'] + ' → ' + args['target_table'],
                'source': resource_id(args.get('source_db', 'dwh'), args['source_schema'], args['source_table']),
                'target': resource_id(args.get('target_db', 'dwh'), args['target_schema'], args['target_table']),
                'keys': [{'source': args['source_column'], 'target': args['target_column']}],
                'cardinality': args['cardinality'], 'description': '\n'.join(
                    value for value in (args.get('context', ''), args.get('notes', '')) if value),
                'provenance': {'ref': 'legacy.km_add', 'method': 'declared'}}
        else:
            if args.get('kind') != 'join':
                raise KnowledgeError('knowledge_complete_relation_required', 'Business KM accepts complete relations; lineage uses connector observations.')
            details = args.get('details') or {}
            from harness.data.relation_compatibility import is_simple_pair
            if not is_simple_pair(details):
                raise KnowledgeError('knowledge_complete_relation_required', 'Provide the complete relation without dropping its conditions.')
            pair = details.get('columns', [details.get('source_column'), details.get('target_column')])
            if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(v, str) and v for v in pair):
                raise KnowledgeError('knowledge_invalid', 'A relation requires exact keys.')
            definition = {'schema_version': 1, 'name': 'Declared relation', 'source': args['source'], 'target': args['target'],
                'keys': [{'source': pair[0], 'target': pair[1]}], 'cardinality': details.get('cardinality', 'unknown'),
                'provenance': {'ref': args.get('provenance') or 'data.relate', 'method': 'declared'}}
        provenance = {'origin': name, 'declaration': args}
        if ctx.verification_origin:
            target=ctx.verification_target
            if target is None:
                raise KnowledgeError('knowledge_verification_refresh_required','Relancez ce réexamen.',409)
            if args.get('relation_id') and args['relation_id']!=target.object_id:
                raise KnowledgeError('knowledge_verification_scope_mismatch','A reassessment cannot target another relation.',409)
            if args.get('expected_revision') and args['expected_revision']!=target.revision:
                raise KnowledgeError('knowledge_revision_conflict','Use the exact initial verification version.',409)
            return True,service.propose(kind='relation',content=definition,scope={},provenance=provenance,
                idempotency_key=idempotency_key,context=ctx, **presentation)
        if args.get('relation_id'):
            current = service.get(args['relation_id'], context=ctx)
            if args.get('expected_revision') != current['revision']:
                raise KnowledgeError('knowledge_revision_conflict', 'Review the exact relation version before revision.', 409)
            return True, service.revise(current['id'], content=definition, scope={}, provenance=provenance,
                expected_revision=current['state_revision'], version_id=current['version_id'],
                idempotency_key=idempotency_key, context=ctx, **presentation)
        return True, service.propose(kind='relation', content=definition, scope={},
            provenance=provenance, idempotency_key=idempotency_key, context=ctx, **presentation)
    if name == 'knowledge.lookup':
        result = service.list(**args, purpose='consult' if for_proposal and not ctx.shared else 'exploit', context=ctx)
        if for_proposal:
            service._require(ctx, 'knowledge.propose', caller='model')
            from .comparison import discovery_item
            result['items'] = [discovery_item(item, ctx) for item in result['items']
                if item['requester_id'] == ctx.actor_id or item['status'] == 'certified']
            result.update(purpose='duplicate_prevention_only', exploitable=False)
        return True, result
    if name == 'legacy.km_find_path':
        if data_service is None or not args.get('source') or not args.get('target'):
            raise KnowledgeError('knowledge_qualified_scope_required', 'Paths require exact source and target dataset identifiers.')
        return True, data_service.relationships.paths(args['source'], args['target'],
            max_depth=args.get('max_depth', 4), limit=args.get('limit', 20))
    kind = 'annotation' if name.startswith('legacy.doc_') else 'relation'
    if args.get('relation_id'):
        item = service.get(args['relation_id'], purpose='consult' if for_proposal and not ctx.shared else 'exploit', context=ctx)
        if args.get('revision') and args['revision'] != item['revision']:
            raise KnowledgeError('knowledge_not_found', 'The authorized relation version is unavailable.', 404)
        if for_proposal:
            service._require(ctx, 'knowledge.propose', caller='model')
            from .comparison import discovery_item
            item = discovery_item(item, ctx)
        return True, item
    # Legacy callers may request all rows, so do not truncate silently at the
    # first modern page. All filtering happens before any count is returned.
    items, cursor = [], ''
    if for_proposal:
        service._require(ctx, 'knowledge.propose', caller='model')
    while True:
        page = service.list(kind=kind, purpose='consult' if for_proposal and not ctx.shared else 'exploit', q=args.get('query', args.get('q', '')),
            limit=200, cursor=cursor, context=ctx)
        items.extend(page['items'])
        cursor = page['next_cursor']
        if not cursor:
            break
    from harness.data.sources import parse_resource
    def matches(item):
        scope = item['scope']
        if kind == 'annotation':
            if args.get('scope') and scope.get('scope', 'column' if scope.get('column') else 'table') != args['scope']:
                return False
            if scope.get('resource'):
                db, namespace, table = parse_resource(scope['resource'])
            else:
                db, namespace, table = scope.get('source'), scope.get('namespace'), ''
            return (not args.get('db') or db == args['db']) and (
                not args.get('schema_name') or namespace == args['schema_name']) and (
                not args.get('table_name') or not table or table == args['table_name']) and (
                not args.get('column_name') or not scope.get('column') or scope['column'] == args['column_name'])
        definition = item['content']
        endpoints = [parse_resource(definition[key]) for key in ('source', 'target')]
        for index, side in enumerate(('source', 'target')):
            if args.get(side) and args[side] != definition[side]:
                return False
            if args.get(side + '_table') and args[side + '_table'] != endpoints[index][2]:
                return False
            if args.get(side + '_schema') and args[side + '_schema'] != endpoints[index][1]:
                return False
        return not args.get('schema') or any(endpoint[1] == args['schema'] for endpoint in endpoints)
    items = [item for item in items if matches(item)]
    if for_proposal:
        from .comparison import discovery_item
        items = [discovery_item(item, ctx) for item in items
                 if item['requester_id'] == ctx.actor_id or item['status'] == 'certified']
    if name == 'legacy.km_stats':
        counts = {}
        for item in items:
            cardinality = item['content']['cardinality']
            counts[cardinality] = counts.get(cardinality, 0) + 1
        return True, {'total': len(items), 'by_cardinality': counts}
    return True, {'items': items, 'total': len(items), 'next_cursor': '',
                  **({'purpose': 'duplicate_prevention_only', 'exploitable': False} if for_proposal else {})}
