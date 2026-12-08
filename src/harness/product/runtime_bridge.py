"""Private MCP composition using the existing registry, runtime and action gate.

Permissions are scoped by administrator-defined workspace. A source subset must
be represented by its own workspace/config/state; cached metadata and KM are not
silently re-labelled as safe when a source policy changes.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from contextlib import contextmanager
import ipaddress
import hashlib
import re
from pathlib import Path
import secrets
from threading import RLock
from urllib.parse import urlparse

from .store import ProductError, fingerprint
from .lifecycle import drain_tasks
from .turn_authority import require_turn_identity, turn_deadline


class RuntimeBridge:
    def __init__(self, config, scope_store=None, private_roots=(), *, connector_registry=None):
        self.config=config
        if connector_registry is None:
            from harness.connectors import default_registry
            connector_registry=default_registry()
        self.connector_registry=connector_registry
        self.scope_store=scope_store
        self.private_roots=tuple(Path(p).resolve() for p in private_roots)
        self.runtimes={}
        self.runtime_fingerprints={}
        self.state_owners={}
        self._runtime_lock=RLock()
        self.closed=False

    def inspect_scope(self, workspace):
        if workspace.config_path is None:
            raise ProductError('workspace_not_configured','Les connexions de cet espace doivent être configurées.',503)
        from harness.config import Config
        base=Config.load(workspace.config_path, connector_registry=self.connector_registry)
        public_root=(workspace.exposed_root or self.config.state/'public'/hashlib.sha256(workspace.id.encode()).hexdigest()).resolve()
        protected=[base.state,self.config.state/'product.sqlite3']
        protected.extend(w.config_path for w in self.config.workspaces if w.config_path)
        if self.config.provider_config:
            protected.append(Path(self.config.provider_config).resolve())
        if any(path.is_relative_to(public_root) for path in protected):
            raise ProductError('workspace_exposes_operator_state','Le répertoire public ne doit contenir ni configuration opérateur ni état interne.',503)
        private=[base.state,*self.private_roots,self.config.state/'workers',
                 self.config.state/'credentials',self.config.state/'secrets',
                 Path('/proc'),Path('/sys'),Path('/dev'),Path('/run/secrets')]
        for other in self.config.workspaces:
            if other.config_path and other.config_path!=workspace.config_path:
                try:
                    private.append(Config.load(other.config_path, connector_registry=self.connector_registry).state)
                except (ValueError,OSError):
                    raise ProductError('workspace_configuration_unavailable',
                        'Les frontières des espaces doivent être validées avant exposition des fichiers.',503) from None
        if workspace.documents_root is not None:
            documents=workspace.documents_root.resolve()
            trusted_documents=False
            managed=self.config.state/'managed-workspaces'/hashlib.sha256(workspace.id.encode()).hexdigest()
            if (self.scope_store is not None and workspace.config_path==managed/'config'/'harness.toml'
                    and documents==managed/'documents' and public_root==managed/'public'):
                from .workspace_resolution import resolve_workspace
                admitted=resolve_workspace(self.config,self.scope_store,workspace.id,connector_registry=self.connector_registry)
                trusted_documents=(admitted is not None and admitted.config_path==workspace.config_path
                    and admitted.documents_root==documents and admitted.conversation_files_root==managed/'conversations')
            document_private=[*private,*(() if trusted_documents else (self.config.state,)),*protected,
                Path.home()/'.codex',Path.home()/'.claude',Path.home()/'.ssh']
            document_private.extend(w.conversation_files_root for w in self.config.workspaces if w.conversation_files_root)
            if any(documents.is_relative_to(root) or root.is_relative_to(documents) for root in document_private):
                raise ProductError('workspace_exposes_operator_state',
                    'Les documents communs doivent être séparés des configurations, des secrets et des conversations privées.',503)
        if any(public_root.is_relative_to(root) or root.is_relative_to(public_root) for root in private):
            raise ProductError('workspace_exposes_operator_state',
                'Le répertoire public doit être séparé des états internes, des workers et des secrets.',503)
        if not base.compatibility:
            raise ProductError('catalog_not_admitted','Le catalogue ISO de cet espace doit être configuré.',503)
        if set(workspace.sources)!=set(base.sources):
            raise ProductError('source_scope_not_admitted',
                'Cet espace exige une configuration et un état dédiés à ses seules sources autorisées.',503)
        if base.state in self.state_owners and self.state_owners[base.state]!=workspace.id:
            raise ProductError('workspace_state_shared','Deux espaces ne peuvent partager le même état métier.',503)
        if base.authorization.mode!='required':
            raise ProductError('authorization_policy_not_admitted','Le consentement du runtime doit être obligatoire.',503)
        if '*' in base.grants or not set(workspace.capabilities)<=set(base.grants):
            raise ProductError('permissions_not_admitted','Les permissions de cet espace doivent être explicites et compatibles.',503)
        from .source_identity import identities
        effective=identities(base.sources,base.workspace,workspace.source_namespaces, connector_registry=self.connector_registry)
        logical = self.config.persistence is not None and self.config.persistence.mode=='postgres'
        scope_sources = base.sources
        if logical:
            # Filesystem placement is not a PostgreSQL authority identifier.
            # File-backed connectors still require a reviewed stable namespace
            # before their location can be changed without adopting other data.
            effective = {name: ({key:value for key,value in value.items() if key!='paths'}
                               if name in workspace.source_namespaces else value)
                         for name,value in effective.items()}
            scope_sources = {name:{key:value for key,value in settings.items()
                                    if key not in {'location','run_results'} or name not in workspace.source_namespaces}
                             for name,settings in base.sources.items()}
        scope=fingerprint({'schema_version':1,'workspace_id':workspace.id,'issuer':self.config.issuer,
                           'sources':scope_sources,'effective_source_identities':effective,
                           'public_root':None if logical else str(public_root)})
        current=fingerprint({'scope':scope,'grants':workspace.capabilities,'profile':workspace.profile,
                             'policy_version':workspace.policy_version,
                             'configuration_sha256':hashlib.sha256(workspace.config_path.read_bytes()).hexdigest()})
        return base,public_root,scope,current

    def runtime(self, workspace, principal=None):
        with self._runtime_lock:
            return self._runtime(workspace, principal)

    def _runtime(self, workspace, principal=None):
        if self.closed:
            raise ProductError('server_stopping','Le serveur est en cours d’arrêt.',503)
        from harness.app import create_app
        base,public_root,scope,current=self.inspect_scope(workspace)
        public_root.mkdir(parents=True,exist_ok=True,mode=0o700)
        if workspace.id in self.runtimes:
            if self.runtime_fingerprints[workspace.id]!=current:
                raise ProductError('workspace_runtime_reload_required',
                    'La configuration active a changé. L’opérateur doit arrêter et réadmettre cet espace avant reprise.',503)
            return self.runtimes[workspace.id]
        if self.scope_store is not None:
            if self.config.persistence is not None and self.config.persistence.mode=='postgres':
                from harness.persistence.inspection import namespace_is_empty
                logical_settings=self.config.persistence.scoped(self.config.tenant_id+'/'+workspace.id)
                state_key='postgres:'+logical_settings.namespace
                known=self.scope_store.runtime_scope(state_key) if hasattr(self.scope_store,'runtime_scope') else None
                empty=False if known is not None else namespace_is_empty(logical_settings)
            else:
                state_key=base.state
                empty=not base.state.exists() or not any(p.is_file() or p.is_symlink() for p in base.state.rglob('*'))
            self.scope_store.claim_runtime_scope(workspace.id,state_key,scope,state_is_empty=empty)
        # Prevent accidental privilege inheritance when the service config grants more.
        settings = self.config.persistence
        if settings is not None:
            settings = settings.scoped(self.config.tenant_id + '/' + workspace.id)
        scoped=replace(base,grants=workspace.capabilities,persistence=settings)
        runtime=create_app(scoped,public_workspace=public_root,connector_registry=self.connector_registry)
        self.state_owners[base.state]=workspace.id
        self.runtimes[workspace.id]=runtime
        self.runtime_fingerprints[workspace.id]=current
        return runtime

    def close(self):
        with self._runtime_lock:
            self.closed=True
            for runtime in self.runtimes.values():
                runtime.store.close()

    def admit(self,binding):
        workspace=self.config.workspace(binding.get('workspace_id'))
        if not workspace or binding.get('policy_version')!=workspace.policy_version or binding.get('profile')!=workspace.profile:
            raise ProductError('workspace_readmission_required','La liaison de cet espace doit être réadmise.',409)
        self.runtime(workspace)
        return workspace


class MCPBroker:
    """A private URL, distinct unguessable credentials and native MCP per binding.

    Only loopback peers may reach this ASGI application. Worker deployment on a
    separate machine requires an independently qualified authenticated private
    transport; the public ingress must not expose /internal.
    """
    def __init__(self,config,bridge,product_store):
        self.config=config
        self.bridge=bridge
        self.store=product_store
        self.identities={}
        self.bindings={}
        self.tasks=[]
        self.closed=False
        self.shutdown_timeout=1.0
        self._identity_lock=asyncio.Lock()
        from .projection_delivery import ProjectionRepairs
        self._projection_repairs=ProjectionRepairs()

    @staticmethod
    def _key(binding):
        return (binding['user_id'],binding['workspace_id'],binding['binding_id'],binding['task_id'])

    def _check_open(self):
        if self.closed:
            raise ProductError('server_stopping','Le serveur est en cours d’arrêt.',503)

    def _existing_identity(self,key):
        self._check_open()
        if key in self.bindings:
            return self.bindings[key]
        if len(self.identities)>=1000:
            raise ProductError('mcp_capacity_reached','Limite de sessions MCP atteinte.',429)
        return None

    def identity(self,binding):
        """Compatibility entry for an already running synchronous caller."""
        self._check_open()
        self.bridge.admit(binding)
        key=self._key(binding)
        existing=self._existing_identity(key)
        return existing or self._activate_identity(self._prepare_identity(binding,key))

    async def identity_async(self,binding):
        """Prepare state in a thread; activate MCP on its owning event loop."""
        self._check_open()
        await asyncio.to_thread(self.bridge.admit,binding)
        key=self._key(binding)
        async with self._identity_lock:
            existing=self._existing_identity(key)
            if existing:
                return existing
            prepared=await asyncio.to_thread(self._prepare_identity,binding,key)
            return self._activate_identity(prepared)

    def recover_task(self,binding):
        """Rebuild presentation only for an admitted active task identity."""
        key=self._key(binding)
        record=next((item for item in self.identities.values() if item['key']==key),None)
        if record is None:return 0
        projection=record.get('runtime_projection')
        return projection.recover() if projection is not None else 0

    def recover_session(self,session_id,actor_id):
        """Queue bounded current-authority repair without provider admission."""
        from .projection_delivery import recover_orphaned_session
        self.store.authorize_session(session_id,actor_id)
        return self._projection_repairs.submit((session_id,actor_id),
            lambda after:recover_orphaned_session(self,session_id,actor_id,after=after,
                exclude_tasks={record['binding']['task_id'] for record in tuple(self.identities.values())
                    if record['binding'].get('session_id')==session_id and record['binding'].get('user_id')==actor_id}))

    def public_catalog(self,binding):
        """Exact server-selected names; a model never supplies this boundary."""
        self.bridge.admit(binding)
        workspace=self.config.workspace(binding['workspace_id'])
        runtime=self.bridge.runtime(workspace)
        from .knowledge_capabilities import discovery
        from harness.transports.tool_names import public_tool_names
        knowledge=getattr(self,'knowledge',None)
        if knowledge:
            context=knowledge.context(binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model')
            permissions=context.permissions if binding.get('role','main')=='main' else context.permissions-{'knowledge.propose'}
            if binding.get('knowledge_proposals_forbidden_by_request'):
                permissions=permissions-{'knowledge.propose'}
            descriptors=discovery([runtime.registry.get(d['name']) for d in runtime.registry.describe()],permissions)
        else:descriptors=runtime.registry.describe()
        documents=getattr(self,'documents',None)
        if (documents and knowledge and binding.get('role','main')=='main'
                and {'document.read','document.render'}<=permissions):
            from .document_outputs import render_descriptor
            descriptors.append(render_descriptor())
        from harness.transports.tool_names import public_capabilities
        binding['methodology_capabilities'] = {
            d['mcp_tool_name']: d['semantics'] for d in public_capabilities(descriptors) if d.get('semantics')}
        return public_tool_names(descriptors)

    def methodology_snapshot(self, binding):
        """Read only this task's canonical observations under current authority."""
        from contextlib import nullcontext
        knowledge=getattr(self,'knowledge',None)
        admin=getattr(knowledge,'admin',None)
        # One synchronous read evaluation reuses connections and IAM facts. Its
        # exit fence rereads current authority before any observation is returned.
        with admin.evaluation() if admin is not None else nullcontext():
            before=(knowledge.context(binding['user_id'],binding['workspace_id'],
                binding['session_id'],binding['task_id'],'model') if admin is not None else None)
            records=self._methodology_snapshot(binding)
        if before is not None:
            from .read_evaluation import fresh
            with fresh():
                after=knowledge.context(binding['user_id'],binding['workspace_id'],
                    binding['session_id'],binding['task_id'],'model')
            if before!=after:
                raise ProductError('authorization_changed','Le périmètre a changé pendant la revue.',403)
        return records

    def _catalog_authority_scope(self, workspace):
        from .methodology_catalog_authority import catalog_authority_scope
        current = getattr(self.bridge, 'runtime_fingerprints', {}).get(workspace.id)
        if not isinstance(current, str) or not re.fullmatch('[a-f0-9]{64}', current):return None
        refresh = self.config.catalog_refresh
        return catalog_authority_scope(current,
            [policy for policy in refresh.policies if policy.workspace_id == workspace.id],
            bool(refresh.interval_seconds))

    def methodology_catalog_authority(self, binding, observations):
        """Recheck metadata heads without rerunning source handlers or measurements."""
        from .methodology_catalog_authority import catalog_recheck_needed, recheck_catalog_authority
        if not catalog_recheck_needed(observations, clock=self.store.clock):return None
        identity = next((item for item in self.identities.values()
            if item['key'] == self._key(binding)), None)
        expected = identity.get('catalog_authority_scope') if identity is not None else None
        if expected is None:return None
        self._authorize_request(binding)
        workspace = self.config.workspace(binding['workspace_id'])
        runtime = self.bridge.runtime(workspace)
        if expected is None or expected != self._catalog_authority_scope(workspace):return None
        refresh = self.config.catalog_refresh
        projection_scope = getattr(identity.get('runtime_projection'), 'authority_scope', None)
        source_policy = (getattr(runtime, 'source_access_policy', None)
            or getattr(runtime.data_service, 'access_policy', None))
        if getattr(source_policy, 'actor_scoped', False) and not callable(projection_scope):return None
        from contextlib import nullcontext
        with projection_scope() if callable(projection_scope) else nullcontext():
            result = recheck_catalog_authority(observations, runtime.data_service,
                policies=[policy for policy in refresh.policies if policy.workspace_id == workspace.id],
                maintenance_enabled=bool(refresh.interval_seconds), scope_fingerprint=expected,
                clock=self.store.clock)
        self._authorize_request(binding)
        if (self.bridge.runtime(workspace) is not runtime
                or expected != self._catalog_authority_scope(workspace)):
            raise ProductError('workspace_runtime_reload_required',
                'La configuration du catalogue a changé pendant la relecture.', 503)
        return result

    def _methodology_snapshot(self, binding):
        scope=fingerprint({'tenant':self.config.tenant_id,'workspace':binding['workspace_id']})
        records=[]
        for record in tuple(self.identities.values()):
            if record['key']!=self._key(binding):
                continue
            delivery=record.get('result_delivery')
            if delivery is None:
                return []
            with self.store.read_db() as database:
                root=self.store._root_dispatch_task(database,binding['task_id'])
                field='root_task_id' if binding.get('role','main')=='main' and root['id']==binding['task_id'] else 'task_id'
                runs=[row['run_id'] for row in database.execute(
                    'SELECT run_id FROM product_runtime_runs WHERE scope_id=? AND '+field+
                    '=? AND actor_user_id=? ORDER BY created_at',
                    (scope,binding['task_id'],binding['user_id'])).fetchall()]
            # Batch SQL parameters, never impose an investigation call quota.
            # The task deadline and normal context projection remain separate.
            calls=[]
            with delivery.runtime.store._lock:
                for start in range(0,len(runs),400):
                    batch=runs[start:start+400]
                    placeholders=','.join('?' for _ in batch)
                    calls.extend(delivery.runtime.store._connection.execute(
                        'SELECT id,finished_at FROM calls WHERE run_id IN ('+placeholders+
                        ') AND status IN (?,?) ORDER BY finished_at,id',
                        (*batch,'completed','failed')).fetchall())
            calls.sort(key=lambda row:(row['finished_at'],row['id']))
            prior_reads=set()
            for call in calls:
                raw=delivery.runtime.store.get_call(call['id'])
                if raw['capability']=='harness.read_result':
                    # A page is transport work, not a second business result.
                    origin=raw['arguments'].get('result_id')
                    if isinstance(origin,str):
                        delivery._load(origin)
                        prior_reads.add(origin)
                    page=(raw.get('result') or {}).get('data') or {}
                    records.append({'call_id':raw['id'],'name':raw['capability'],
                        'arguments':raw['arguments'],'result':{'ok':raw['status']=='completed',
                            'data':{key:page[key] for key in ('result_id','offset','returned','complete',
                                'next_offset','view_sha256') if key in page},
                            'methodology':{'phase':'journal_read'}}})
                    continue
                row,result=delivery._load(call['id'])
                records.append({'call_id':row['id'],'name':row['capability'],
                    'arguments':row['arguments'],'result':result.to_dict()})
            intent=binding.get('methodology_intent') or {}
            if intent.get('reuse_requested'):
                from .methodology_reuse import AUTHORITY
                from harness.core import StoreError
                known={item['call_id'] for item in records}
                denied=0
                references=[*(binding.get('context_evidence_references') or []),
                    *({'result_id':identifier,'authority':AUTHORITY} for identifier in prior_reads)]
                for reference in references:
                    identifier=reference.get('result_id') if isinstance(reference,dict) else None
                    if (not isinstance(identifier,str) or not re.fullmatch('[a-f0-9]{32}',identifier)
                            or reference.get('authority')!=AUTHORITY or identifier in known):
                        continue
                    try:
                        row,result=delivery._load(identifier)
                    except (StoreError,PermissionError):
                        denied+=1
                        continue
                    known.add(identifier)
                    if row['run_id'] in runs:
                        continue
                    records.append({'call_id':row['id'],'name':row['capability'],
                        'arguments':row['arguments'],'result':result.to_dict(),
                        'reuse_context':{'schema_version':1,'authority':AUTHORITY,
                            'source_reexecuted':False,'new_measurement':False,
                            'freshness_rechecked':False}})
                binding['methodology_reuse_coverage']={'denied':denied,
                    'scope':'authorized_prior_receipts_in_current_conversation',
                    'reference_coverage':binding.get('context_reference_coverage')}
            return records
        return records

    def methodology_relation_context(self, binding, predicate_key):
        """Only committed source observations can bind a relation's wider scope."""
        if not isinstance(predicate_key,str) or not re.fullmatch('[a-f0-9]{64}',predicate_key):
            return None
        contexts=[]
        for row in self.methodology_snapshot(binding):
            result=row['result']
            review=(result.get('methodology') or {}).get('review') or {}
            populations=review.get('population_scopes') or {}
            for relation in review.get('relations',[]):
                if relation.get('predicate_key')!=predicate_key:
                    continue
                reference=relation.get('population_scope_ref')
                population=(populations.get(reference) if isinstance(populations,dict) else
                    next((p for p in populations if p.get('id')==reference),None))
                if not isinstance(population,dict):
                    continue
                contexts.append({'schema_version':1,'predicate_key':predicate_key,
                    **{key:relation[key] for key in ('semantic_scope','population_status','population_scope_ref',
                        'pair_predicates','unresolved_population_predicates') if key in relation},
                    'population_context':population,
                    **{key:population[key] for key in ('source_resources','sources',
                        'source_resolution_complete','unresolved_source_count') if key in population}})
        if not contexts:
            return None
        unique={fingerprint(value):value for value in contexts}
        if len(unique)==1:
            return next(iter(unique.values()))
        items=list(unique.values())
        populations=[item['population_context'] for item in items]
        return {'schema_version':1,'predicate_key':predicate_key,
            'semantic_scope':'binary_join_predicate_only','population_status':'unresolved',
            'population_contexts':populations,
            'source_resources':sorted({value for item in items for value in item.get('source_resources',())}),
            'sources':sorted({value for item in items for value in item.get('sources',())}),
            'source_resolution_complete':all(item.get('source_resolution_complete') is True for item in items),
            'unresolved_source_count':sum(item.get('unresolved_source_count',0) for item in items)}

    def context_capacity(self,binding):
        """Read the owning task's current capacity without executing an operation."""
        from harness.context.results import MINIMUM_DELIVERY_TOKENS
        for record in tuple(self.identities.values()):
            if record['key']!=self._key(binding):continue
            budget=record.get('context_budget')
            if budget is None:return None
            current=budget.snapshot()
            return {'observation_revision':current.observation_revision,'result_limit':current.result_limit,
                'available_tokens':current.available,'minimum_delivery_tokens':MINIMUM_DELIVERY_TOKENS}
        return None

    def context_recovery_candidate(self,binding):
        """Expose only a corrected, unexecuted refusal to the trusted controller."""
        from harness.transports.tool_names import public_capabilities
        from harness.transports.controls import CONTROL_NAMES
        for record in tuple(self.identities.values()):
            if record['key']!=self._key(binding):continue
            service=record.get('result_delivery')
            if service is None:return None
            candidate=service.recovery_candidate()
            if candidate is None:return None
            names={item['name']:item['mcp_tool_name']
                for item in public_capabilities(service.runtime.registry.describe())}
            names.update({value:key for key,value in CONTROL_NAMES.items()})
            name=names.get(candidate['capability'])
            if name is None:return None
            return {**candidate,'tool_name':name}
        return None

    def update_context_budget(self, binding, event_type, payload):
        """Trusted provider observations rebase a task's MCP token reservations."""
        if event_type not in ('context.usage','context.preflight','context.compaction','internal.context'):
            return
        if not isinstance(payload,dict):return
        selected=binding.get('selection') or {}
        model=selected.get('model_id') or binding.get('effective_context_model_id')
        if payload.get('model_id') is not None and model is not None and payload['model_id']!=model:return
        if (payload.get('provider_instance_id') is not None and selected.get('provider_instance_id') is not None
                and payload['provider_instance_id']!=selected['provider_instance_id']):return

        native_increment=event_type=='internal.context'
        if native_increment and (binding.get('provider') not in ('codex','claude')
                or payload.get('source')!=binding['provider']+'.native.preflight'
                or payload.get('scope')!='native_request_increment' or payload.get('status')!='estimated'
                or payload.get('schemas_included') is not True or payload.get('sdk_history_included') is not False):
            return

        for record in tuple(self.identities.values()):
            if record['key'] != self._key(binding):
                continue
            budget = record.get('context_budget')
            if budget is None:
                return
            if native_increment:
                from harness.context import TokenEstimate
                used=payload.get('estimated_input_tokens')
                method=payload.get('estimate_method')
                exact=payload.get('estimate_exact')
                if (type(used) is int and 0<=used<=2**53-1 and type(exact) is bool
                        and isinstance(method,str) and 0<len(method)<=160):
                    budget.raise_input_floor(TokenEstimate(used,method,exact))
                return
            if event_type=='context.compaction':
                status=payload.get('status')
                if status=='compacting' and not record.get('context_compacting'):
                    budget.mark_compaction()
                    record['context_compacting']=True
                    record['context_compaction_complete']=False
                elif status=='awaiting_update' and record.get('context_compacting'):
                    record['context_compaction_complete']=True
                return
            maximum = payload.get('max_tokens')
            if type(maximum) is not int or maximum < 1:
                maximum = None
            configured = binding.get('model_context_limit')
            if type(configured) is int and configured > 0 and maximum:
                maximum = min(maximum, configured)
            if event_type == 'context.usage':
                used = payload.get('used_tokens')
                if type(used) is int and 0 <= used <= 2**53-1:
                    from .native_receipts import accepted_context_observation
                    position=accepted_context_observation(binding,payload,record.get('context_observation_cursor'))
                    if 'context_observation' in payload and position is None:return
                    if position is not None:record['context_observation_cursor']=position
                    if position is None and payload.get('source') in ('codex.native.last','claude.native.message'):
                        # An unqualified native protocol has no safe ordering
                        # fence: it can add pressure, never free an estimate or
                        # consume the pending compaction boundary.
                        current=budget.snapshot()
                        budget.update(observed_input_tokens=max(used,current.components.get('provider_input',0)))
                        return
                    budget.observe(used, total=maximum,
                        after_compaction=record.get('context_compaction_complete') is True and position is not None)
                    acknowledged=payload.get('acknowledged_delivery_ids')
                    expected={'codex':'codex.native.last','claude':'claude.native.message'}
                    if (position is not None and binding.get('provider') in expected and payload.get('source')==expected[binding['provider']]
                            and isinstance(acknowledged,list) and len(acknowledged)<=4096
                            and all(isinstance(value,str) and re.fullmatch('[a-f0-9]{32}',value) for value in acknowledged)):
                        budget.acknowledge_deliveries(acknowledged)
                    if record.get('context_compaction_complete') and position is not None:
                        record['context_compacting']=False
                        record['context_compaction_complete']=False
            else:
                from harness.context import TokenEstimate
                used = payload.get('estimated_input_tokens')
                method = payload.get('estimate_method')
                exact = payload.get('estimate_exact')
                if (type(used) is int and 0 <= used <= 2**53-1 and type(exact) is bool
                        and isinstance(method,str) and 0 < len(method) <= 160):
                    budget.observe_preflight(TokenEstimate(used,method,exact), total=maximum)
            return

    async def prepare_model_context(self,binding):
        """Attach admitted schemas and authorized prior evidence, without source IO."""
        token=await self.identity_async(binding)
        record=self.identities[token]
        tools=await record['server'].list_tools()
        binding['model_tool_schemas']=[tool.model_dump(exclude_none=True) for tool in tools]
        binding['methodology_capabilities']={
            tool.name: tool.meta['harness/semantics'] for tool in tools
            if tool.meta and tool.meta.get('harness/semantics')}
        binding['model_mcp_instructions']=record['server'].instructions
        delivery=record['result_delivery']

        def references():
            workspace=self.config.workspace(binding['workspace_id'])
            scope=fingerprint({'tenant':self.config.tenant_id,'workspace':workspace.id})
            with self.store.db() as db:
                rows=db.execute('''SELECT run_id FROM product_runtime_runs
                    WHERE scope_id=? AND session_id=? AND actor_user_id=?
                    ORDER BY created_at DESC LIMIT 13''',
                    (scope,binding['session_id'],binding['user_id'])).fetchall()
            runs=[row['run_id'] for row in rows[:12]]
            if not runs:
                return [],{'complete':True,'returned':0,'denied':0,'limit':24}
            parameters=','.join('?' for _ in runs)
            with delivery.runtime.store._lock:
                calls=delivery.runtime.store._connection.execute(
                    'SELECT id,capability FROM calls WHERE run_id IN ('+parameters+
                    ') AND status IN (?,?) ORDER BY finished_at DESC LIMIT 25',
                    (*runs,'completed','failed')).fetchall()
            refs,denied,seen=[],0,set()
            from harness.core import StoreError
            for row in calls[:24]:
                try:
                    identifier=row['id']
                    if row['capability']=='harness.read_result':
                        identifier=delivery.runtime.store.get_call(identifier)['arguments'].get('result_id')
                    if row['capability']=='harness.capabilities' or identifier in seen:
                        continue
                    original,result=delivery._load(identifier)
                except (StoreError,PermissionError):
                    denied+=1
                    continue
                seen.add(identifier)
                refs.append({'result_id':identifier,'run_id':result.run_id,
                    'evidence_ids':result.evidence_ids,'capability':original['capability'],
                    'reader':'harness_read_result','authority':'current_server_authorized_journal'})
            return refs,{'complete':len(rows)<=12 and len(calls)<=24 and not denied,
                'returned':len(refs),'denied':denied,'limit':24,
                'scope':'recent_results_in_current_conversation',
                'older_results_retained_in_server_journal':True}

        refs,coverage=await asyncio.to_thread(references)
        anchor=binding.get('context_anchor')
        if isinstance(anchor,dict):
            anchor['evidence_references']=refs
            anchor['reference_coverage']=coverage
        binding['context_evidence_references']=refs
        binding['context_reference_coverage']=coverage
        from harness.context.contracts import model_tool_contracts
        record['context_budget'].update(schemas=model_tool_contracts(binding['model_tool_schemas']),
            anchor=binding.get('context_anchor') or {})

    def revalidate_context_result(self,binding,payload):
        """Refresh only a model-history copy, under the current task authority."""
        from harness.core import Failure,Result,StoreError
        identifier=payload.get('call_id') if isinstance(payload,dict) else None
        if not identifier:
            raise StoreError('context_result_unverifiable','Une ancienne réponse ne dispose pas de référence vérifiable.')
        for record in tuple(self.identities.values()):
            if record['key']!=self._key(binding):
                continue
            delivery=record.get('result_delivery')
            if delivery is None:
                break
            def closed_failure(record,code,*,rejected):
                if not isinstance(code,str) or not re.fullmatch('[a-z][a-z0-9_]{0,127}',code):
                    raise StoreError('context_result_unverifiable','Le refus antérieur ne peut pas être vérifié.')
                value=Result(ok=False,error=Failure(code,
                    'Cet appel a échoué ou a été refusé ; aucune donnée n’est fournie dans ce reçu.'),
                    run_id=record['run_id'],call_id=identifier,
                    methodology={'schema_version':1,'phase':'admission_refusal' if rejected else 'execution_failure',
                        'current_identity_checked':True,'original_failure_preserved':True,
                        'source_reexecuted':False,'business_data_redacted':True})
                authorize=delivery.authorize_result
                if not callable(authorize):
                    raise StoreError('context_result_unverifiable','L’autorité de relecture est indisponible.')
                # A refusal reveals no source result. Requiring the refused
                # source grant again would prevent explaining that very denial.
                # The control retains ALL identity, lease, connection, role,
                # actor, conversation and workspace checks of this composition.
                checked=authorize({'run_id':record['run_id'],'capability':'harness.capabilities','arguments':{}},value)
                if not isinstance(checked,Result) or checked.ok or checked.data is not None:
                    raise StoreError('context_result_unverifiable','Le refus ne peut pas être livré.')
                return value.to_dict()
            try:
                row=delivery.runtime.store.get_call(identifier)
            except StoreError as error:
                if error.code!='result_unavailable':raise
                refusal=delivery.runtime.store.get_rejection(identifier)
                return closed_failure(refusal,refusal['code'],rejected=True)
            stored=row.get('result')
            if (row.get('status')=='failed' and isinstance(stored,dict) and stored.get('ok') is False
                    and stored.get('data') is None and isinstance(stored.get('error'),dict)):
                return closed_failure(row,stored['error'].get('code'),rejected=False)
            if row['capability']=='harness.read_result':
                scope=fingerprint({'tenant':self.config.tenant_id,'workspace':binding['workspace_id']})
                owner=self.store.authorize_runtime_run(scope,row['run_id'],binding)
                if owner['actor_user_id']!=binding['user_id']:
                    raise StoreError('result_scope_denied','Ce résultat appartient à un autre demandeur.')
                # The original page is read under current permissions. It is a
                # journal read, never a source analysis or a model tool replay.
                page=delivery.read(row['arguments'])
                result=Result.from_dict(row['result'])
                result.data=page
            else:
                _,result=delivery._load(identifier)
            # History copies are bounded before request-level compaction. Do
            # not reserve twice for facts already counted in the request body.
            return delivery._project(row['capability'],row['arguments'],result,
                delivery.policy.max_single_tool_tokens).to_dict()
        raise StoreError('context_result_unverifiable','Le contexte de relecture des preuves est indisponible.')

    def _prepare_identity(self,binding,key):
        workspace=self.config.workspace(binding['workspace_id'])
        base_runtime=self.bridge.runtime(workspace)
        catalog_authority_scope = self._catalog_authority_scope(workspace)
        policy = getattr(base_runtime, 'source_access_policy', None)
        if policy is not None and hasattr(policy, 'require_actor_scope'):
            policy.require_actor_scope()
        from harness.core import Registry, Runtime, StoreError
        registry=Registry()
        from .file_scope import conversation_directory, conversation_file_scope
        from .document_outputs import DocumentOutputs, FILE_PUBLICATIONS
        from .documents import DocumentRepository
        documents=getattr(self,'documents',None)
        file_session=self.store.file_session_scope(binding['session_id'],binding['user_id'])
        files_root=workspace.conversation_files_root or self.config.state/'private'/'conversations'
        outputs=(DocumentOutputs(documents,binding,file_session,
            conversation_directory(files_root,workspace.id,file_session),
            validate=lambda action,args:validate_authority(action,args))
            if isinstance(documents,DocumentRepository) else None)
        file_scope=conversation_file_scope(base_runtime,
            files_root=files_root,
            workspace_id=workspace.id,
            session_id=file_session,
            documents_root=workspace.documents_root,
            authorize_read=(lambda path:documents.authorize_path(
                self.store.file_session_scope(binding['session_id'],binding['user_id']),binding['user_id'],path)) if documents else None,
            publications=outputs)
        from .usage_capabilities import usage_capability_overrides
        capability_overrides={**file_scope.capabilities,**usage_capability_overrides(base_runtime,self.store,binding)}
        knowledge=getattr(self,'knowledge',None)
        from harness.knowledge import PROPOSAL_NAMES, HUMAN_ONLY_NAMES, READ_NAMES, KnowledgeError
        render_enabled=bool(outputs and knowledge and binding.get('role','main')=='main'
            and {'document.read','document.render'}<=knowledge.context(
                binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model').permissions)
        from .capability_pipeline import ProductCapabilityComposer
        composer=ProductCapabilityComposer(binding,knowledge,documents,outputs,file_session,
            lambda action,args:validate_authority(action,args))
        proposals=[]
        for descriptor in base_runtime.registry.describe():
            name=descriptor['name']
            original=capability_overrides.get(name) or base_runtime.registry.get(name)
            if knowledge and name in PROPOSAL_NAMES:proposals.append(name)
            capability_overrides[name]=composer.build(original).capability
        def validate_authority_read(name, arguments=None):
            try:
                session = self.store.session(binding['session_id'], binding['user_id'])
                if session['binding_id'] != binding['binding_id']:
                    raise ProductError('binding_expired', 'Cette liaison a changé.', 409)
                require_turn_identity(self.store,binding)
                access = self.store.authorize_session(binding['session_id'], binding['user_id'], write=True)
                if knowledge:
                    knowledge.authorize_conversation(binding['session_id'],binding['user_id'],purpose='exploit')
                if binding.get('connection_id'):
                    self.store.can_use_connection(binding['user_id'],workspace.id,binding['connection_id'])
                if binding.get('lease_owner'):
                    self.store.validate_dispatch(binding['task_id'], binding['lease_owner'], binding['lease_generation'])
                elif getattr(self.store, 'is_postgres', False):
                    raise ProductError('task_ownership_lost', 'Le traitement doit être pris en charge par un worker.', 409)
                if name is not None:
                    if outputs:
                        outputs.authorize(name, arguments or {})
                    if knowledge:
                        context=knowledge.context(binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model')
                        if 'conversation.execute' not in context.permissions or (name in PROPOSAL_NAMES and 'knowledge.propose' not in context.permissions):
                            raise ProductError('permission_denied','Vos droits actuels ne permettent pas cette action.',403)
                        if name in PROPOSAL_NAMES and binding.get('knowledge_proposals_forbidden_by_request'):
                            raise ProductError('permission_denied','Cette demande exclut le dépôt de connaissances.',403)
                    from harness.context.results import CONTROLS
                    if name in CONTROLS:
                        # Contracts contain no source results. The reader below
                        # independently checks the original receipt's authority.
                        return
                    self.store.authorize_capability(workspace.id, binding['user_id'],
                        capability_overrides.get(name) or base_runtime.registry.get(name), arguments,
                        source_scope=access.get('effective_sources') if workspace.managed or hasattr(self.store,'admin') else None,
                        configured_sources=workspace.sources,
                        configured_policy_version=workspace.policy_version)
                    from .sql_scope import validate_sql_source_scope
                    validate_sql_source_scope(base_runtime.data_service, name, arguments,
                        access.get('effective_sources') if workspace.managed or hasattr(self.store,'admin') else workspace.sources)
            except (ProductError, KnowledgeError) as error:
                raise StoreError(error.code, str(error)) from None
        def validate_authority(name,arguments=None):
            from contextlib import nullcontext
            from .access_evaluation import fresh
            from .read_evaluation import _async_loop_active
            admin=getattr(knowledge,'admin',None)
            # An individual read guard ends before any source handler/action.
            # Object policies, session sharing and identity need their own
            # live re-admission; workspace IAM's signature alone is not enough.
            try:
                # The public synchronous Runtime API also has historical
                # callers on an event loop. They retain independent live reads;
                # MCP transports move this guard to a synchronous worker.
                if _async_loop_active():
                    return validate_authority_read(name,arguments)
                with admin.evaluation() if admin is not None else nullcontext():
                    validate_authority_read(name,arguments)
                with fresh():
                    with admin.evaluation() if admin is not None else nullcontext():
                        validate_authority_read(name,arguments)
                    # These are deliberately outside every read unit, including
                    # a caller's inherited planning frame.
                    require_turn_identity(self.store,binding)
                    self.store.authorize_session(binding['session_id'],binding['user_id'],write=True)
            except (ProductError,KnowledgeError) as error:
                raise StoreError(error.code,str(error)) from None
        descriptors=base_runtime.registry.describe()
        if render_enabled:
            capability=outputs.render_capability(validate_authority)
            capability_overrides[capability.name]=capability
            descriptors.append(capability.describe())
        composed_authority_guards={}
        for descriptor in descriptors:
            if knowledge and descriptor['name'] in HUMAN_ONLY_NAMES:
                continue
            if knowledge and descriptor['name'] in PROPOSAL_NAMES:
                current=knowledge.context(binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model')
                if ('knowledge.propose' not in current.permissions or binding.get('role','main')!='main'
                        or binding.get('knowledge_proposals_forbidden_by_request')):
                    continue
            capability=capability_overrides.get(descriptor['name']) or base_runtime.registry.get(descriptor['name'])
            original_guard = capability.execution_guard
            @contextmanager
            def authority_guard(arguments, name=capability.name, previous=original_guard):
                validate_authority(name, arguments)
                from contextlib import ExitStack
                with ExitStack() as stack:
                    if knowledge:
                        from harness.knowledge import knowledge_scope
                        ctx=knowledge.context(binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model')
                        stack.enter_context(knowledge_scope(ctx))
                        if policy is not None and hasattr(policy,'actor_scope'):
                            stack.enter_context(policy.actor_scope(store=self.store,workspace_id=workspace.id,
                                user_id=binding['user_id'],sources=tuple(ctx.sources),
                                expires_at=turn_deadline(binding),session_id=binding['session_id']))
                    if previous:
                        stack.enter_context(previous(arguments))
                    yield
                validate_authority(name, arguments)
            capability=replace(capability, execution_guard=authority_guard)
            if capability.execution_role=='assessment':
                original_guard=capability.execution_guard
                @contextmanager
                def assessment_guard(arguments, previous=original_guard, task_id=binding['task_id']):
                    self.store.seal_children(task_id)
                    if self.store.pending_children(task_id):
                        raise StoreError('delegation_pending','Attendez les lectures déléguées avant le bilan courant.')
                    if previous:
                        with previous(arguments):
                            yield
                    else:
                        yield
                capability=replace(capability,execution_guard=assessment_guard)
            else:
                # Only this exact server-composed callable proves the full
                # admission/exit pair. An arbitrary replacement guard does not.
                composed_authority_guards[capability.name]=authority_guard
            registry.register(capability)
        grants=base_runtime.grants
        if outputs and binding.get('role','main')=='main':
            # These runtime grants are bounded by the live, document-specific
            # product permission checks at preparation and execution.
            grants=frozenset((*grants,'document.write',*(['document.render'] if render_enabled else [])))
        authorization=base_runtime.authorization
        if knowledge:
            context=knowledge.context(binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model')
            if 'knowledge.propose' in context.permissions and binding.get('role','main')=='main':
                grants=frozenset((*grants,'knowledge.propose'))
                authorization=replace(authorization,technical_capabilities=tuple(sorted(
                    set(authorization.technical_capabilities)|set(proposals))))
        if binding.get('role','main')=='subagent':
            grants=frozenset(c.permission for c in (registry.get(d['name']) for d in registry.describe()) if c.read_only) & grants
        def automatic_authorization(request):
            if outputs and outputs.automatic_authorization(request.capability,request.arguments):
                validate_authority(request.capability,request.arguments)
                return True
            return False

        runtime=Runtime(registry,base_runtime.store,grants=grants,max_calls=base_runtime.max_calls,
            max_result_bytes=base_runtime.max_result_bytes,cache_namespace=base_runtime.cache_namespace,
            max_stored_result_bytes=base_runtime.max_stored_result_bytes,
            authorization=authorization,result_metadata=base_runtime.result_metadata,
            automatic_authorization=automatic_authorization)
        if knowledge:
            from .knowledge_delivery import project_delivery
            runtime.delivery_projection=lambda name,arguments,result: project_delivery(
                knowledge,binding,name,arguments,result)
        runtime_scope=fingerprint({'tenant':self.config.tenant_id,'workspace':workspace.id})
        def run_context(name,arguments,run_id):
            validate_authority(None)
            try:
                target = (arguments.get('run_id') if name=='evidence.assess' else
                          arguments.get('session_id') if name=='legacy.demonstrability_score' else None)
                if target:
                    self.store.authorize_runtime_run(runtime_scope,target,binding)
                if name=='legacy.demonstrability_score' and arguments.get('since_call_id'):
                    if not target:
                        target=run_id
                    if not target:
                        raise ProductError('evidence_cursor_scope_denied','La fenêtre de preuve doit désigner une exécution autorisée.',403)
                    self.store.authorize_runtime_run(runtime_scope,target,binding)
                    with runtime.store._lock:
                        cursor=runtime.store._connection.execute('SELECT run_id FROM calls WHERE id=?',
                            (arguments['since_call_id'],)).fetchone()
                    if cursor is None or cursor['run_id']!=target:
                        raise ProductError('evidence_cursor_scope_denied','Ce curseur ne fait pas partie de la fenêtre de preuve autorisée.',403)
                if run_id:
                    self.store.authorize_runtime_run(runtime_scope,run_id,binding,for_execution=True)
                    return run_id
                allocated=runtime.create_run(name or 'Rejected MCP request')
                self.store.bind_runtime_run(runtime_scope,allocated,binding)
                return allocated
            except ProductError as error:
                raise StoreError(error.code,error.message) from None
        from harness.context import ContextPolicy,TokenCounter,TurnBudget
        from harness.context.results import CONTROLS,install_result_delivery
        selected=binding.get('selection') or {}
        context_policy=ContextPolicy.from_binding(None,binding)
        context_budget=TurnBudget(total=binding.get('model_context_limit'),
            counter=TokenCounter(selected.get('model_id')),policy=context_policy)
        context_budget.update(history=binding.get('messages') or [],anchor=binding.get('context_anchor') or {})

        def authorize_result(row,result):
            try:
                owner=self.store.authorize_runtime_run(runtime_scope,row['run_id'],binding)
                if owner['actor_user_id']!=binding['user_id']:
                    raise StoreError('result_scope_denied','Ce résultat appartient à un autre demandeur.')
                name,arguments=row['capability'],row['arguments']
                capability=runtime.registry.get(name)
                composed_guard=(capability.execution_role!='assessment'
                    and capability.execution_guard is composed_authority_guards.get(name)
                    and capability.execution_guard is not None)
                if not composed_guard:validate_authority(name,arguments)
                # Guards recheck protected-source activation and actor scope;
                # handlers (including SQL, analyses and mutations) never run.
                from contextlib import nullcontext
                guard=(capability.execution_guard(arguments)
                       if capability.execution_guard and capability.execution_role!='assessment' else nullcontext())
                with guard:
                    if documents and name.startswith(('repository.','legacy.file_')):
                        for field in ('path','right','ops_file'):
                            if isinstance(arguments.get(field),str):
                                documents.authorize_path(self.store.file_session_scope(
                                    binding['session_id'],binding['user_id']),binding['user_id'],arguments[field])
                    if name not in CONTROLS and callable(runtime.delivery_projection):
                        result=runtime.delivery_projection(name,arguments,result)
                    if not composed_guard:validate_authority(name,arguments)
                return result
            except ProductError as error:
                raise StoreError(error.code,error.message) from None

        install_result_delivery(runtime,counter=context_budget.counter,budget=context_budget,
                                authorize_result=authorize_result)
        from .projection import RuntimeProjection
        def projection_authority(name,args):
            validate_authority(name,args)
            return knowledge.context(binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model') if knowledge else self.store.authorize_session(binding['session_id'],binding['user_id'])
        def projection_commit(proof,name,args):
            require_turn_identity(self.store,binding)
            current=(knowledge.context(binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model')
                     if knowledge else self.store.authorize_session(binding['session_id'],binding['user_id']))
            if current!=proof:raise StoreError('authorization_changed','Le périmètre de restitution a changé.')
            if self.store.session(binding['session_id'],binding['user_id'])['binding_id']!=binding['binding_id']:
                raise StoreError('binding_expired','La liaison de cette conversation a changé.')
            if name is not None:
                capability=capability_overrides.get(name) or runtime.registry.get(name)
                if capability.read_only and capability.execution_guard and capability.execution_role!='assessment':
                    with capability.execution_guard(args):pass
        @contextmanager
        def projection_scope():
            from contextlib import ExitStack
            from harness.knowledge import knowledge_scope
            with ExitStack() as stack:
                if knowledge:
                    ctx=knowledge.context(binding['user_id'],workspace.id,binding['session_id'],binding['task_id'],'model')
                    stack.enter_context(knowledge_scope(ctx))
                    if policy is not None and hasattr(policy,'actor_scope'):
                        stack.enter_context(policy.actor_scope(store=self.store,workspace_id=workspace.id,
                            user_id=binding['user_id'],sources=tuple(ctx.sources),expires_at=turn_deadline(binding),
                            session_id=binding['session_id'],read_only=True))
                yield
        projection=RuntimeProjection(self.store,runtime,{**binding,'runtime_scope':runtime_scope},
            artifact_root=file_scope.private_root,durable=True,validate_authority=projection_authority,
            commit_authority=projection_commit)
        projection.authority_scope=projection_scope
        projection.attach()
        projection.recover()
        token=secrets.token_urlsafe(48)
        from harness.transports.mcp import make_server
        from harness.core import ActionContext
        def caller_context(key):
            validate_authority(None)
            return ActionContext(binding['user_id'], fingerprint({
                'tenant':self.config.tenant_id,'workspace':binding['workspace_id'],
                'binding':binding['binding_id'],'task':binding['task_id'],'action':key}),
                binding.get('role','main'))
        async def observed_result(name, arguments, result, execute):
            observer = binding.get('investigation_result_observer')
            if not callable(observer):
                return result
            from harness.transports.tool_names import public_capabilities
            from harness.transports.controls import CONTROL_NAMES
            names = {item['mcp_tool_name']: item['name']
                for item in public_capabilities(runtime.registry.describe())}
            names.update(CONTROL_NAMES)
            async def execute_public(public_name, values, key):
                internal = names.get(public_name)
                if internal is None:
                    from harness.core import Result, Failure
                    return Result(ok=False, error=Failure('capability_not_exposed',
                        'Cette opération ne fait pas partie du parcours autorisé.'))
                return await execute(internal, values, key)
            return await observer(name, arguments, result, execute_public)
        server=make_server(runtime,transport='streamable-http',host='127.0.0.1',port=self.config.port,
                           token=token,agent_role=binding.get('role','main'),actor_id=binding['user_id'],
                           caller_context=caller_context, validate_authority=validate_authority,run_context=run_context,
                           result_observer=observed_result)
        server._harness_context_budget=context_budget
        server._harness_result_delivery=runtime.result_delivery
        server._harness_runtime_projection=projection
        server._harness_catalog_authority_scope=catalog_authority_scope
        return server,server.streamable_http_app(),dict(binding),key,token

    def _activate_identity(self,prepared):
        server,app,binding,key,token=prepared
        existing=self._existing_identity(key)
        if existing:
            return existing
        ready,stop=asyncio.Event(),asyncio.Event()
        record={'app':app,'server':server,'binding':dict(binding),'ready':ready,'stop':stop,'key':key,'requests':set(),
                'context_budget':getattr(server,'_harness_context_budget',None),
                'result_delivery':getattr(server,'_harness_result_delivery',None),
                'runtime_projection':getattr(server,'_harness_runtime_projection',None)}
        record['catalog_authority_scope'] = getattr(server, '_harness_catalog_authority_scope', None)
        self.identities[token]=record
        self.bindings[key]=token
        async def serve():
            async with server.session_manager.run():
                ready.set()
                await stop.wait()
        record['task']=asyncio.create_task(serve())
        self.tasks.append(record['task'])
        return token

    def _authorize_request(self,binding):
        session=self.store.session(binding['session_id'],binding['user_id'])
        if session['binding_id']!=binding['binding_id']:
            raise ProductError('binding_expired','Session périmée.',403)
        self.bridge.admit(binding)
        require_turn_identity(self.store,binding)
        access = self.store.authorize_session(binding['session_id'], binding['user_id'], write=True)
        if binding.get('lease_owner'):
            self.store.validate_dispatch(binding['task_id'],binding['lease_owner'],binding['lease_generation'])
        workspace=self.config.workspace(binding['workspace_id'])
        policy=getattr(self.bridge.runtime(workspace),'source_access_policy',None)
        return access,workspace,policy

    async def __call__(self,scope,receive,send):
        if scope['type']!='http':
            return
        peer=(scope.get('client') or ('',0))[0]
        try:
            private_peer=ipaddress.ip_address(peer).is_loopback
        except ValueError:
            private_peer=False
        headers=dict(scope.get('headers',[]));auth=headers.get(b'authorization',b'').decode(errors='replace')
        record=self.identities.get(auth[7:]) if auth.startswith('Bearer ') else None
        if not private_peer or not record:
            await self._deny(send,401)
            return
        binding=record['binding']
        try:
            access,workspace,policy=await asyncio.to_thread(self._authorize_request,binding)
        except ProductError:
            await self._deny(send,403)
            return
        if self.closed or self.identities.get(auth[7:]) is not record:
            await self._deny(send,403)
            return
        request=asyncio.current_task()
        record['requests'].add(request)
        try:
            await record['ready'].wait()
            from contextlib import ExitStack
            with ExitStack() as stack:
                if binding.get('lease_owner'):
                    from .task_leases import execution_lease
                    stack.enter_context(execution_lease(self.store,binding['task_id'],binding['lease_owner'],binding['lease_generation']))
                if policy is not None and hasattr(policy,'actor_scope'):
                    sources = access.get('effective_sources') if workspace.managed or hasattr(self.store,'admin') else workspace.sources
                    stack.enter_context(policy.actor_scope(store=self.store,workspace_id=workspace.id,
                        user_id=binding['user_id'],sources=sources,expires_at=turn_deadline(binding),
                        session_id=binding['session_id']))
                knowledge=getattr(self,'knowledge',None)
                if knowledge:
                    from harness.knowledge import knowledge_scope
                    context=await asyncio.to_thread(knowledge.context,binding['user_id'],workspace.id,
                        binding['session_id'],binding['task_id'],'model')
                    stack.enter_context(knowledge_scope(context))
                await record['app'](scope,receive,send)
        finally:
            record['requests'].discard(request)

    @staticmethod
    async def _deny(send,status):
        await send({'type':'http.response.start','status':status,'headers':[(b'content-type',b'application/json')]})
        await send({'type':'http.response.body','body':b'{"error":"private_mcp_authentication_required"}'})

    async def close_task(self,task_id):
        records=[(token,record) for token,record in self.identities.items() if record['binding']['task_id']==task_id]
        for token,record in records:
            self.identities.pop(token,None)
            self.bindings.pop(record['key'],None)
            record['stop'].set()
            # Persistent GET/SSE handlers belong to this binding too. Stop them
            # before awaiting the MCP manager, whose task group owns the session.
            for request in tuple(record['requests']):
                request.cancel()
        if records:
            await drain_tasks([record['task'] for _,record in records],
                              timeout=self.shutdown_timeout,component='MCP binding')
        self.tasks[:]=[task for task in self.tasks if not task.done()]

    async def close(self):
        self.closed=True
        if hasattr(self,"_projection_repairs"):
            await asyncio.to_thread(self._projection_repairs.close)
        records=tuple(self.identities.values())
        self.identities.clear()
        self.bindings.clear()
        for record in records:
            record['stop'].set()
            for request in tuple(record['requests']):
                request.cancel()
        await drain_tasks(self.tasks,timeout=self.shutdown_timeout,component='MCP broker')
        self.tasks[:]=[task for task in self.tasks if not task.done()]
