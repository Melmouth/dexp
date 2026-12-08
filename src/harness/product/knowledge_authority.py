"""Trusted product composition of the provider-independent KM authority."""
from __future__ import annotations

from dataclasses import replace
import json
from threading import RLock

from harness.knowledge import (KnowledgeContext, KnowledgeError, KnowledgeService, intercept_model_call, knowledge_scope)
from harness.knowledge.context import VerificationTarget
from harness.persistence.security import state_scope
from .store import ProductError, fingerprint


class ProductKnowledge:
    def __init__(self, config, store, bridge, admin, workspace_for):
        self.config, self.store, self.bridge = config, store, bridge
        self.admin, self.workspace_for = admin, workspace_for
        self._services, self._lock = {}, RLock()

    def _workspace(self, value):
        identifier = value.id if hasattr(value, 'id') else value
        workspace = self.admin.workspace(identifier)
        if workspace is None:
            raise ProductError('workspace_denied', 'Cet espace est indisponible.', 403)
        return workspace

    def context(self, user_or_actor, ws, session_id='', task_id='', caller='human'):
        from .access_evaluation import current, fresh
        from .read_evaluation import _async_loop_active
        if _async_loop_active():
            # The historical synchronous API is also used by async adapters.
            # It keeps fresh independent reads there; a synchronous read unit
            # must never be retained on the event loop across another task.
            return self._context(user_or_actor,ws,session_id,task_id,caller)
        inherited=current(self.admin) is not None
        with self.admin.evaluation():
            value=self._context(user_or_actor,ws,session_id,task_id,caller)
        if not inherited:
            with fresh():
                with self.admin.evaluation():
                    self._context_scope_fence(value,user_or_actor)
                if hasattr(user_or_actor,'user_id'):
                    if hasattr(user_or_actor,'issued_at') and self.store.revoked(user_or_actor):
                        raise ProductError('identity_revoked','Cette identité a été révoquée.',403)
                    expiry=getattr(user_or_actor,'expires_at',None)
                    if expiry is not None and self.store.clock()>=expiry:
                        raise ProductError('identity_expired','Votre connexion a expiré.',401)
        return value

    def _context_scope_fence(self, value, principal):
        """Recheck session/source visibility, separate from workspace IAM facts."""
        workspace=self._workspace(value.workspace_id)
        effective=self._current_access(principal,value.actor_id,workspace,value.caller)
        sources=set(effective['sources'])
        shared,member,participant,scope_session=False,0,0,value.session_id
        if value.session_id:
            access=self.store.authorize_session(value.session_id,value.actor_id,write=value.caller=='model')
            if access['workspace_id']!=workspace.id:
                raise ProductError('knowledge_context_denied','Le périmètre de la conversation a changé.',403)
            scope_session=self.store.file_session_scope(value.session_id,value.actor_id)
            if workspace.managed:sources &= set(access['effective_sources'])
            member=access.get('membership_revision',0);participant=access.get('participant_revision',0)
            with self.store.read_db() as db:
                shared=db.execute("SELECT 1 FROM collab_session_shares WHERE session_id=? AND status='active' LIMIT 1",
                    (scope_session,)).fetchone() is not None
        revision=fingerprint({'iam':effective['revision'],'sources':sorted(sources),'shared':shared,
            'member':member,'participant':participant,'session':scope_session})
        if revision!=value.authz_revision:
            raise ProductError('authorization_changed','Les droits ont changé pendant la lecture du contexte.',403)

    def _context(self, user_or_actor, ws, session_id='', task_id='', caller='human'):
        workspace = self._workspace(ws)
        actor = getattr(user_or_actor, 'user_id', user_or_actor)
        if not isinstance(actor, str) or not actor:
            raise ProductError('knowledge_context_required', 'Identité authentifiée requise.', 403)
        with state_scope(actor_id=actor, workspace_id=workspace.id):
            effective = self._current_access(user_or_actor, actor, workspace, caller)
            sources = set(effective['sources'])
            verification_origin=()
            verification_target=None
            shared, participant_revision, membership_revision, scope_session = False, 0, 0, session_id
            if session_id:
                access = self.store.authorize_session(session_id, actor, write=caller == 'model')
                if access['workspace_id'] != workspace.id:
                    raise ProductError('knowledge_context_denied', 'La conversation appartient à un autre espace.', 403)
                scope_session = self.store.file_session_scope(session_id, actor)
                if workspace.managed:
                    sources &= set(access['effective_sources'])
                membership_revision = access.get('membership_revision', 0)
                participant_revision = access.get('participant_revision', 0)
                with self.store.read_db() as db:
                    # Include all readers, also when this task belongs to an
                    # internal delegated conversation of the shared parent.
                    shared = db.execute("SELECT 1 FROM collab_session_shares WHERE session_id=? AND status='active' LIMIT 1",
                                        (scope_session,)).fetchone() is not None
                if shared:self._guard_shared_review(scope_session,workspace.id,actor)
                if task_id:
                    with self.store.read_db() as db:
                        task = db.execute('SELECT session_id,user_id FROM tasks WHERE id=?', (task_id,)).fetchone()
                    if task is None or task['session_id'] != session_id or task['user_id'] != actor:
                        raise ProductError('knowledge_task_denied', 'La tâche ne correspond pas à cette identité.', 403)
                    with self.store.read_db() as db:
                        verifications=db.execute('''SELECT v.object_id,v.version_id,v.input_hash,c.content FROM knowledge_verifications v
                            LEFT JOIN product_task_context c ON c.task_id=v.task_id AND c.actor_id=v.actor_id
                                AND c.session_id=v.session_id AND c.kind='model'
                            WHERE v.actor_id=? AND v.workspace_id=? AND v.session_id=?''',
                            (actor,workspace.id,session_id)).fetchall()
                    if len(verifications)>1:
                        raise ProductError('knowledge_verification_context_invalid','Le contexte de ce réexamen est ambigu.',409)
                    verification=verifications[0] if verifications else None
                    if verification is not None:
                        verification_origin=(verification['object_id'],verification['version_id'])
                        try:
                            snapshot=json.loads(verification['content'])['verification'] if verification['content'] else {}
                            # Pre-corrective tasks may still be read. Without
                            # their initial revision, no later model write is admitted.
                            if 'state_revision' in snapshot:
                                verification_target=VerificationTarget(snapshot['id'],snapshot['version_id'],
                                    snapshot['state_revision'],snapshot['revision'],snapshot['kind'],snapshot['category'],
                                    json.dumps(snapshot['scope'],sort_keys=True,separators=(',',':'),ensure_ascii=False),
                                    tuple(snapshot['sources']),roles=tuple(snapshot['content'].get(key,key.removesuffix('_role'))
                                        for key in ('source_role','target_role')) if snapshot['kind']=='relation' else (),
                                    historical=snapshot.get('historical_unverified',False))
                                request=fingerprint({'workspace':workspace.id,'item':snapshot['id'],
                                    'version':snapshot['version_id'],'revision':snapshot['state_revision']})
                                if (verification_origin!=(verification_target.object_id,verification_target.version_id)
                                        or request!=verification['input_hash']):
                                    raise ValueError('Verification target differs from its server binding')
                        except (KeyError,TypeError,ValueError):
                            raise ProductError('knowledge_verification_context_invalid',
                                'Le contexte de ce réexamen est indisponible ; relancez-le depuis la fiche.',409) from None
            revision = fingerprint({'iam': effective['revision'], 'sources': sorted(sources), 'shared': shared,
                'member': membership_revision, 'participant': participant_revision, 'session': scope_session})
            return KnowledgeContext(self.config.tenant_id, workspace.id, actor, frozenset(sources),
                effective['permissions'], session_id, task_id, shared, revision, caller,verification_origin,verification_target)

    def _current_access(self, principal, actor, workspace, caller):
        if hasattr(principal, 'user_id'):
            self.workspace_for(principal, workspace.id)
            if hasattr(principal, 'issued_at') and self.store.revoked(principal):
                raise ProductError('identity_revoked', 'Cette identité a été révoquée.', 403)
            expiry = getattr(principal, 'expires_at', None)
            if expiry is not None and self.store.clock() >= expiry:
                raise ProductError('identity_expired', 'Votre connexion a expiré.', 401)
        effective = self.admin.effective(actor, workspace.id)
        if caller == 'model' and 'conversation.execute' not in effective['permissions']:
            raise ProductError('conversation_execute_denied', 'Cette identité ne peut pas exécuter le modèle.', 403)
        return effective

    def _revalidate(self, context):
        return self.context(context.actor_id, context.workspace_id, context.session_id, context.task_id, context.caller)

    def service(self, ws):
        workspace = self._workspace(ws)
        with self._lock:
            service = self._services.get(workspace.id)
            if service is None:
                runtime = self.bridge.runtime(workspace)
                service = runtime.data_service.knowledge
                service.revalidate = self._revalidate
                service.audience_check = self._audience_authorized
                self._services[workspace.id] = service
            return service

    def intercept(self, binding, name, args, idempotency_key):
        self.bind_retention_validator(binding)
        ctx = self.context(binding['user_id'], binding['workspace_id'], binding['session_id'],
                           binding.get('task_id', ''), 'model')
        from harness.knowledge import PROPOSAL_NAMES
        if binding.get('role', 'main') != 'main' and name in PROPOSAL_NAMES:
            raise KnowledgeError('knowledge_delegation_denied', 'Delegated model workers cannot create modifying proposals.', 403)
        runtime = self.bridge.runtime(self._workspace(binding['workspace_id']))
        with knowledge_scope(ctx):
            handled, data = intercept_model_call(self.service(binding['workspace_id']), name, args,
                idempotency_key=idempotency_key, context=ctx, data_service=runtime.data_service)
            if handled:
                from .knowledge_delivery import project_intercept
                data = project_intercept(self, binding, name, args, data)
                self.record_dependencies(binding, data)
                self.flush(ctx)
            return handled, data

    def bind_retention_validator(self,binding):
        """A server-only current-authority port; never an exploitation dependency."""
        def validate(data):
            if (binding.get('role','main')!='main' or binding.get('knowledge_proposals_forbidden_by_request')
                    or (binding.get('methodology_intent') or {}).get('capitalization_forbidden') is True):
                raise KnowledgeError('knowledge_retention_denied','Cette décision n’est plus autorisée.',403)
            ctx=self.context(binding['user_id'],binding['workspace_id'],binding['session_id'],
                binding.get('task_id',''),'model')
            return self.service(ctx.workspace_id).check_retention(data.get('decision_id'),context=ctx)
        binding['methodology_retention_validator']=validate

    @staticmethod
    def _dependencies(data):
        found = {}
        def visit(value):
            if isinstance(value, list):
                for item in value:
                    visit(item)
            elif isinstance(value, dict):
                dependency = value.get('dependency')
                if value.get('status') in ('personal', 'certified', 'historical') and isinstance(dependency, dict):
                    if all(isinstance(dependency.get(key), str) and dependency[key] for key in ('id', 'version_id')):
                        found[(dependency['id'], dependency['version_id'])] = dependency
                for dependency in value.get('knowledge_dependencies', []):
                    if isinstance(dependency, dict) and all(isinstance(dependency.get(key), str)
                            and dependency[key] for key in ('id', 'version_id')):
                        found[(dependency['id'], dependency['version_id'])] = dependency
                for key, nested in value.items():
                    if key not in ('dependency', 'knowledge_dependencies'):
                        visit(nested)
        visit(data)
        return list(found.values())

    def record_dependencies(self, binding, data):
        dependencies = self._dependencies(data)
        if not dependencies:
            return {'recorded': 0}
        ctx = self.context(binding['user_id'], binding['workspace_id'], binding['session_id'],
                           binding.get('task_id', ''), 'model')
        if not ctx.task_id:
            raise ProductError('knowledge_task_required', 'Une dépendance exige sa tâche d’origine.', 403)
        service = self.service(ctx.workspace_id)
        with knowledge_scope(ctx):
            for dependency in dependencies:
                # A DTO receipt or caller-supplied identifier is not authority.
                service.get(dependency['id'], version_id=dependency['version_id'], purpose='exploit', context=ctx)
        parent = self.store.file_session_scope(ctx.session_id, ctx.actor_id)
        from harness.persistence import target_for
        runtime = self.bridge.runtime(self._workspace(ctx.workspace_id))
        target = target_for(runtime.data_service.path)
        catalog_schema = target.schema if target is not None else ''
        with state_scope(actor_id=ctx.actor_id, workspace_id=ctx.workspace_id), self.store.db() as db:
            for dependency in dependencies:
                db.execute('''INSERT OR IGNORE INTO knowledge_dependencies
                    (session_id,task_id,workspace_id,object_id,version_id,actor_id,catalog_schema,tenant_id)
                    VALUES(?,?,?,?,?,?,?,?)''',
                    (parent, ctx.task_id, ctx.workspace_id, dependency['id'], dependency['version_id'], ctx.actor_id,
                     catalog_schema, self.config.tenant_id))
        return {'recorded': len(dependencies)}

    def _conversation_dependencies(self, session_id, actor):
        # First use the existing sharing/source authority. The service lookup
        # below never grants access to a conversation just by knowing its ID.
        session = self.store.session(session_id, actor)
        parent = self.store.file_session_scope(session_id, actor)
        with state_scope(service=True), self.store.read_db() as db:
            dependencies = [dict(row) for row in db.execute('''SELECT DISTINCT workspace_id,object_id,version_id
                FROM knowledge_dependencies WHERE session_id=?''', (parent,))]
            # A nonowner was already admitted through an active share. Only a
            # delegated child needs the parent's shared status resolved here.
            shared=session.get('access',{}).get('access') in ('reader','contributor')
            if not shared and parent!=session_id:
                shared=db.execute("SELECT 1 FROM collab_session_shares WHERE session_id=? AND status='active' LIMIT 1",
                                  (parent,)).fetchone() is not None
        if shared:self._guard_shared_review(parent,session['workspace_id'],actor)
        return session, dependencies

    def _guard_shared_review(self,scope_session,workspace_id,actor):
        # Session/source admission precedes this bounded service lookup. It
        # reveals neither the original item nor its version to a participant.
        with state_scope(service=True),self.store.read_db() as db:
            other=db.execute('''SELECT 1 FROM knowledge_verifications
                WHERE session_id=? AND workspace_id=? AND actor_id<>? LIMIT 1''',
                (scope_session,workspace_id,actor)).fetchone()
        if other:
            raise ProductError('knowledge_verification_private',
                'Cette conversation de réexamen est réservée à son demandeur.',403)

    def authorize_review_share(self,session_id,actor):
        actor_id=getattr(actor,'user_id',actor)
        access=self.store.authorize_session(session_id,actor_id)
        parent=self.store.file_session_scope(session_id,actor_id)
        with state_scope(service=True),self.store.read_db() as db:
            review=db.execute('''SELECT 1 FROM knowledge_verifications
                WHERE session_id=? AND workspace_id=? LIMIT 1''',(parent,access['workspace_id'])).fetchone()
        if review:
            raise ProductError('knowledge_verification_private',
                'Les conversations de réexamen restent privées ; aucun partage ne peut être ajouté.',403)

    def authorize_conversation(self, sid, actor, *, purpose='history'):
        if purpose not in ('history', 'exploit'):
            raise ProductError('knowledge_invalid_purpose', 'Usage de connaissance inconnu.', 400)
        actor_id = getattr(actor, 'user_id', actor)
        session, dependencies = self._conversation_dependencies(sid, actor_id)
        if not dependencies:
            # The preceding session/file-scope reads already enforce current
            # sharing and source access. With no KM dependency, building an
            # enrichment context repeats those joins on every SSE notification.
            # Still read IAM and principal validity on every call: no ACL cache.
            workspace = self._workspace(session['workspace_id'])
            with state_scope(actor_id=actor_id, workspace_id=workspace.id):
                effective = self._current_access(actor, actor_id, workspace,
                    'model' if purpose == 'exploit' else 'human')
                if 'conversation.read' not in effective['permissions']:
                    raise ProductError('conversation_read_denied', 'Cette conversation ne peut pas être consultée.', 403)
                if purpose == 'exploit':
                    self.store.authorize_session(sid, actor_id, write=True)
            return {'authorized': True, 'dependency_count': 0}
        ctx = self.context(actor, session['workspace_id'], sid, caller='model' if purpose == 'exploit' else 'human')
        if 'conversation.read' not in ctx.permissions:
            raise ProductError('conversation_read_denied', 'Cette conversation ne peut pas être consultée.', 403)
        for dependency in dependencies:
            try:
                self.service(ctx.workspace_id).get(dependency['object_id'], version_id=dependency['version_id'], purpose=purpose, context=ctx)
            except KnowledgeError:
                raise ProductError('conversation_knowledge_denied',
                    'Cette conversation utilise une connaissance qui n’est plus autorisée.', 403) from None
        return {'authorized': True, 'dependency_count': len(dependencies)}

    def authorize_share(self, sid, actor, target, *, role='reader'):
        if role not in ('reader', 'contributor'):
            raise ProductError('invalid_share', 'Droit de partage invalide.', 400)
        actor_id = getattr(actor, 'user_id', actor)
        target_id = getattr(target, 'user_id', target)
        session, dependencies = self._conversation_dependencies(sid, actor_id)
        actor_context = self.context(actor, session['workspace_id'], sid)
        if session['user_id'] != actor_id or 'conversation.share' not in actor_context.permissions:
            raise ProductError('conversation_share_denied', 'Seul le créateur habilité peut partager cette conversation.', 403)
        self.authorize_conversation(sid, actor)
        target_context = self.context(target_id, session['workspace_id'])
        if 'conversation.read' not in target_context.permissions:
            raise ProductError('conversation_share_denied', 'Le destinataire ne peut pas consulter cette conversation.', 403)
        if role == 'contributor' and 'conversation.execute' not in target_context.permissions:
            raise ProductError('conversation_share_denied', 'Le destinataire ne peut pas contribuer à cette conversation.', 403)
        purpose = 'exploit' if role == 'contributor' else 'history'
        for dependency in dependencies:
            try:
                item = self.service(target_context.workspace_id).get(dependency['object_id'],
                    version_id=dependency['version_id'], purpose=purpose, context=target_context)
                if item['status'] != 'certified' or item['heads']['certified'] != dependency['version_id']:
                    raise KnowledgeError('knowledge_not_found', 'Only the published certified version may be shared.', 404)
            except KnowledgeError:
                raise ProductError('conversation_knowledge_share_denied',
                    'Le destinataire n’a pas accès à toutes les connaissances de cet historique.', 403) from None
        return {'authorized': True, 'dependency_count': len(dependencies)}

    def _audience_authorized(self, row, version, policy, context):
        if not context.session_id:
            return True
        parent = self.store.file_session_scope(context.session_id, context.actor_id)
        with state_scope(service=True), self.store.read_db() as db:
            owner = db.execute('SELECT user_id FROM sessions WHERE id=?', (parent,)).fetchone()
            actors = {item['user_id'] for item in db.execute(
                "SELECT user_id FROM collab_session_shares WHERE session_id=? AND status='active'", (parent,))}
            if owner:
                actors.add(owner['user_id'])
        service = self.service(context.workspace_id)
        for actor in actors:
            try:
                self.store.authorize_session(parent, actor)
                target = self.context(actor, context.workspace_id)
            except ProductError:
                # A revoked participant can no longer receive this history.
                continue
            if not service._can(row, version, policy, target, 'history'):
                return False
        return True

    def policy_reader(self, user, workspace_id):
        context = self.context(user, workspace_id)
        value = self.service(workspace_id).workspace_policy(context=context)
        return dict(value['policy'], revision=value['revision'])

    def policy_writer(self, user, workspace_id, body):
        context = self.context(user, workspace_id)
        value = self.service(workspace_id).set_workspace_policy(
            policy={'consult': body['consult'], 'exploit': body['exploit']},
            expected_revision=body['expected_revision'], idempotency_key=body['idempotency_key'], context=context)
        self.flush(context)
        return dict(value['policy'], revision=value['revision'])

    @staticmethod
    def _inbox_scope(workspace_id):
        # Server-owned receipt namespace, never a conversation ID.
        return 'knowledge-inbox:' + workspace_id

    @staticmethod
    def _notification_id(workspace_id, object_id, version_id):
        return 'knowledge-object:' + fingerprint([workspace_id, object_id, version_id])

    def source_session_available(self, item, context):
        if not item.get('session_id'):
            return False
        try:
            session = self.store.session(item['session_id'], context.actor_id)
            return session['workspace_id'] == context.workspace_id
        except ProductError:
            return False

    def _notification(self, workspace_id, item, change='knowledge.proposed'):
        return {'id': self._notification_id(workspace_id, item['id'], item['version_id']),
            'workspace_id': workspace_id, 'object_id': item['id'], 'version_id': item['version_id'],
            'change': change}

    def inbox(self, user, workspace_id, *, limit=50):
        """Reconcile personal notifications and counts with current KM authority.

        Counts never depend on conversation events or transport receipts. This
        also recovers old proposals acknowledged before personal projection.
        """
        context = self.context(user, workspace_id)
        with knowledge_scope(context):
            page = self.service(workspace_id).list(view='proposals', limit=limit, context=context)
        scope = self._inbox_scope(workspace_id)
        notifications = []
        with state_scope(service=True), self.store.db() as db:
            for item in page['items']:
                notification = self._notification(workspace_id, item)
                old = db.execute('''SELECT response FROM frontend_commands
                    WHERE user_id=? AND session_id=? AND key=?''',
                    (context.actor_id, scope, notification['id'])).fetchone()
                if old:
                    notification = json.loads(old['response'])
                else:
                    db.execute('INSERT OR IGNORE INTO frontend_commands VALUES(?,?,?,?,?,?)',
                        (context.actor_id, scope, notification['id'], 'knowledge.inbox.projected',
                         fingerprint([workspace_id, item['id'], item['version_id']]),
                         json.dumps(notification, separators=(',', ':'))))
                notifications.append(notification)
        return {'workspace_id': workspace_id, 'pending_count': page['total'],
            'items': [self.decorate(item, context) for item in page['items']], 'notifications': notifications}

    def flush(self, context, *, limit=100):
        """Commit a personal object projection before acknowledging the outbox.

        The command journal supplies an event receipt and one personal record
        per object/version. Conversation events are optional invalidations.
        """
        def projection_context(candidate):
            current = self.context(candidate.actor_id, candidate.workspace_id)
            return replace(current, permissions=current.permissions | {'knowledge.outbox.read'}, caller='operator')
        internal = projection_context(context)
        canonical = self.service(context.workspace_id)
        reader = KnowledgeService(canonical.connect_factory, revalidate=projection_context)
        events = reader.outbox(limit=limit, context=internal)['items']
        projected = 0
        for event in events:
            payload = event['payload']
            session_id, recipient = payload.get('session_id'), payload.get('requester_id')
            recipient_context = None
            if recipient:
                try:
                    recipient_context = self.context(recipient, context.workspace_id)
                    canonical.get(event['object_id'], version_id=payload.get('version_id', ''), context=recipient_context)
                except (KnowledgeError, ProductError):
                    recipient_context = None
            if recipient_context is not None:
                key = 'knowledge-outbox:' + event['id']
                scope = self._inbox_scope(context.workspace_id)
                request_hash = fingerprint({'event_id': event['id'], 'payload': payload})
                safe = {'id': event['object_id'], 'version_id': payload.get('version_id'),
                    'state_revision': payload.get('state_revision'), 'change': event['topic']}
                notification = self._notification(context.workspace_id, safe, event['topic'])
                source_available = bool(session_id) and self.source_session_available(
                    {'session_id': session_id}, recipient_context)
                with state_scope(service=True), self.store.db() as db:
                    if getattr(db, 'is_postgres', False):
                        db.lock_resources([('knowledge_projection', recipient + ':' + scope + ':' + notification['id'])])
                    old = db.execute('''SELECT input_hash FROM frontend_commands
                        WHERE user_id=? AND session_id=? AND key=?''', (recipient, scope, key)).fetchone()
                    if old is not None and old['input_hash'] != request_hash:
                        raise ProductError('knowledge_projection_conflict', 'La projection doit être réconciliée.', 409)
                    if old is None:
                        previous = db.execute('''SELECT input_hash FROM frontend_commands
                            WHERE user_id=? AND session_id=? AND key=?''', (recipient, session_id or '', key)).fetchone()
                        if previous is not None and previous['input_hash'] != request_hash:
                            raise ProductError('knowledge_projection_conflict', 'La projection doit être réconciliée.', 409)
                        sequence = None
                        if source_available and previous is None:
                            sequence = self.store._event(db, session_id, 'knowledge.changed', safe, audience=recipient)
                        db.execute('INSERT INTO frontend_commands VALUES(?,?,?,?,?,?)',
                            (recipient, scope, key, 'knowledge.projected', request_hash,
                             json.dumps({'sequence': sequence}, separators=(',', ':'))))
                        db.execute('''INSERT INTO frontend_commands VALUES(?,?,?,?,?,?)
                            ON CONFLICT(user_id,session_id,key) DO UPDATE SET response=excluded.response''',
                            (recipient, scope, notification['id'], 'knowledge.inbox.projected',
                             fingerprint([context.workspace_id, event['object_id'], payload.get('version_id')]),
                             json.dumps(notification, separators=(',', ':'))))
                        projected += 1
            reader.acknowledge_outbox(event['id'], context=internal)
        return {'projected': projected, 'processed': len(events), 'may_have_pending': len(events) == limit}

    def annotation_reader(self, session_id, actor_user_id, resource):
        session = self.store.session(session_id, actor_user_id)
        ctx = self.context(actor_user_id, session['workspace_id'], session_id)
        return self.service(ctx.workspace_id).annotations_for_resources([resource], context=ctx)

    def decorate(self, item, context):
        result = dict(item, capabilities=dict(item['capabilities']),
            source_session_available=self.source_session_available(item, context))
        if item['requester_id'] != context.actor_id and not (item.get('legacy_review_required')
                and 'knowledge.review' in context.permissions):
            return result
        # The canonical item was admitted first. Bounded service metadata can
        # identify an unavailable review without reopening its conversation.
        with state_scope(service=True), self.store.read_db() as db:
            row = db.execute('''SELECT v.id AS operation_id,v.session_id,t.id AS task_id,t.status,s.status AS session_status
                FROM knowledge_verifications v LEFT JOIN tasks t ON t.session_id=v.session_id
                LEFT JOIN sessions s ON s.id=v.session_id
                WHERE v.workspace_id=? AND v.actor_id=? AND v.object_id=?
                ORDER BY CASE WHEN t.status IN ('queued','running','waiting','finalizing') THEN 0 ELSE 1 END,
                    v.created_at DESC,v.id DESC,t.created_at DESC LIMIT 1''',
                (context.workspace_id, context.actor_id, item['id'])).fetchone()
        if row:
            available = row['session_status'] == 'active' and row['status'] is not None
            if available:
                try:
                    self.store.authorize_session(row['session_id'], context.actor_id)
                except ProductError:
                    available = False
            result['verification'] = {'operation_id': row['operation_id'], 'session_id': row['session_id'],
                'status': row['status'] if available else 'unavailable', 'available': available,
                'relaunch_required': not available}
            if available:
                with self.store.read_db() as db:
                    receipt = db.execute('''SELECT payload FROM events WHERE session_id=? AND task_id=?
                        AND type='assistant.final' ORDER BY sequence DESC LIMIT 1''',
                        (row['session_id'], row['task_id'])).fetchone()
                outcome = json.loads(receipt['payload']).get('verification_outcome') if receipt else None
                if isinstance(outcome, dict) and outcome.get('object_id') == item['id']:
                    if outcome.get('version_id') == item['version_id']:
                        result['verification']['outcome'] = outcome
                    else:
                        result['verification']['outcome'] = {'schema_version': 1, 'status': 'unqualified',
                            'reason': 'target_version_changed', 'checks': [], 'evidence_ids': []}
                elif row['status'] in ('completed', 'failed', 'interrupted', 'cancelled'):
                    result['verification']['outcome'] = {'schema_version': 1,
                        'status': 'unqualified' if row['status'] == 'completed' else 'interrupted',
                        'reason': 'verification_receipt_unavailable', 'checks': [], 'evidence_ids': []}
            if available and row['status'] in ('queued', 'running', 'waiting', 'finalizing'):
                result['capabilities']['can_verify'] = False
                if result.get('relation_cardinality'):
                    result['relation_cardinality'] = dict(result['relation_cardinality'], can_complete=False)
        return result
