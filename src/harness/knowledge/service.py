"""Canonical KM lifecycle, permissions and transactional publication outbox."""
from __future__ import annotations

import base64
from copy import deepcopy
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from uuid import uuid4

from .context import KnowledgeContext, KnowledgeError, apply_context, current_context


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise KnowledgeError('knowledge_invalid', 'Knowledge must be portable JSON.') from None


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def _text(value, name, maximum=65536, empty=False):
    if (not isinstance(value, str) or len(value) > maximum or '\x00' in value
            or not empty and not value.strip()):
        raise KnowledgeError('knowledge_invalid', f'Invalid {name}.')
    return value


def validate_policy(policy):
    if not isinstance(policy, dict) or set(policy) != {'consult', 'exploit'}:
        raise KnowledgeError('knowledge_invalid_policy', 'A policy requires consult and exploit audiences.')
    result = {}
    for action in ('consult', 'exploit'):
        audience = policy[action]
        if (not isinstance(audience, list) or len(audience) > 1024
                or any(not isinstance(v, str) or not v or len(v) > 512
                       or any(ord(c) < 32 for c in v) for v in audience)):
            raise KnowledgeError('knowledge_invalid_policy', 'Policy audiences must contain explicit user identifiers or *.')
        result[action] = sorted(set(audience))
    # An exploitation grant cannot silently confer consultation.
    if '*' not in result['consult'] and not set(result['exploit']) <= set(result['consult']):
        raise KnowledgeError('knowledge_invalid_policy', 'Exploitation also requires consultation.')
    return result


