"""MCP is an adapter, not a dependency of the execution core."""
from __future__ import annotations

import hmac
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
import ipaddress
import json
import re

from harness.core import Failure, Result, Runtime
from harness.core.registry import ValidationError
from harness.product_release import product_manifest
from .tool_names import (named_input_schema, public_capabilities,
                         split_arguments)
from .schema_compaction import compact_schema, model_input_schema


def result_wire_payload(result: Result) -> dict:
    """Both interoperable MCP representations, using the same compact JSON."""
    payload = result.to_dict()
    return {'content': [{'type': 'text', 'text': json.dumps(payload, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False)}], 'structuredContent': payload, 'isError': not result.ok}


def make_server(runtime: Runtime, *, transport: str = 'stdio', host: str = '127.0.0.1',
                port: int = 8000, token: str | None = None, agent_role: str = 'main',
                actor_id: str | None = None, caller_context=None, validate_authority=None,run_context=None,
                result_observer=None):
    """Expose the same runtime locally or on an authenticated private network.

    HTTP requires an explicit high-entropy bearer secret, even on loopback.
    Bind a concrete IP so Host/Origin checks remain restrictive. Terminate TLS
    at a trusted proxy for traffic outside the machine/private test network.
    """
    if transport not in ('stdio', 'streamable-http'):
        raise ValueError('Unsupported MCP transport')
    options = {}
    if transport == 'streamable-http':
        address = ipaddress.ip_address(host)
        if address.is_unspecified or address.is_multicast:
            raise ValueError('HTTP MCP requires a concrete unicast bind address')
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('HTTP MCP port must be between 1 and 65535')
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9._~+/-]{32,}=*', token):
            raise ValueError('HTTP MCP requires a Bearer-compatible token of at least 32 characters')
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
    except ImportError as exc:
        raise RuntimeError('Install data-harness[mcp] to use this transport') from exc
    if transport == 'streamable-http':
        from mcp.server.auth.provider import AccessToken
        from mcp.server.auth.settings import AuthSettings
        from mcp.server.transport_security import TransportSecuritySettings

        authority = f'[{address}]:{port}' if address.version == 6 else f'{address}:{port}'
        resource = f'http://{authority}/mcp'

        class Verifier:
            async def verify_token(self, presented: str):
                if not hmac.compare_digest(presented.encode(), token.encode()):
                    return None
                return AccessToken(token=presented, client_id='harness-client',
                                   scopes=['harness'], resource=resource)

        # Bidirectional stateful sessions are necessary for authenticated UI
        # elicitation; stateless requests cannot carry a user response back.
        options = {'host': host, 'port': port, 'stateless_http': False, 'json_response': False,
                   'token_verifier': Verifier(),
                   'auth': AuthSettings(issuer_url=f'http://{authority}',
                                        resource_server_url=resource,
                                        required_scopes=['harness'], validate_token_resource=True),
                   'transport_security': TransportSecuritySettings(
                       allowed_hosts=[authority], allowed_origins=[f'http://{authority}'])}
    # Fail before accepting clients if two capability names collapse to the same
    # public name or a business schema collides with transport metadata.
    public_capabilities(runtime.registry.describe())
    from .controls import CONTROL_NAMES, install_controls
    install_controls(runtime)
    if not callable(getattr(runtime, 'read_result', None)) and not callable(getattr(runtime, 'model_delivery', None)):
        from harness.context.results import install_result_delivery
        from harness.core import StoreError
        def authorize_result(row,result):
            # A custom transport authority is as binding on a historical read
            # as on the original call. Reusing only the runtime permission would
            # turn the reader into a second, less protected business entry point.
            name,arguments=row['capability'],deepcopy(row['arguments'])
            capability=runtime.registry.get(name)
            def current_authority():
                required={capability.permission}
                if capability.action_permissions is not None:
                    required.update(capability.action_permissions(arguments))
                if '*' not in runtime.grants and not required<=runtime.grants:
                    raise StoreError('permission_denied','La lecture de ce résultat n’est plus autorisée.')
                if validate_authority is not None:validate_authority(name,deepcopy(arguments))
            current_authority()
            guard=(capability.execution_guard(arguments) if capability.execution_guard
                   and capability.execution_role!='assessment' else nullcontext())
            with guard:
                projection=getattr(runtime,'delivery_projection',None)
                if callable(projection):result=projection(name,deepcopy(arguments),result)
            current_authority()
            return result
        install_result_delivery(runtime,authorize_result=authorize_result)
    from .approval import MCPActionGate
    action_gate = MCPActionGate(runtime, transport=transport, agent_role=agent_role, actor_id=actor_id,
                               caller_context=caller_context, validate_authority=validate_authority,run_context=run_context)
    if result_observer is not None:
        # Task-local planning annotations are a presentation projection, not a
        # rewrite of immutable execution evidence. The reader's second authority
        # check must rebuild exactly the same view from the retained receipt.
        annotations = {}
        previous_projection = getattr(runtime, 'delivery_projection', None)

        def project_observed_result(name, arguments, result):
            projected = previous_projection(name, arguments, result) if previous_projection else result
            note = annotations.get(result.call_id)
            if note is not None:
                projected = replace(projected, methodology={**(projected.methodology or {}),
                    'investigation': deepcopy(note)})
            return projected

        async def observe(name, arguments, result, execute):
            enriched = await result_observer(name, arguments, result, execute)
            if not isinstance(enriched, Result):
                raise TypeError('Invalid investigation projection')
            note = (enriched.methodology or {}).get('investigation')
            if result.call_id and isinstance(note, dict):
                annotations[result.call_id] = deepcopy(note)
            return result

        runtime.delivery_projection = project_observed_result
        action_gate.result_observer = observe

    class RuntimeMCP(FastMCP):
        async def list_tools(self):
            named = []
            from .controls import catalog
            from harness.results import result_wire_schema
            for capability in catalog(runtime):
                description = capability['description'] + f"\n\nRuntime permission: {capability['permission']}."
                named.append(Tool(
                    name=capability['mcp_tool_name'], description=description,
                    inputSchema=compact_schema(model_input_schema(named_input_schema(capability['input_schema']))),
                    outputSchema=result_wire_schema(),
                    annotations=ToolAnnotations(readOnlyHint=capability['read_only'],
                                                destructiveHint=not capability['read_only'],
                                                idempotentHint=True, openWorldHint=True),
                    _meta={'harness/capability': capability['name'],
                           'harness/permission': capability['permission'],
                           'harness/runtimeContext': capability['runtime_context_field'],
                           'harness/outputContract': {
                               'backend_schema': 'harness_capabilities(names=[this tool], details=true)',
                               'wire_schema_version': 1,
                           },
                           **({'harness/semantics': capability['semantics']} if capability.get('semantics') else {})},
                ))
            return named

        async def call_tool(self, name, arguments):
            indexed = {item['mcp_tool_name']: item
                       for item in public_capabilities(runtime.registry.describe())}
            indexed.update({public: {'name': internal} for public, internal in CONTROL_NAMES.items()})
            capability = indexed.get(name)
            if capability is not None:
                try:
                    business, context = split_arguments(arguments)
                except ValidationError as exc:
                    # Transport-shape errors do not execute a capability and do
                    # not echo argument values or source payloads.
                    return CallToolResult(isError=True, content=[TextContent(type='text', text=str(exc))])
                result = await action_gate.execute(capability['name'], business, self.get_context(), **context)
                return CallToolResult(**result_wire_payload(result))
            if name == 'harness_execute':
                raw = await super().call_tool(name, arguments)
                structured = raw.structuredContent if isinstance(raw, CallToolResult) else (
                    raw[1] if isinstance(raw, tuple) and len(raw) == 2 else None)
                if structured is None and isinstance(raw,(list,tuple)) and len(raw)==1:
                    block=raw[0]
                    if getattr(block,'type',None)=='text':
                        try:structured=json.loads(block.text)
                        except (ValueError,TypeError):pass
                if isinstance(structured, dict) and type(structured.get('ok')) is bool:
                    return CallToolResult(**result_wire_payload(Result.from_dict(structured)))
                return raw
            # FastMCP extensions are not a second registry bypassing the runtime
            # or its public facade. Only the hidden compatibility gateway uses fallback.
            return CallToolResult(isError=True, content=[TextContent(
                type='text', text='This tool is not exposed. Use the advertised business tools.')])

    server = RuntimeMCP(product_manifest()['display_name'],instructions=(
        'Discover the compact tool index with harness_capabilities and no arguments. '
        'Request contracts only for selected names with details=true (limit 1 through 8, default 8); '
        'Model schemas retain every validation constraint; parameter explanations and examples are in those selected contracts. '
        'follow next_offset with the same names and version=catalog_version when more contracts are needed. '
        'runtime_context contains optional execution metadata, not business arguments. '
        'Use runtime_context.run_id to continue an active execution run returned by an earlier call. '
        'For a modifying tool, a stable runtime_context.idempotency_key is required; reuse it only for the exact same retry. '
        'Applicable user authorization is checked by the server; permission alone does not authorize an action. '
        'Tool results may provide a lossless compact encoding or a partial view with a durable reference. '
        'Use harness_read_result for the sections needed; reading executes no source query. '
        'A partial view is not the complete result.'),**options)

    @server.tool()
    async def harness_execute(name: str, arguments: dict, run_id: str | None = None,
                        idempotency_key: str | None = None) -> dict:
        """Compatibility gateway. Prefer the named business tools with flat arguments."""
        exposed = {capability['name'] for capability in public_capabilities(runtime.registry.describe())}
        if name not in exposed:
            return Result(ok=False, error=Failure('capability_not_exposed',
                'This capability is internal or unavailable. Use the advertised business tools.')).to_dict()
        result = await action_gate.execute(name, arguments, server.get_context(),
                                           run_id=run_id, idempotency_key=idempotency_key)
        return result.to_dict()

    return server
