#!/usr/bin/env python3
"""Fail closed when an HTTP surface or a model contract lacks classification."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))


def authority(path,method):
    if path.startswith('/health/') or path in ('/api/v1/status','/api/v1/about') or path.startswith('/console/'):
        return 'public','public.read'
    if path.startswith('/auth/'):
        return 'identity','identity.proof_and_csrf'
    if path.startswith('/api/v1/demo/'):
        return 'local_demo','loopback_demo_identity_only'
    if path=='/api/v1/me':return 'identity','identity.current'
    if path=='/api/v1/me/password':return 'identity','identity.current AND local_authentication AND current_password'
    if path.startswith('/api/v1/admin/identities'):
        return 'human','credential_admin AND identity.current'+(' AND local_authentication' if method!='GET' else '')
    if path=='/api/v1/admin/users/lookup':
        return 'human','(product.admin AND identity.manage) (scoped) AND exact_identity_lookup'
    if path=='/api/v1/admin/state':
        return 'human','product.admin (scoped) OR credential_admin OR operator_group'
    if path.startswith('/api/v1/admin/'):
        if path.endswith('/revoke'):return 'operator','operator_group'
        permission=('knowledge.policy.manage' if path.endswith('/knowledge-policy') else
            'verification.profile.manage' if path.endswith('/verification-profile') else
            'profile.manage' if '/profiles/' in path else 'identity.manage' if '/users' in path else
            'workspace.manage' if '/workspaces/' in path else 'product.admin')
        if method=='GET':return 'human','product.admin (scoped) OR operator_group'
        if permission=='knowledge.policy.manage':return 'human',permission+' (scoped)'
        return 'human','(product.admin AND '+permission+') (scoped) OR operator_group'
    if '/knowledge' in path:
        permission=('workspace.current_access AND requester AND knowledge.current_version_read_policy'
            if path.endswith('/knowledge/inbox') else
            'accept|refuse: knowledge.accept AND requester; archive: knowledge.archive AND (requester OR knowledge.review); '
            'withdraw: knowledge.withdraw AND (requester OR knowledge.review)' if path.endswith('/decisions') else
            'certify|reject: knowledge.review AND knowledge.certify; withdraw: knowledge.review AND knowledge.withdraw'
            if path.endswith('/certification') else
            'knowledge.policy.manage' if path.endswith('/policy') else
            '(requester AND knowledge.accept) OR (non_requester AND knowledge.review)' if path.endswith('/correction') else
            'knowledge.accept AND conversation.execute AND connection.use AND current_parent_read_policy_for_model AND '
            '(requester_proposal OR (historical_import AND knowledge.review AND knowledge.propose))'
            if path.endswith('/verify') else
            'knowledge.current_version_read_policy')
        return 'human',permission
    if path=='/api/v1/document-formats':return 'identity','identity.current'
    if '/documents' in path:
        return 'human','document.extract' if path.endswith('/extract') else 'document.upload' if method=='POST' else 'document.read'
    if '/object-references' in path:
        return 'human','source.sample' if path.endswith('/sample') else 'source.inspect'
    if '/providers/' in path:
        return 'human','own_pending_login AND workspace.current_access' if path.endswith('/cancel') else 'connection.use AND own_account'
    if path in ('/api/v1/connections','/api/v1/model-catalog','/api/v1/usage'):
        return 'human','workspace.current_access AND own_connection_or_usage'
    if '/workspaces/' in path:
        if path.endswith('/catalog-maintenance') and method=='GET':
            return 'human','workspace.current_access AND conversation.read AND current_source_scope'
        if path.endswith('/directory'):return 'human','knowledge.policy.manage OR identity.manage'
        if '/activation' in path:return 'human','source.activate' if method!='GET' else 'workspace.current_access'
        if '/members/' in path:return 'retired','admin_profile_assignment_route_required'
        if path.endswith('/members'):return 'human','identity.manage'
        if path.endswith('/access'):return 'human','workspace.current_access'
    if path=='/api/v1/sessions':return 'human','conversation.execute AND connection.use' if method=='POST' else 'conversation.read'
    if '/sessions/' in path:
        if path.endswith('/artifacts'):
            return 'human','conversation.read AND current_source_and_knowledge_dependencies AND (document.read for Markdown and PDF)'
        if path.endswith('/title'):return 'human','conversation.rename AND own_session'
        if '/participants' in path:
            authority='conversation.share AND owner AND recipient_current_rights'
            if method not in ('GET','DELETE'):authority+=' AND (removal OR non_verification_scope)'
            return 'human',authority
        if path.endswith('/participation'):return 'human','own_active_participation'
        if path.endswith(('/messages','/readmit')):return 'human','conversation.execute AND connection.use AND own_binding'
        if method=='DELETE':return 'human','conversation.delete AND own_session'
        return 'human','conversation.read AND current_source_and_knowledge_dependencies'
    if '/api/v1/artifacts/' in path:
        return 'human','conversation.read AND current_source_and_knowledge_dependencies AND (document.read for Markdown and PDF)'
    if '/api/v1/tasks/' in path:
        return 'human',('own_task AND conversation.execute AND connection.use AND own_binding'
            if path.endswith('/delegate') else 'own_task AND conversation.read AND current_source_and_knowledge_dependencies')
    if '/api/v1/decisions/' in path:return 'human','own_task AND exact_action_fingerprint AND current_binding'
    if path=='/api/v1/capabilities':return 'human','workspace.current_access AND current_tool_grants'
    raise ValueError('Unclassified HTTP surface: '+method+' '+path)


def inventory():
    from harness.product.industrial_permissions import PERMISSIONS,TEMPLATES,USER
    from harness.product.knowledge_capabilities import discovery
    from harness.knowledge import HUMAN_ONLY_NAMES
    routes=[]
    for file in sorted((ROOT/'src/harness/product').glob('*.py')):
        tree=ast.parse(file.read_text())
        for node in ast.walk(tree):
            if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):continue
            for decorator in node.decorator_list:
                if (not isinstance(decorator,ast.Call) or not isinstance(decorator.func,ast.Attribute)
                        or decorator.func.attr not in ('get','post','put','patch','delete','head')
                        or not decorator.args or not isinstance(decorator.args[0],ast.Constant)
                        or not isinstance(decorator.args[0].value,str)):continue
                path,method=decorator.args[0].value,decorator.func.attr.upper()
                boundary,permission=authority(path,method)
                routes.append({'method':method,'path':path,'boundary':boundary,'authority':permission,
                               'implementation':file.relative_to(ROOT).as_posix()+':'+node.name})
    with tempfile.TemporaryDirectory(prefix='harness-permission-contract-') as temporary:
        from harness.config import Config
        from harness.app import create_app
        from harness.transports.tool_names import public_capabilities
        root=Path(temporary)
        runtime=create_app(Config(root,root/'state',compatibility=True,
            grants=('read','legacy','legacy.write'),authorization={'mode':'required'}))
        try:
            contracts=public_capabilities(discovery([runtime.registry.get(d['name']) for d in runtime.registry.describe()],USER))
            from harness.product.document_outputs import render_descriptor
            contracts.extend(public_capabilities([render_descriptor()]))
            model=[{key:tool[key] for key in ('name','mcp_tool_name','permission','read_only','mutation_class')}
                   for tool in contracts]
            next(tool for tool in model if tool['mcp_tool_name']=='file_write')['conditional_permissions']={
                'product_markdown_publication':'document.write'}
            from harness.transports.controls import CONTROL_NAMES,PERMISSION
            model.extend({'name':internal,'mcp_tool_name':public,'permission':PERMISSION,
                          'read_only':True,'mutation_class':None}
                         for public,internal in CONTROL_NAMES.items())
        finally:runtime.store.close()
    version=json.loads((ROOT/'src/harness/product_manifest.json').read_text())['version']
    return {'schema_version':1,'product_version':version,'permissions':PERMISSIONS,
        'templates':{key:{'label':value[0],'permissions':sorted(value[1])} for key,value in TEMPLATES.items()},
        'http_surfaces':sorted(routes,key=lambda row:(row['path'],row['method'],row['implementation'])),
        'model_tools':sorted(model,key=lambda row:row['mcp_tool_name']),
        'human_only_legacy_capabilities':sorted(HUMAN_ONLY_NAMES),
        'private_mcp':{'mount':'/internal','transport':'authenticated_loopback_per_binding','servers':['harness']},
        'additional_guards':['tenant','workspace','current_source_scope','identity_expiry','requester_or_steward',
            'exclusive_authentication_mode','stable_identity','credential_revision','expected_actor_and_tenant',
            'exact_version','CAS','runtime_idempotency','dispatch_lease','private_event_audience','knowledge_dependencies'],
        'source_or_model_requests':0}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--check',action='store_true')
    args=parser.parse_args();target=ROOT/'product/schemas/permission-inventory.json';value=inventory()
    if args.check:
        if not target.is_file() or json.loads(target.read_text())!=value:
            raise SystemExit('Permission inventory differs from the reviewed contracts')
    else:target.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'http_surfaces':len(value['http_surfaces']),'model_tools':len(value['model_tools']),'source_or_model_requests':0}))


if __name__=='__main__':main()