class KnowledgeService:
    """The caller owns the connection factory and installs a trusted actor context.

    No constructor DDL, implicit source call or model invocation. ``revalidate``
    can synchronously refresh the context from the product authority; a changed
    grant revision fences an in-flight operation instead of trusting an outbox.
    """

    def __init__(self, connect_factory, *, context_provider=current_context,
                 resource_resolver=None, revalidate=None, audience_check=None, execution_domain_resolver=None,
                 temporal_normalization_resolver=None):
        self.connect_factory = connect_factory
        self.context_provider = context_provider
        self.resource_resolver = resource_resolver
        self.revalidate = revalidate
        self.audience_check = audience_check
        self.execution_domain_resolver = execution_domain_resolver
        self.temporal_normalization_resolver=temporal_normalization_resolver

    def _context(self, context=None):
        ctx = context if context is not None else self.context_provider()
        if not isinstance(ctx, KnowledgeContext):
            raise KnowledgeError('knowledge_context_required', 'Authenticated knowledge context is required.', 403)
        if self.revalidate is not None:
            checked = self.revalidate(ctx)
            if checked is not None:
                if not isinstance(checked, KnowledgeContext):
                    raise KnowledgeError('knowledge_authority_unavailable', 'Knowledge authority could not be verified.', 503)
                ctx = checked
        return ctx

    def _recheck(self, ctx):
        checked = self._context(ctx)
        if (checked.tenant_id, checked.workspace_id, checked.actor_id, checked.sources,
                checked.permissions, checked.authz_revision, checked.shared,checked.verification_origin,
                checked.verification_target) != (
                ctx.tenant_id, ctx.workspace_id, ctx.actor_id, ctx.sources, ctx.permissions, ctx.authz_revision, ctx.shared,
                ctx.verification_origin,ctx.verification_target):
            raise KnowledgeError('knowledge_authority_changed', 'Your permissions changed; refresh before retrying.', 409)

    @staticmethod
    def _require(ctx, permission, *, caller=None):
        if not ctx.allows(permission) or caller is not None and ctx.caller != caller:
            raise KnowledgeError('knowledge_permission_denied', 'This knowledge action is not authorized.', 403)

    @contextmanager
    def _db(self, ctx, *, write=False):
        with self.connect_factory() as db:
            if getattr(db, 'is_postgres', False):
                # All values are trusted adapter context, never model arguments.
                apply_context(db, ctx)
                if write and hasattr(db, 'lock_resources'):
                    db.lock_resources([('knowledge', ctx.tenant_id + ':' + ctx.workspace_id)])
            elif not db.in_transaction:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
            self._recheck(ctx)

    @staticmethod
    def _row(db, identifier, ctx):
        row = db.execute('SELECT * FROM knowledge_objects WHERE id=? AND tenant_id=? AND workspace_id=?',
                         (identifier, ctx.tenant_id, ctx.workspace_id)).fetchone()
        if row is None:
            raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
        return dict(row)

    @staticmethod
    def _version(db, identifier):
        row = db.execute('''SELECT v.*,s.acceptance,s.certification,s.accepted_by,s.accepted_at,
            s.certified_by,s.certified_at,s.reason FROM knowledge_versions v
            JOIN knowledge_version_states s ON s.version_id=v.id WHERE v.id=?''', (identifier,)).fetchone()
        if row is None:
            raise KnowledgeError('knowledge_not_found', 'Knowledge version not found.', 404)
        return dict(row)

    @staticmethod
    def _policy(db, row):
        policy = db.execute('SELECT policy_json FROM knowledge_policies WHERE object_id=? AND revision=?',
                            (row['id'], row['policy_revision'])).fetchone()
        if policy is None:
            raise KnowledgeError('knowledge_integrity', 'Knowledge policy is missing.', 409)
        return json.loads(policy['policy_json'])

    @staticmethod
    def _source_allowed(version, ctx):
        return set(json.loads(version['sources_json'])) <= ctx.sources

    @staticmethod
    def _legacy(version):
        provenance = json.loads(version['provenance_json'])
        return provenance.get('legacy_import') if isinstance(provenance, dict) else None

    @staticmethod
    def _origin(row, version=None):
        original = {'session_id': row.get('session_id', ''), 'task_id': row.get('task_id', '')}
        provenance = json.loads(version['provenance_json']) if version is not None else None
        origin = provenance.get('_harness_origin') if isinstance(provenance, dict) else None
        if (isinstance(origin, dict) and all(isinstance(origin.get(key), str) and origin[key]
                for key in ('session_id', 'task_id'))):
            return {key: origin[key] for key in ('session_id', 'task_id')}
        return original

    def _can(self, row, version, policy, ctx, purpose='consult'):
        if not self._source_allowed(version, ctx):
            return False
        own = row['requester_id'] == ctx.actor_id
        active = row['lifecycle'] == 'active'
        personal = (own and not ctx.shared and version['acceptance'] == 'accepted'
                    and row['personal_version_id'] == version['id'] and active)
        published = (active and row['published_version_id'] == version['id']
                     and version['certification'] == 'certified')
        audience = lambda key: '*' in policy[key] or ctx.actor_id in policy[key]
        consult = ctx.allows('knowledge.consult')
        legacy = self._legacy(version)
        if purpose == 'exploit':
            allowed = consult and (personal and ctx.allows('knowledge.exploit.personal')
                or published and audience('consult') and audience('exploit')
                and ctx.allows('knowledge.exploit.certified'))
            return allowed and (self.audience_check is None or not ctx.shared
                or self.audience_check(row, version, policy, ctx))
        if purpose == 'history':
            return consult and (own and version['acceptance'] == 'accepted'
                or version['certification'] == 'certified' and audience('consult'))
        if purpose == 'review':
            return ctx.caller == 'human' and ctx.allows('knowledge.review') and (version['acceptance'] == 'accepted' and active
                or bool(legacy and legacy.get('review_required')))
        if purpose != 'consult':
            raise KnowledgeError('knowledge_invalid', 'Unknown knowledge usage purpose.')
        if own and (consult or version['acceptance'] in ('proposed', 'refused')
                    and (ctx.allows('knowledge.propose') or ctx.allows('knowledge.accept'))):
            return True
        if legacy and legacy.get('review_required'):
            return ctx.caller == 'human' and ctx.allows('knowledge.review') or consult and audience('consult')
        if version['certification'] == 'certified' and consult and audience('consult'):
            return True
        # Review is a purpose-limited exception, never an exploitation grant.
        return ctx.caller == 'human' and ctx.allows('knowledge.review') and version['acceptance'] == 'accepted'

    def _select(self, db, row, ctx, *, version_id='', purpose='consult', view='all'):
        if version_id:
            version = self._version(db, version_id)
            if version['object_id'] != row['id']:
                raise KnowledgeError('knowledge_not_found', 'Knowledge version not found.', 404)
            return version
        if purpose == 'exploit':
            candidates = [row['personal_version_id']] if row['requester_id'] == ctx.actor_id and not ctx.shared else []
            candidates.append(row['published_version_id'])
            policy = self._policy(db, row)
            for candidate in candidates:
                if candidate:
                    version = self._version(db, candidate)
                    if self._can(row, version, policy, ctx, 'exploit'):
                        return version
            selected = None
        elif purpose == 'review' or view == 'review':
            selected = row['personal_version_id'] or row['latest_version_id']
        elif view == 'certified':
            selected = row['published_version_id']
        elif view == 'personal':
            selected = row['personal_version_id'] if row['requester_id'] == ctx.actor_id else None
        elif row['requester_id'] == ctx.actor_id:
            selected = row['latest_version_id']
        elif row['published_version_id']:
            selected = row['published_version_id']
        elif ctx.allows('knowledge.review'):
            selected = row['personal_version_id'] or row['latest_version_id']
        else:
            latest = self._version(db, row['latest_version_id'])
            selected = latest['id'] if self._legacy(latest) else None
        if selected is None:
            raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
        return self._version(db, selected)

    def _dto(self, db, row, version, ctx, *, purpose='consult'):
        policy = self._policy(db, row)
        if not self._can(row, version, policy, ctx, purpose):
            raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
        latest = version['id'] == row['latest_version_id']
        personal = version['id'] == row['personal_version_id']
        published = version['id'] == row['published_version_id'] and version['certification'] == 'certified'
        legacy = self._legacy(version)
        historical_import = bool(legacy and legacy.get('review_required'))
        if historical_import:
            status = 'historical'
        elif row['lifecycle'] != 'active':
            status = row['lifecycle']
        elif published:
            status = 'certified'
        elif personal and version['acceptance'] == 'accepted':
            status = 'personal'
        elif latest:
            status = 'refused' if version['acceptance'] == 'refused' else 'proposed'
        else:
            status = 'historical'
        own, human = row['requester_id'] == ctx.actor_id, ctx.caller == 'human'
        pending = latest and version['acceptance'] == 'proposed' and row['lifecycle'] == 'active' and not historical_import
        review = self._can(row, version, policy, ctx, 'review')
        model_read=self._can(row,version,policy,replace(ctx,caller='model'),'consult')
        from .cardinality import accepted_unknown, project as cardinality_projection
        completion = own and not historical_import and accepted_unknown(row, version) and ctx.allows('knowledge.propose')
        policy_heads = {row['personal_version_id'], row['published_version_id']} - {None}
        policy_version = version['id'] in policy_heads or not row['personal_version_id'] and latest
        policy_editable = (human and ctx.allows('knowledge.policy.manage') and policy_version
            and (version['acceptance'] == 'accepted' or bool(legacy))
            and all(self._source_allowed(self._version(db, head), ctx) for head in policy_heads))
        capabilities = {
            'can_accept': human and own and pending and ctx.allows('knowledge.accept'),
            'can_refuse': human and own and pending and ctx.allows('knowledge.accept'),
            'can_verify': human and latest and model_read and (own and pending or completion or historical_import and review
                and ctx.allows('knowledge.propose')) and ctx.allows('knowledge.accept') and ctx.allows('conversation.execute'),
            'can_certify': human and review and personal and not published and not historical_import
                and row['lifecycle'] == 'active' and version['acceptance'] == 'accepted'
                and ctx.allows('knowledge.certify'),
            'can_review': human and review,
            'can_edit_policy': policy_editable,
            'can_exploit': self._can(row, version, policy, ctx, 'exploit'),
            'can_revise': own and row['lifecycle'] == 'active' and ctx.allows('knowledge.propose'),
            'can_withdraw': human and review and published and row['lifecycle'] == 'active' and ctx.allows('knowledge.withdraw'),
            'can_archive': human and latest and row['lifecycle'] == 'active'
                and ctx.allows('knowledge.archive') and (own or review),
            'can_request_correction': human and row['lifecycle'] == 'active' and (
                own and ctx.allows('knowledge.accept') or review),
        }
        proposed_head = row['latest_version_id'] if own else None
        personal_head = row['personal_version_id'] if own else None
        if human and ctx.allows('knowledge.review'):
            if row['personal_version_id']:
                accepted_head = self._version(db, row['personal_version_id'])
                if self._source_allowed(accepted_head, ctx):
                    personal_head = accepted_head['id']
                    if accepted_head['id'] == row['latest_version_id']:
                        proposed_head = accepted_head['id']
        provenance = json.loads(version['provenance_json'])
        presentation = provenance.get('_harness_business', {}) if isinstance(provenance, dict) else {}
        presentation = presentation if isinstance(presentation, dict) else {}
        # Existing immutable versions remain readable in their original form.
        title = presentation.get('title', '')
        summary = presentation.get('summary', '')
        origin = self._origin(row, version)
        if not own and isinstance(provenance, dict):
            provenance.pop('_harness_origin', None)
        if not own and not (human and ctx.allows('knowledge.review')):
            provenance = {'method': 'historical' if historical_import else 'certified',
                          'sources': json.loads(version['sources_json'])}
        relation = ({'relation_cardinality': cardinality_projection(self, db, row, version, ctx, purpose=purpose)}
                    if row['kind'] == 'relation' else {})
        if relation:
            relation['relation_cardinality']['can_complete'] = (
                relation['relation_cardinality']['expected'] == 'unknown' and capabilities['can_verify']
                and ctx.allows('knowledge.propose'))
        return {
            **relation,
            'id': row['id'], 'kind': row['kind'], 'version_id': version['id'], 'revision': version['revision'],
            'state_revision': row['state_revision'], 'policy_revision': row['policy_revision'],
            'status': status, 'category': version['category'], 'content': json.loads(version['content_json']),
            'title': title if isinstance(title, str) else '',
            'summary': summary if isinstance(summary, str) else '',
            'scope': json.loads(version['scope_json']), 'sources': json.loads(version['sources_json']),
            'requester_id': row['requester_id'], 'certification_status': version['certification'],
            'acceptance_status': version['acceptance'], 'capabilities': capabilities,
            'session_id': origin['session_id'] if own else '', 'task_id': origin['task_id'] if own else '',
            'original_origin': {'session_id': row['session_id'], 'task_id': row['task_id']} if own else {},
            'created_at': row['created_at'], 'updated_at': row['updated_at'],
            'provenance': provenance, 'reason': version['reason'],
            'policy': policy, 'heads': {'proposed': proposed_head,
                'personal': personal_head, 'certified': row['published_version_id']},
            'dependency': {'id': row['id'], 'version_id': version['id'], 'revision': version['revision'],
                'policy_revision': row['policy_revision'], 'state_revision': row['state_revision'],
                'sources': json.loads(version['sources_json']), 'requester_id': row['requester_id'],
                'personal': not published},
            'legacy_review_required': historical_import,
        }

    def _ensure_visible(self, db, row, ctx):
        selected = self._select(db, row, ctx)
        self._dto(db, row, selected, ctx)

    def get(self, item_id, *, version_id='', purpose='consult', context=None):
        ctx = self._context(context)
        with self._db(ctx) as db:
            row = self._row(db, item_id, ctx)
            version = self._select(db, row, ctx, version_id=version_id, purpose=purpose)
            return self._dto(db, row, version, ctx, purpose=purpose)

    def list(self, *, view='all', kind='', status='', session_id='', limit=50, cursor='',
             purpose='consult', q='', category='', source='', requester_id='', steward_id='',
             created_after='', created_before='', scope='', sort='created_at', context=None):
        ctx = self._context(context)
        if view not in ('all', 'proposals', 'personal', 'certified', 'review', 'historical', 'personal_history'):
            raise KnowledgeError('knowledge_invalid', 'Unknown knowledge view.')
        if view == 'personal_history' and ctx.caller != 'human':
            raise KnowledgeError('knowledge_personal_history_denied', 'L’historique personnel est réservé à son utilisateur.', 403)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise KnowledgeError('knowledge_invalid', 'Knowledge page size must be between 1 and 200.')
        if kind and kind not in ('annotation', 'relation'):
            raise KnowledgeError('knowledge_invalid', 'Unknown knowledge kind.')
        for value in (q, category, source, session_id, status, requester_id, steward_id, scope):
            _text(value, 'knowledge filter', 1024, empty=True)
        if sort not in ('created_at', 'updated_at'):
            raise KnowledgeError('knowledge_invalid', 'Unknown knowledge sort order.')
        dates = []
        for value in (created_after, created_before):
            _text(value, 'date filter', 64, empty=True)
            try:
                parsed = datetime.fromisoformat(value.replace('Z', '+00:00')) if value else None
                if parsed is not None and parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                dates.append(parsed)
            except ValueError:
                raise KnowledgeError('knowledge_invalid', 'Dates must use ISO format.') from None
        fingerprint = digest([ctx.tenant_id, ctx.workspace_id, ctx.actor_id, sorted(ctx.sources),
            sorted(ctx.permissions), ctx.authz_revision, ctx.shared, view, kind, status, session_id, purpose,
            q, category, source, requester_id, steward_id, created_after, created_before, scope, sort])
        after = None
        if cursor:
            try:
                if len(cursor) > 2048:
                    raise ValueError()
                marker = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
                if (not isinstance(marker, list) or len(marker) != 3 or marker[2] != fingerprint
                        or not all(isinstance(v, str) for v in marker)):
                    raise ValueError()
                after = (marker[0], marker[1])
            except (ValueError, TypeError, UnicodeError):
                raise KnowledgeError('knowledge_cursor_invalid', 'Refresh the knowledge list after a permission or filter change.', 409) from None
        with self._db(ctx) as db:
            rows = db.execute('''SELECT * FROM knowledge_objects WHERE tenant_id=? AND workspace_id=?
                ORDER BY created_at DESC,id DESC''', (ctx.tenant_id, ctx.workspace_id)).fetchall()
            visible = []
            for raw in rows:
                row = dict(raw)
                if kind and row['kind'] != kind:
                    continue
                if requester_id and row['requester_id'] != requester_id:
                    continue
                created = datetime.fromisoformat(row['created_at'])
                if dates[0] and created < dates[0] or dates[1] and created > dates[1]:
                    continue
                if view in ('proposals', 'personal', 'personal_history') and row['requester_id'] != ctx.actor_id:
                    continue
                if view == 'historical' and row['lifecycle'] == 'active':
                    continue
                try:
                    version = self._select(db, row, ctx, purpose=purpose, view=view)
                    item = self._dto(db, row, version, ctx, purpose='review' if view == 'review' else purpose)
                except KnowledgeError as error:
                    if error.code == 'knowledge_not_found':
                        continue
                    raise
                if session_id and item['session_id'] != session_id:
                    continue
                if view == 'proposals' and item['status'] != 'proposed':
                    continue
                if view == 'review' and version['certification'] != 'pending' and not item['legacy_review_required']:
                    continue
                if status and item['status'] != status or category and item['category'] != category:
                    continue
                if source and source not in item['sources']:
                    continue
                if steward_id and version['certified_by'] != steward_id:
                    continue
                if scope and scope.casefold() not in canonical(item['scope']).casefold():
                    continue
                if q and q.casefold() not in canonical([item['title'], item['summary'], item['content'], item['scope'], item['category']]).casefold():
                    continue
                visible.append(item)
            total = len(visible)
            visible.sort(key=lambda item: (item[sort], item['id']), reverse=True)
            if after:
                visible = [v for v in visible if (v[sort], v['id']) < after]
            selected = visible[:limit]
            next_cursor = ''
            if len(visible) > limit:
                tail = selected[-1]
                next_cursor = base64.urlsafe_b64encode(canonical([tail[sort], tail['id'], fingerprint]).encode()).decode()
            return {'items': selected, 'next_cursor': next_cursor, 'total': total}

    @staticmethod
    def _scope_identity(kind,scope):
        if kind=='relation':return ('relation',scope.get('source'),scope.get('target'))
        if scope.get('scope')=='data':
            from .identity import scope_identity
            return tuple(scope_identity(scope))
        from harness.data.sources import parse_resource
        level=scope.get('scope') or ('column' if scope.get('column') else 'table')
        if level in ('source','schema'):
            if scope.get('resource') or scope.get('column'):
                raise KnowledgeError('knowledge_verification_scope_mismatch','Conflicting annotation scope.',409)
            return (level,scope.get('source'),scope.get('namespace') if level=='schema' else '')
        if level not in ('table','column'):
            raise KnowledgeError('knowledge_verification_scope_mismatch','Unknown annotation scope.',409)
        resource=scope.get('resource')
        source,namespace,_table=parse_resource(resource)
        if (any(scope.get(key,value)!=value for key,value in (('source',source),('namespace',namespace)))
                or level=='table' and scope.get('column') or level=='column' and not scope.get('column')):
            raise KnowledgeError('knowledge_verification_scope_mismatch','Conflicting annotation scope.',409)
        return (level,resource,scope.get('column') if level=='column' else '')

    def _normalize(self, kind, content, scope, category, provenance, ctx, *, title='', summary=None, evidence=None):
        target=ctx.verification_target
        if ctx.verification_origin and target is None:
            raise KnowledgeError('knowledge_verification_refresh_required',
                'Relancez ce réexamen pour conserver sa version initiale exacte.',409)
        if target is not None and kind!=target.kind:
            raise KnowledgeError('knowledge_verification_kind_mismatch','A reassessment must retain its knowledge kind.',409)
        if kind not in ('annotation', 'relation'):
            raise KnowledgeError('knowledge_invalid', 'Unknown knowledge kind.')
        if not isinstance(scope, dict) or len(canonical(scope).encode()) > 16384:
            raise KnowledgeError('knowledge_invalid', 'An explicit bounded object scope is required.')
        if kind == 'annotation':
            from harness.data.annotations import validate_category
            from .scopes import normalize_annotation_scope
            scope = normalize_annotation_scope(scope)
            category = category or 'tip'
            validate_category(category)
            content = _text(content, 'annotation content')
            if scope.get('scope') in ('schema', 'source'):
                source = _text(scope.get('source'), 'annotation source', 512)
                if scope['scope'] == 'schema':
                    _text(scope.get('namespace'), 'annotation namespace', 512)
                if source not in ctx.sources:
                    raise KnowledgeError('knowledge_source_denied', 'Knowledge scope exceeds your authorized sources.', 403)
                resources = []
            else:
                resources = [_text(scope.get('resource'), 'annotation resource', 4096)]
        else:
            from harness.relations import validate_definition
            content = validate_definition(content)
            if category:
                raise KnowledgeError('knowledge_invalid', 'Relations do not have an annotation category.')
            resources = [content['source'], content['target']]
            if any(scope.get(key, content[key]) != content[key] for key in ('source', 'target')):
                raise KnowledgeError('knowledge_invalid', 'Relation scope differs from its complete definition.')
            scope = dict(scope, source=content['source'], target=content['target'])
        if not isinstance(provenance, (str, dict, list)) or not provenance:
            raise KnowledgeError('knowledge_invalid', 'Explicit knowledge provenance is required.')
        if isinstance(provenance, dict) and 'legacy_import' in provenance:
            raise KnowledgeError('knowledge_invalid', 'Migration provenance is reserved for the explicit operator migration.')
        provenance = dict(provenance) if isinstance(provenance, dict) else {'evidence': provenance}
        provenance.pop('_harness_verification_origin',None)
        provenance.pop('_harness_business',None)
        provenance.pop('_harness_assistance',None)
        from .business_text import business_text, support
        presentation = business_text(kind, content, scope, category, ctx, title=title, summary=summary)
        if kind == 'annotation':
            content = presentation['summary']
        provenance['_harness_business'] = presentation
        if evidence is not None:
            provenance['support'] = support(evidence)
        # Model arguments and inherited metadata cannot select another origin.
        provenance['_harness_origin'] = {'session_id': ctx.session_id, 'task_id': ctx.task_id}
        if len(canonical([content, scope, provenance]).encode()) > 131072:
            raise KnowledgeError('knowledge_invalid', 'Knowledge exceeds its storage budget.')
        sources = {scope['source']} if kind == 'annotation' and scope.get('scope') in ('schema', 'source') else set()
        for identifier in resources:
            if self.resource_resolver is not None:
                resolved = self.resource_resolver(identifier)
                row = resolved[3] if isinstance(resolved, tuple) else resolved
                sources.add(row['source'])
            else:
                from harness.data.sources import parse_resource
                sources.add(parse_resource(identifier)[0])
        if not sources <= ctx.sources:
            raise KnowledgeError('knowledge_source_denied', 'Knowledge scope exceeds your authorized sources.', 403)
        if target is not None:
            if not sources<=set(target.sources):
                raise KnowledgeError('knowledge_source_denied','A reassessment cannot widen its original source scope.',403)
            if category!=target.category:
                raise KnowledgeError('knowledge_verification_category_mismatch',
                    'A reassessment must retain its annotation category.',409)
            original_scope=json.loads(target.scope_json)
            if (self._scope_identity(kind,scope)!=self._scope_identity(kind,original_scope)
                    or kind=='relation' and tuple(content[k] for k in ('source_role','target_role'))!=target.roles):
                raise KnowledgeError('knowledge_verification_scope_mismatch',
                    'A reassessment must retain its exact resource and relation roles.',409)
            # Equivalent legacy aliases retain the original DTO scope exactly.
            scope=original_scope
            provenance['_harness_verification_origin']={'id':target.object_id,'version_id':target.version_id,
                'revision':target.revision,'sources':list(target.sources)}
        value = {'kind': kind, 'content': content, 'scope': scope, 'category': category,
                 'sources': sorted(sources), 'provenance': provenance}
        return value

    @staticmethod
    def _expected(row, expected_revision, version_id='', selected=None):
        if type(expected_revision) is not int or expected_revision < 1:
            raise KnowledgeError('knowledge_invalid_revision', 'An exact state revision is required.')
        if row['state_revision'] != expected_revision or version_id and version_id != selected:
            raise KnowledgeError('knowledge_revision_conflict', 'Knowledge changed; review the current version.', 409)

    @staticmethod
    def _bump(db, row, **values):
        values = dict(values, state_revision=row['state_revision'] + 1, updated_at=now())
        keys = tuple(values)
        assignments = ','.join(key + '=?' for key in keys)
        cursor = db.execute(f'UPDATE knowledge_objects SET {assignments} WHERE id=? AND state_revision=?',
                            (*[values[k] for k in keys], row['id'], row['state_revision']))
        if cursor.rowcount != 1:
            raise KnowledgeError('knowledge_revision_conflict', 'Knowledge changed; review the current version.', 409)
        row.update(values)

    @staticmethod
    def _add_version(db, identifier, value, actor, parent=None):
        vid, created = uuid4().hex, now()
        if value['kind'] == 'relation':
            from harness.relations.models import definition_revision
            revision = definition_revision(value['content'])
        else:
            revision = digest(value)
        db.execute('''INSERT INTO knowledge_versions
            (id,object_id,revision,parent_version_id,category,content_json,scope_json,sources_json,provenance_json,created_by,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (vid, identifier, revision, parent, value['category'], canonical(value['content']),
             canonical(value['scope']), canonical(value['sources']), canonical(value['provenance']), actor, created))
        db.execute('''INSERT INTO knowledge_version_states
            (version_id,acceptance,certification,reason) VALUES(?,'proposed','none','')''', (vid,))
        return vid

    @staticmethod
    def _event(db, ctx, row, operation, version_id, payload=None, private_payload=None):
        eid, created = uuid4().hex, now()
        # Payload intentionally contains no candidate text or source names. A
        # consumer re-reads the canonical service with the recipient's identity.
        payload = {'id': row['id'], 'version_id': version_id, 'state_revision': row['state_revision'],
                   'policy_revision': row['policy_revision'], **(payload or {})}
        db.execute('INSERT INTO knowledge_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (eid, ctx.tenant_id, ctx.workspace_id, row['id'], ctx.actor_id, operation,
             row['state_revision'], version_id, str(ctx.authz_revision), canonical(dict(payload, **(private_payload or {}))), created))
        db.execute('''INSERT INTO knowledge_outbox
            (id,event_id,tenant_id,workspace_id,object_id,topic,payload_json,created_at)
            VALUES(?,?,?,?,?,?,?,?)''',
            (uuid4().hex, eid, ctx.tenant_id, ctx.workspace_id, row['id'], 'knowledge.' + operation,
             canonical(dict(payload, actor_id=ctx.actor_id, requester_id=row['requester_id'],
                 **KnowledgeService._origin(row, KnowledgeService._version(db, version_id) if version_id else None))), created))

    def _write(self, operation, payload, key, ctx, handler, *, replay_check=None):
        _text(key, 'idempotency key', 256)
        fingerprint = digest({'operation': operation, 'payload': payload})
        with self._db(ctx, write=True) as db:
            previous = db.execute('''SELECT * FROM knowledge_receipts
                WHERE tenant_id=? AND workspace_id=? AND actor_id=? AND idempotency_key=?''',
                (ctx.tenant_id, ctx.workspace_id, ctx.actor_id, key)).fetchone()
            if previous:
                if previous['operation'] != operation or previous['fingerprint'] != fingerprint:
                    raise KnowledgeError('idempotency_conflict', 'This key belongs to a different knowledge action.', 409)
                receipt = json.loads(previous['result_json'])
                receipt.pop('_harness_assisted_receipt',None)
                comparison_binding = receipt.pop('_harness_comparison_receipt',None)
                if replay_check is not None:replay_check(db,receipt)
                if receipt.get('outcome') == 'comparison_required':
                    self._require(ctx,'knowledge.propose',caller='model')
                    if (not isinstance(comparison_binding,dict) or not ctx.session_id
                            or comparison_binding.get('session_id')!=ctx.session_id
                            or not isinstance(comparison_binding.get('sources'),list)
                            or not comparison_binding['sources']
                            or not all(isinstance(source,str) and source for source in comparison_binding['sources'])
                            or not set(comparison_binding['sources'])<=ctx.sources):
                        raise KnowledgeError('knowledge_comparison_receipt_denied',
                            'La comparaison doit être préparée sous les droits actuels de cette conversation.',403)
                    # Replaying a preparation never commits an unseen proposal.
                    # Rebuild its private discovery under today's permissions.
                    from .comparison import candidates, discovery_item
                    _exact, similar = candidates(self, db, ctx, payload)
                    receipt = dict(receipt, candidates=[discovery_item(item, ctx) for item in similar],
                        compared_versions=[{'id':item['id'],'version_id':item['version_id']} for item in similar])
                    return dict(receipt, replayed=True)
                if receipt.get('outcome')=='retained_existing':
                    if operation!='retain_existing' or replay_check is None:
                        raise KnowledgeError('knowledge_retention_invalid','La décision doit être réautorisée.',409)
                    return dict(receipt,replayed=True)
                row = self._row(db, receipt['id'], ctx)
                version = self._version(db, receipt['version_id'])
                # A previously valid receipt is not a current authorization.
                current = self._dto(db, row, version, ctx)
                if ctx.shared and ctx.caller=='model' and operation in ('propose','reassess','revise'):
                    from .comparison import discovery_item
                    return dict(discovery_item(current,ctx),replayed=True,
                                outcome=receipt.get('outcome','proposal_recorded'),created=False)
                if 'relation_cardinality' in current:
                    receipt['relation_cardinality'] = current['relation_cardinality']
                return dict(receipt, replayed=True)
            receipt_input=deepcopy(payload) if isinstance(payload,dict) and '_assisted_request' in payload else None
            result = handler(db)
            if result.get('id') and result.get('version_id'):
                from .comparison import index_version
                indexed_row = self._row(db, result['id'], ctx)
                if indexed_row['requester_id'] == ctx.actor_id:
                    index_version(db, indexed_row, self._version(db, result['version_id']))
            stored=result
            if receipt_input is not None:
                stored=dict(result,_harness_assisted_receipt={'request':receipt_input['_assisted_request'],
                    'payload':receipt_input,'operation':operation,'session_id':ctx.session_id,'task_id':ctx.task_id})
            if result.get('outcome')=='comparison_required':
                sources=payload.get('sources') if isinstance(payload,dict) else None
                if (operation!='propose' or not ctx.session_id or not isinstance(sources,list) or not sources
                        or not all(isinstance(source,str) and source for source in sources)
                        or not set(sources)<=ctx.sources):
                    raise KnowledgeError('knowledge_comparison_receipt_denied',
                        'La comparaison exige des sources autorisées dans cette conversation.',403)
                stored=dict(stored,_harness_comparison_receipt={'schema_version':1,
                    'session_id':ctx.session_id,'sources':sources})
            db.execute('INSERT INTO knowledge_receipts VALUES(?,?,?,?,?,?,?,?)',
                (ctx.tenant_id, ctx.workspace_id, ctx.actor_id, key, operation, fingerprint, canonical(stored), now()))
            return result

    def propose(self, *, kind, content, scope, category='', provenance=None, idempotency_key, context=None,
                title='', summary=None, evidence=None, assistance_id='', novelty_reason='', compared_versions=None,
                assisted_request=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.propose', caller='model')
        if not ctx.session_id or not ctx.task_id:
            raise KnowledgeError('knowledge_origin_required', 'A proposal requires an authenticated conversation task.', 403)
        value = self._normalize(kind, content, scope, category, provenance, ctx,
            title=title, summary=summary, evidence=evidence)
        if assistance_id:
            # An immutable technical offer can depend on transformation context
            # beyond its two endpoints. Preserve all its current source fences;
            # the model cannot turn a broad proof into a narrow-audience rule.
            from .assistance import resolve
            with self._db(ctx) as db:prepared=resolve(self,db,assistance_id,ctx)
            value['sources']=sorted(set(value['sources'])|set(prepared['sources']))
            if ctx.verification_target is not None and not set(value['sources'])<=set(ctx.verification_target.sources):
                raise KnowledgeError('knowledge_source_denied','A reassessment cannot widen its original source scope.',403)
            value['provenance']['_harness_assistance'] = assistance_id
        if assisted_request is not None:
            value['_assisted_request']=assisted_request
        if novelty_reason or compared_versions is not None:
            _text(novelty_reason, 'novelty reason', 800, empty=True)
            compared_versions = [] if compared_versions is None else compared_versions
            if (not isinstance(compared_versions,list) or len(compared_versions)>8 or any(
                    not isinstance(item,dict) or set(item)!={'id','version_id'} or any(
                        not isinstance(v,str) or not v or len(v)>128 for v in item.values())
                    for item in compared_versions)):
                raise KnowledgeError('knowledge_comparison_invalid', 'Références des versions comparées invalides.')
            value['_comparison']={'reason':novelty_reason.strip(),'versions':compared_versions}
        if ctx.verification_target is not None:
            return self._reassess(value,idempotency_key,ctx)
        def create(db):
            return self._create_proposal(db,value,ctx)
        return self._write('propose', value, idempotency_key, ctx, create)

    def _create_proposal(self,db,value,ctx):
        from .assistance import check_proposal
        check_proposal(self, db, value, ctx)
        if not ctx.verification_origin:
            from .comparison import candidates, existing_result
            exact, similar = candidates(self, db, ctx, value, update_index=True)
            if exact:
                return existing_result(exact[0], ctx)
            if similar:
                expected={(item['id'],item['version_id']) for item in similar}
                declaration=value.get('_comparison',{})
                supplied={(item['id'],item['version_id']) for item in declaration.get('versions',[])}
                if supplied!=expected or not declaration.get('reason'):
                    from .comparison import discovery_item
                    return {'outcome':'comparison_required','status':'comparison_required','created':False,
                        'kind':value['kind'],'candidates':[discovery_item(item,ctx) for item in similar],
                        'compared_versions':[{'id':item['id'],'version_id':item['version_id']} for item in similar],
                        'requires_arguments':['novelty_reason','compared_versions'],
                        'human_decisions_unchanged':True,'similarity_is_equivalence':False}
                value['provenance']['novelty_reason']=declaration['reason']
        identifier, created = uuid4().hex, now()
        # Equal private proposals never share another requester's consent.
        db.execute('''INSERT INTO knowledge_objects
            (id,tenant_id,workspace_id,kind,requester_id,session_id,task_id,latest_version_id,
             state_revision,policy_revision,lifecycle,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,'',1,1,'active',?,?)''',
            (identifier,ctx.tenant_id,ctx.workspace_id,value['kind'],ctx.actor_id,ctx.session_id,ctx.task_id,created,created))
        vid=self._add_version(db,identifier,value,ctx.actor_id)
        db.execute('UPDATE knowledge_objects SET latest_version_id=? WHERE id=?',(vid,identifier))
        template=db.execute('''SELECT policy_json FROM knowledge_workspace_policies
            WHERE tenant_id=? AND workspace_id=? ORDER BY revision DESC LIMIT 1''',
            (ctx.tenant_id,ctx.workspace_id)).fetchone()
        policy=json.loads(template['policy_json']) if template else {'consult':[],'exploit':[]}
        db.execute('INSERT INTO knowledge_policies VALUES(?,?,?,?,?)',
            (identifier,1,canonical(policy),ctx.actor_id,created))
        row=self._row(db,identifier,ctx)
        self._event(db,ctx,row,'proposed',vid)
        return self._dto(db,row,self._version(db,vid),ctx)

    def proposal_candidates(self, *, kind, content, scope, category='', context=None):
        """Compare a candidate without authorizing exploitation or creating KM."""
        ctx = self._context(context)
        self._require(ctx, 'knowledge.propose', caller='model')
        value = self._normalize(kind, content, scope, category, {'ref': 'candidate-comparison'}, ctx)
        from .comparison import candidates, discovery_item
        with self._db(ctx) as db:
            exact, similar = candidates(self, db, ctx, value)
        return {'schema_version': 1, 'checked': True, 'purpose': 'duplicate_prevention_only',
                'exact': [discovery_item(item, ctx) for item in exact],
                'similar': [discovery_item(item, ctx) for item in similar],
                'similarity_is_equivalence': False, 'human_decision_unchanged': True}

    def propose_assisted(self, assistance_id, *, idempotency_key, title='', summary=None, context=None,
                         novelty_reason='', compared_versions=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.propose', caller='model')
        from .assistance import resolve
        request={'assistance_id':assistance_id,'title':title,'summary':summary,
                 'novelty_reason':novelty_reason,'compared_versions':compared_versions}
        key=idempotency_key
        if ctx.verification_target is not None:
            target=ctx.verification_target
            key='reassessment:'+digest([ctx.session_id,target.object_id,target.version_id])
        with self._db(ctx) as db:
            previous=db.execute('''SELECT result_json FROM knowledge_receipts WHERE tenant_id=? AND workspace_id=?
                AND actor_id=? AND idempotency_key=?''',(ctx.tenant_id,ctx.workspace_id,ctx.actor_id,key)).fetchone()
            saved=json.loads(previous['result_json']).get('_harness_assisted_receipt') if previous else None
        if saved is not None:
            if (saved['request']!=request or saved['session_id']!=ctx.session_id
                    or saved['operation']!='reassess' and saved['task_id']!=ctx.task_id):
                raise KnowledgeError('idempotency_conflict','Cette clé appartient à une autre proposition préparée.',409)
            if not set(saved['payload']['sources'])<=ctx.sources:
                raise KnowledgeError('knowledge_source_denied','Vos accès source ont changé.',403)
            from .assistance import _check_normalization
            payload=saved['payload']
            saved_state=payload.get('provenance',{}).get('support',{}).get('source_state',{})
            _check_normalization(self,[payload['content'][side] for side in ('source','target')],saved_state)
            dependencies=saved_state.get('transformation_context',{}).get('source_resources',[])
            if dependencies:
                _check_normalization(self,dependencies,saved_state,field='context_temporal_normalization')
            if saved['operation']=='reassess':
                return self._reassess(saved['payload'],idempotency_key,ctx)
            def no_new_write(_db):
                raise KnowledgeError('knowledge_assistance_receipt_missing','Le reçu doit être réconcilié.',409)
            return self._write(saved['operation'],saved['payload'],key,ctx,no_new_write)
        with self._db(ctx) as db:
            prepared = resolve(self, db, assistance_id, ctx)
        return self.propose(kind='relation', content=prepared['definition'], scope={},
            provenance={'origin': 'measured_relation', 'ref': 'relation-validation',
                        'source_state': prepared['source_state']},
            evidence=prepared['validation'], title=title, summary=summary,
            assistance_id=assistance_id, idempotency_key=idempotency_key, context=ctx,
            novelty_reason=novelty_reason, compared_versions=compared_versions,assisted_request=request)

    def retain_existing(self,assistance_id,selection,*,idempotency_key,context=None):
        from .retention import retain
        return retain(self,assistance_id,selection,idempotency_key=idempotency_key,context=context)

    def check_retention(self,decision_id,*,context=None):
        from .retention import check
        return check(self,decision_id,context=context)

    def _reassess(self,value,key,ctx):
        target=ctx.verification_target
        _text(key,'idempotency key',256)
        if target.historical:self._require(ctx,'knowledge.review')
        def apply(db):
            from .assistance import check_proposal
            check_proposal(self, db, value, ctx)
            row=self._row(db,target.object_id,ctx)
            self._expected(row,target.state_revision,target.version_id,row['latest_version_id'])
            previous=self._version(db,target.version_id)
            self._dto(db,row,previous,ctx)
            legacy=self._legacy(previous)
            previous_scope=json.loads(previous['scope_json'])
            previous_content=json.loads(previous['content_json'])
            if (row['kind']!=target.kind or previous['category']!=target.category
                    or previous['revision']!=target.revision
                    or self._scope_identity(row['kind'],previous_scope)!=self._scope_identity(target.kind,json.loads(target.scope_json))
                    or tuple(json.loads(previous['sources_json']))!=target.sources
                    or bool(legacy and legacy.get('review_required'))!=target.historical
                    or target.kind=='relation' and tuple(previous_content.get(k,k.removesuffix('_role'))
                        for k in ('source_role','target_role'))!=target.roles):
                raise KnowledgeError('knowledge_verification_target_changed','The initial verification target no longer matches.',409)
            if target.historical:
                return self._create_proposal(db,value,ctx)
            if row['requester_id']!=ctx.actor_id:
                raise KnowledgeError('knowledge_requester_required','A reassessment cannot transfer the requester.',403)
            from .cardinality import accepted_unknown, preserves_definition
            completion = accepted_unknown(row, previous)
            if completion:
                candidate = value['content']
                if (not value['provenance'].get('_harness_assistance')
                        or candidate['cardinality'] == 'unknown'
                        or not preserves_definition(previous_content, candidate)):
                    raise KnowledgeError('knowledge_cardinality_completion_invalid',
                        'Complétez uniquement la cardinalité avec un contrôle serveur de la définition exacte.',409)
            if not completion and (row['lifecycle']!='active' or previous['acceptance']!='proposed'
                    or previous['certification']!='none'):
                raise KnowledgeError('knowledge_revision_conflict','The requester changed this proposal during reassessment.',409)
            vid=self._add_version(db,row['id'],value,ctx.actor_id,previous['id'])
            self._bump(db,row,latest_version_id=vid)
            self._event(db,ctx,row,'revised',vid)
            return self._dto(db,row,self._version(db,vid),ctx)
        def replay(db,receipt):
            if target.historical:
                original=self._row(db,target.object_id,ctx)
                self._expected(original,target.state_revision,target.version_id,original['latest_version_id'])
            candidate=self._row(db,receipt['id'],ctx)
            self._expected(candidate,1 if target.historical else target.state_revision+1,
                receipt['version_id'],candidate['latest_version_id'])
            version=self._version(db,receipt['version_id'])
            if candidate['lifecycle']!='active' or version['acceptance']!='proposed' or version['certification']!='none':
                raise KnowledgeError('knowledge_revision_conflict','The requester changed this proposal during reassessment.',409)
        # One logical deposit per admitted verification conversation. Different model
        # keys cannot create a branch; changed payloads conflict explicitly.
        receipt='reassessment:'+digest([ctx.session_id,target.object_id,target.version_id])
        payload=dict(value,provenance={k:v for k,v in value['provenance'].items() if k!='_harness_origin'})
        return self._write('reassess',payload,receipt,ctx,apply,replay_check=replay)

    def decide(self, item_id, *, decision, expected_revision, idempotency_key, version_id='', reason='', context=None):
        ctx = self._context(context)
        if decision in ('archive', 'withdraw'):
            return self._retire(item_id, decision=decision, expected_revision=expected_revision,
                idempotency_key=idempotency_key, version_id=version_id, reason=reason, context=ctx)
        self._require(ctx, 'knowledge.accept', caller='human')
        if decision not in ('accept', 'refuse'):
            raise KnowledgeError('knowledge_invalid', 'Choose accept or refuse.')
        _text(reason, 'decision reason', 4096, empty=True)
        def apply(db):
            row = self._row(db, item_id, ctx)
            self._ensure_visible(db, row, ctx)
            if row['requester_id'] != ctx.actor_id:
                raise KnowledgeError('knowledge_requester_required', 'Only the requester can decide this proposal.', 403)
            self._expected(row, expected_revision, version_id, row['latest_version_id'])
            version = self._version(db, row['latest_version_id'])
            if not self._source_allowed(version, ctx):
                raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
            if row['lifecycle'] != 'active' or version['acceptance'] != 'proposed':
                raise KnowledgeError('knowledge_transition_conflict', 'This proposal is no longer awaiting your decision.', 409)
            if self._legacy(version):
                raise KnowledgeError('knowledge_legacy_reproposal_required', 'Historical knowledge requires an explicit verified reprise or a new AI proposal.', 409)
            accepted = decision == 'accept'
            changed = db.execute('''UPDATE knowledge_version_states SET acceptance=?,certification=?,accepted_by=?,accepted_at=?,reason=?
                WHERE version_id=? AND acceptance='proposed' ''',
                ('accepted' if accepted else 'refused', 'pending' if accepted else 'none',
                 ctx.actor_id if accepted else None, now() if accepted else None, reason, version['id']))
            if changed.rowcount != 1:
                raise KnowledgeError('knowledge_transition_conflict', 'This proposal is no longer awaiting your decision.', 409)
            changes = {'personal_version_id': version['id']} if accepted else {}
            self._bump(db, row, **changes)
            self._event(db, ctx, row, 'accepted' if accepted else 'refused', version['id'], private_payload={'reason': reason})
            return self._dto(db, row, self._version(db, version['id']), ctx)
        return self._write('decide', [item_id, decision, expected_revision, version_id, reason], idempotency_key, ctx, apply)

    def revise(self, item_id, *, content, expected_revision, idempotency_key, scope=None,
               category=None, provenance=None, version_id='', context=None, title='', summary=None, evidence=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.propose', caller='model')
        if not ctx.session_id or not ctx.task_id:
            raise KnowledgeError('knowledge_origin_required', 'A correction requires an authenticated conversation task.', 403)
        if ctx.verification_origin:
            target=ctx.verification_target
            if target is None:
                raise KnowledgeError('knowledge_verification_refresh_required','Relancez ce réexamen.',409)
            if item_id!=target.object_id or expected_revision!=target.state_revision or version_id not in ('',target.version_id):
                raise KnowledgeError('knowledge_revision_conflict','Use the exact initial verification version.',409)
            value=self._normalize(target.kind,content,scope if scope is not None else json.loads(target.scope_json),
                target.category if category is None else category,
                provenance if provenance is not None else {'ref':'Initial version '+target.revision},ctx,
                title=title,summary=summary,evidence=evidence)
            return self._reassess(value,idempotency_key,ctx)
        def apply(db):
            row = self._row(db, item_id, ctx)
            self._ensure_visible(db, row, ctx)
            if row['requester_id'] != ctx.actor_id:
                raise KnowledgeError('knowledge_requester_required', 'A correction does not transfer the requester identity.', 403)
            self._expected(row, expected_revision, version_id, row['latest_version_id'])
            previous = self._version(db, row['latest_version_id'])
            if row['lifecycle'] != 'active' or not self._source_allowed(previous, ctx):
                raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
            inherited_provenance = json.loads(previous['provenance_json'])
            if isinstance(inherited_provenance, dict) and 'legacy_import' in inherited_provenance:
                inherited_provenance = {'legacy_origin': inherited_provenance['legacy_import'], 'refined_from': previous['id']}
            value = self._normalize(row['kind'], content,
                scope if scope is not None else json.loads(previous['scope_json']),
                category if category is not None else previous['category'],
                provenance if provenance is not None else inherited_provenance, ctx,
                title=title,summary=summary,evidence=evidence)
            if row['kind'] == 'relation':
                old = json.loads(previous['content_json'])
                if any(value['content'][k] != old[k] for k in ('source', 'target')):
                    raise KnowledgeError('knowledge_relation_identity_conflict', 'Changed endpoints require a separate logical relation.', 409)
            vid = self._add_version(db, item_id, value, ctx.actor_id, previous['id'])
            self._bump(db, row, latest_version_id=vid)
            self._event(db, ctx, row, 'revised', vid)
            return self._dto(db, row, self._version(db, vid), ctx)
        inputs = [item_id, content, scope, category, provenance, expected_revision, version_id,
                  ctx.session_id, ctx.task_id]
        if title != '' or summary is not None or evidence is not None:
            inputs.append({'title': title, 'summary': summary, 'evidence': evidence})
        return self._write('revise', inputs, idempotency_key, ctx, apply)

    def certify(self, item_id, *, decision='certify', expected_revision, idempotency_key,
                reason='', version_id='', policy=None, context=None):
        ctx = self._context(context)
        permission = 'knowledge.withdraw' if decision == 'withdraw' else 'knowledge.certify'
        self._require(ctx, permission, caller='human')
        self._require(ctx, 'knowledge.review')
        if decision not in ('certify', 'reject', 'withdraw'):
            raise KnowledgeError('knowledge_invalid', 'Unknown certification decision.')
        if policy is not None:
            self._require(ctx, 'knowledge.policy.manage', caller='human')
            if decision != 'certify':
                raise KnowledgeError('knowledge_invalid_policy', 'A certification audience cannot accompany rejection or withdrawal.')
            policy = validate_policy(policy)
        _text(reason, 'certification reason', 4096, empty=decision == 'certify')
        def apply(db):
            row = self._row(db, item_id, ctx)
            self._ensure_visible(db, row, ctx)
            target = row['published_version_id'] if decision == 'withdraw' else row['personal_version_id']
            self._expected(row, expected_revision, version_id, target)
            if not target or row['lifecycle'] != 'active':
                raise KnowledgeError('knowledge_transition_conflict', 'An accepted version is required.', 409)
            version = self._version(db, target)
            if not self._source_allowed(version, ctx):
                raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
            if version['acceptance'] != 'accepted':
                raise KnowledgeError('knowledge_acceptance_required', 'Certification requires the requester’s exact acceptance.', 409)
            audience = policy if policy is not None else self._policy(db, row)
            if decision == 'certify' and not audience['consult']:
                raise KnowledgeError('knowledge_audience_required',
                    'Définissez les destinataires autorisés à consulter cette connaissance avant de la certifier.', 409)
            if decision == 'withdraw':
                state, published = 'withdrawn', None
            elif decision == 'reject':
                state, published = 'rejected', row['published_version_id']
            else:
                state, published = 'certified', target
            if decision == 'reject' and target == row['published_version_id']:
                raise KnowledgeError('knowledge_transition_conflict', 'Withdraw a published certification explicitly.', 409)
            policy_revision = self._record_policy(db, row, policy, ctx) if policy is not None else row['policy_revision']
            changed = db.execute('''UPDATE knowledge_version_states SET certification=?,certified_by=?,certified_at=?,reason=?
                WHERE version_id=?''', (state, ctx.actor_id, now(), reason, target))
            if changed.rowcount != 1:
                raise KnowledgeError('knowledge_transition_conflict', 'This certification decision could not be applied.', 409)
            self._bump(db, row, published_version_id=published, policy_revision=policy_revision)
            if policy is not None:
                self._event(db, ctx, row, 'policy_changed', target)
            self._event(db, ctx, row, state, target, private_payload={'reason': reason})
            return self._dto(db, row, self._version(db, target), ctx, purpose='review')
        inputs = [item_id, decision, expected_revision, version_id, reason]
        # Preserve receipts created before the optional audience was introduced.
        if policy is not None:
            inputs.append({'policy': policy})
        return self._write('certify', inputs, idempotency_key, ctx, apply)

    def _record_policy(self, db, row, policy, ctx):
        """Write a policy revision inside the caller's existing KM transaction."""
        for head in {row['personal_version_id'], row['published_version_id']} - {None}:
            if not self._source_allowed(self._version(db, head), ctx):
                raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
        revision = row['policy_revision'] + 1
        db.execute('INSERT INTO knowledge_policies VALUES(?,?,?,?,?)',
                   (row['id'], revision, canonical(policy), ctx.actor_id, now()))
        return revision

    def change_policy(self, item_id, *, policy, expected_revision, idempotency_key,
                      version_id='', context=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.policy.manage', caller='human')
        policy = validate_policy(policy)
        def apply(db):
            row = self._row(db, item_id, ctx)
            self._ensure_visible(db, row, ctx)
            heads = {row['personal_version_id'], row['published_version_id']}
            selected = version_id if version_id in heads else row['personal_version_id'] or row['latest_version_id']
            self._expected(row, expected_revision, version_id, selected)
            version = self._version(db, selected)
            if not self._source_allowed(version, ctx) or (version['acceptance'] != 'accepted' and not self._legacy(version)):
                raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
            revision = self._record_policy(db, row, policy, ctx)
            self._bump(db, row, policy_revision=revision)
            self._event(db, ctx, row, 'policy_changed', selected)
            return self._dto(db, row, version, ctx)
        return self._write('policy', [item_id, policy, expected_revision, version_id], idempotency_key, ctx, apply)

    def request_correction(self, item_id, *, reason, expected_revision, idempotency_key,
                           version_id='', context=None):
        ctx = self._context(context)
        if ctx.caller != 'human':
            raise KnowledgeError('knowledge_permission_denied', 'A correction request requires an authenticated human.', 403)
        _text(reason, 'correction reason', 4096)
        def apply(db):
            row = self._row(db, item_id, ctx)
            self._ensure_visible(db, row, ctx)
            own = row['requester_id'] == ctx.actor_id
            self._require(ctx, 'knowledge.accept' if own else 'knowledge.review')
            selected = row['latest_version_id'] if own else row['personal_version_id']
            self._expected(row, expected_revision, version_id, selected)
            if not selected or row['lifecycle'] != 'active':
                raise KnowledgeError('knowledge_transition_conflict', 'No knowledge version is available for correction.', 409)
            version = self._version(db, selected)
            if not self._source_allowed(version, ctx) or not own and version['acceptance'] != 'accepted':
                raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
            # This is a notification to the original requester. It neither
            # starts a model on their account nor changes the published head.
            self._bump(db, row)
            self._event(db, ctx, row, 'correction_requested', selected, private_payload={'reason': reason})
            return self._dto(db, row, version, ctx)
        return self._write('correction', [item_id, reason, expected_revision, version_id], idempotency_key, ctx, apply)

    def _retire(self, item_id, *, decision, expected_revision, idempotency_key,
                version_id='', reason='', context=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.archive' if decision == 'archive' else 'knowledge.withdraw', caller='human')
        _text(reason, 'withdrawal reason', 4096)
        def apply(db):
            row = self._row(db, item_id, ctx)
            self._ensure_visible(db, row, ctx)
            self._expected(row, expected_revision, version_id, row['latest_version_id'])
            version = self._version(db, row['latest_version_id'])
            if not self._source_allowed(version, ctx):
                raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
            if row['requester_id'] != ctx.actor_id and not ctx.allows('knowledge.review'):
                raise KnowledgeError('knowledge_permission_denied', 'This knowledge action is not authorized.', 403)
            self._bump(db, row, lifecycle='archived' if decision == 'archive' else 'withdrawn')
            self._event(db, ctx, row, decision, version['id'], private_payload={'reason': reason})
            return self._dto(db, row, version, ctx)
        return self._write('retire', [item_id, decision, expected_revision, version_id, reason], idempotency_key, ctx, apply)

    def history(self, item_id, *, context=None):
        ctx = self._context(context)
        with self._db(ctx) as db:
            row = self._row(db, item_id, ctx)
            items = []
            for raw in db.execute('SELECT id FROM knowledge_versions WHERE object_id=? ORDER BY created_at,id', (item_id,)):
                version = self._version(db, raw['id'])
                try:
                    items.append(self._dto(db, row, version, ctx))
                except KnowledgeError as error:
                    if error.code != 'knowledge_not_found':
                        raise
            if not items:
                raise KnowledgeError('knowledge_not_found', 'Knowledge item not found.', 404)
            allowed = {item['version_id'] for item in items}
            events = [dict(event) for event in db.execute('''SELECT id,actor_id,operation,state_revision,
                version_id,created_at,payload_json FROM knowledge_events WHERE object_id=? ORDER BY created_at,id''', (item_id,))
                if event['version_id'] in allowed]
            for event in events:
                event['reason'] = json.loads(event.pop('payload_json')).get('reason', '')
            return {'items': items, 'events': events}

    def visible_in_db(self, db, *, kind='', purpose='exploit', resources=None, context=None):
        """Canonical enrichment under the caller's existing read snapshot."""
        ctx = self._context(context)
        result = []
        query = "SELECT * FROM knowledge_objects WHERE tenant_id=? AND workspace_id=? AND lifecycle='active'"
        parameters = (ctx.tenant_id, ctx.workspace_id)
        if kind:
            query += ' AND kind=?'
            parameters += (kind,)
        for raw in db.execute(query + ' ORDER BY created_at,id', parameters):
            row = dict(raw)
            try:
                version = self._select(db, row, ctx, purpose=purpose)
                item = self._dto(db, row, version, ctx, purpose=purpose)
            except KnowledgeError as error:
                if error.code == 'knowledge_not_found':
                    continue
                raise
            if resources is not None:
                scope = item['scope']
                targets = {scope.get('resource'), scope.get('source'), scope.get('target')}
                matches = bool(targets.intersection(resources))
                if scope.get('scope') in ('schema', 'source'):
                    from harness.data.sources import parse_resource
                    for identifier in resources:
                        try:
                            source, namespace, _ = parse_resource(identifier)
                        except ValueError:
                            continue
                        matches = matches or (source == scope.get('source') and
                            (scope['scope'] == 'source' or namespace == scope.get('namespace')))
                if not matches:
                    continue
            result.append(item)
        self._recheck(ctx)
        return result

    def annotations_for_resources(self, resources, *, purpose='consult', context=None):
        ctx = self._context(context)
        with self._db(ctx) as db:
            return [item for item in self.visible_in_db(db, kind='annotation', purpose=purpose,
                resources=set(resources), context=ctx) if item['acceptance_status'] == 'accepted']

    def record_validation(self, db, item_id, revision, report, *, scope=None, source_state=None, context=None):
        ctx = self._context(context)
        record = self.relation_in_db(db, item_id, revision, executable=True, context=ctx)
        if (not isinstance(report, dict) or report.get('relation_revision') != revision
                or report.get('status') not in ('valid', 'invalid', 'incomplete')
                or type(report.get('ok')) is not bool or report['ok'] != (report['status'] == 'valid')):
            raise KnowledgeError('knowledge_invalid', 'Invalid technical relation validation.')
        payloads = [canonical(value) for value in (report, scope or {}, source_state or {})]
        if any(len(value.encode()) > 262144 for value in payloads):
            raise KnowledgeError('knowledge_invalid', 'Technical validation exceeds its storage budget.')
        identifier = uuid4().hex
        db.execute('INSERT INTO knowledge_validations VALUES(?,?,?,?,?,?,?)',
            (identifier, item_id, record['knowledge']['version_id'], *payloads, now()))
        return {'id': identifier, 'relation_id': item_id, 'revision': revision,
                'status': report['status'], 'freshness': 'not_assumed'}

    def relation_in_db(self, db, item_id, revision=None, *, executable=False, context=None):
        ctx = self._context(context)
        row = self._row(db, item_id, ctx)
        if row['kind'] != 'relation':
            raise KnowledgeError('knowledge_not_found', 'Knowledge relation not found.', 404)
        purpose = 'exploit' if executable or ctx.caller == 'model' else 'consult'
        version = self._select(db, row, ctx, purpose=purpose)
        if revision is not None and version['revision'] != revision:
            versions = db.execute('SELECT id FROM knowledge_versions WHERE object_id=? AND revision=? ORDER BY created_at DESC,id DESC',
                (item_id, revision)).fetchall()
            if not versions:
                raise KnowledgeError('knowledge_not_found', 'Knowledge relation version not found.', 404)
            version = self._version(db, versions[0]['id'])
        item = self._dto(db, row, version, ctx, purpose=purpose)
        return {'id': item['id'], 'revision': item['revision'], 'definition': item['content'],
                'status': 'approved' if item['status'] == 'certified' else 'proposed',
                'is_current': item['version_id'] in (row['personal_version_id'], row['published_version_id']),
                'current_revision': item['revision'], 'knowledge': item, 'dependency': item['dependency']}

    def workspace_policy(self, *, context=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.policy.manage', caller='human')
        with self._db(ctx) as db:
            row = db.execute('''SELECT * FROM knowledge_workspace_policies WHERE tenant_id=? AND workspace_id=?
                ORDER BY revision DESC LIMIT 1''', (ctx.tenant_id, ctx.workspace_id)).fetchone()
            return {'revision': row['revision'] if row else 0,
                    'policy': json.loads(row['policy_json']) if row else {'consult': [], 'exploit': []}}

    def set_workspace_policy(self, *, policy, expected_revision, idempotency_key, context=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.policy.manage', caller='human')
        policy = validate_policy(policy)
        if type(expected_revision) is not int or expected_revision < 0:
            raise KnowledgeError('knowledge_invalid_revision', 'An exact policy revision is required.')
        # Templates have their own idempotence and never rewrite object policies.
        with self._db(ctx, write=True) as db:
            previous = db.execute('''SELECT * FROM knowledge_receipts WHERE tenant_id=? AND workspace_id=?
                AND actor_id=? AND idempotency_key=?''', (ctx.tenant_id, ctx.workspace_id, ctx.actor_id, idempotency_key)).fetchone()
            fingerprint = digest([policy, expected_revision])
            if previous:
                if previous['operation'] != 'workspace_policy' or previous['fingerprint'] != fingerprint:
                    raise KnowledgeError('idempotency_conflict', 'This key belongs to another action.', 409)
                return json.loads(previous['result_json'])
            current = db.execute('''SELECT MAX(revision) FROM knowledge_workspace_policies
                WHERE tenant_id=? AND workspace_id=?''', (ctx.tenant_id, ctx.workspace_id)).fetchone()[0] or 0
            if current != expected_revision:
                raise KnowledgeError('knowledge_revision_conflict', 'The workspace policy changed.', 409)
            db.execute('INSERT INTO knowledge_workspace_policies VALUES(?,?,?,?,?,?)',
                (ctx.tenant_id, ctx.workspace_id, current + 1, canonical(policy), ctx.actor_id, now()))
            self._event(db, ctx, {'id': 'workspace:' + ctx.workspace_id, 'state_revision': current + 1,
                'policy_revision': current + 1, 'requester_id': ctx.actor_id, 'session_id': ''},
                'workspace_policy_changed', '', payload={'template_revision': current + 1})
            result = {'revision': current + 1, 'policy': policy}
            db.execute('INSERT INTO knowledge_receipts VALUES(?,?,?,?,?,?,?,?)',
                (ctx.tenant_id, ctx.workspace_id, ctx.actor_id, _text(idempotency_key, 'idempotency key', 256),
                 'workspace_policy', fingerprint, canonical(result), now()))
            return result

    def outbox(self, *, limit=100, context=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.outbox.read')
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise KnowledgeError('knowledge_invalid', 'Invalid outbox page size.')
        with self._db(ctx) as db:
            return {'items': [dict(row) | {'payload': json.loads(row['payload_json'])}
                for row in db.execute('''SELECT * FROM knowledge_outbox WHERE tenant_id=? AND workspace_id=?
                    AND delivered_at IS NULL ORDER BY created_at,id LIMIT ?''',
                    (ctx.tenant_id, ctx.workspace_id, limit))]}

    def acknowledge_outbox(self, event_id, *, context=None):
        ctx = self._context(context)
        self._require(ctx, 'knowledge.outbox.read')
        with self._db(ctx, write=True) as db:
            db.execute('''UPDATE knowledge_outbox SET delivered_at=? WHERE id=? AND tenant_id=?
                AND workspace_id=? AND delivered_at IS NULL''', (now(), event_id, ctx.tenant_id, ctx.workspace_id))
        return {'id': event_id, 'delivered': True}

    def legacy_inventory(self, *, include_observed_relations=False, context=None):
        from .migration import inventory
        return inventory(self, include_observed_relations=include_observed_relations, context=context)

    def import_legacy(self, *, idempotency_key, source_map=None, actor_map=None, proof_verifier=None,
                      include_observed_relations=False, context=None):
        from .migration import import_legacy
        return import_legacy(self, idempotency_key=idempotency_key, source_map=source_map,
            actor_map=actor_map, proof_verifier=proof_verifier,
            include_observed_relations=include_observed_relations, context=context)
