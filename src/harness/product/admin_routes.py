"""Human administration ports. No administrative action is a model tool."""
from __future__ import annotations

from fastapi import Depends, Query
from pydantic import BaseModel,ConfigDict,Field


class Command(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    expected_revision:int=Field(ge=1)
    idempotency_key:str=Field(min_length=1,max_length=256)


class ProfileCommand(Command):
    label:str=Field(min_length=1,max_length=100)
    permissions:list[str]=Field(max_length=64)


class AssignmentCommand(Command):
    workspace_id:str=Field(min_length=1,max_length=128)
    profile_ids:list[str]|None=Field(default=None,max_length=1000)
    sources:list[str]|None=Field(default=None,max_length=1000)
    connections:list[str]|None=Field(default=None,max_length=1000)
    active:bool=True


class UserCommand(AssignmentCommand):
    subject:str=Field(min_length=1,max_length=512)
    display_name:str=Field(min_length=1,max_length=200)


class WorkspaceCommand(Command):
    label:str=Field(min_length=1,max_length=256)
    template_workspace_id:str|None=Field(default=None,max_length=128)
    sources:list[str]=Field(max_length=1000)
    connections:list[str]=Field(max_length=1000)
    owner_user_id:str|None=Field(default=None,max_length=128)


class PolicyCommand(Command):
    consult:list[str]=Field(max_length=1000)
    exploit:list[str]=Field(max_length=1000)
    policy_expected_revision:int=Field(ge=0)


class VerificationCommand(Command):
    provider:str|None=Field(default=None,max_length=128)
    provider_instance_id:str|None=Field(default=None,max_length=128)
    connection_id:str|None=Field(default=None,max_length=128)
    account_id:str|None=Field(default=None,max_length=128)
    model_id:str|None=Field(default=None,max_length=256)
    model_options:dict=Field(default_factory=dict)


def mount_admin_routes(app,service,principal):
    def state_after(user,result):
        if service.can_admin(user):return service.state(user)
        return {'revision':result.get('revision',0),'permissions':[],'profiles':[],'users':[],
                'workspaces':[],'policies':[],'verification_profiles':[],'source_catalog':[],'connection_catalog':[]}

    @app.get('/api/v1/admin/state')
    def state(user=Depends(principal)):
        return service.state(user)

    @app.get('/api/v1/admin/users/lookup')
    def lookup(workspace_id:str=Query(min_length=1,max_length=128),
               query:str=Query(min_length=1,max_length=128),user=Depends(principal)):
        return service.lookup_account(user,workspace_id,query)

    @app.put('/api/v1/admin/profiles/{profile_id}')
    def profile(profile_id:str,body:ProfileCommand,user=Depends(principal)):
        return state_after(user,service.mutate(user,'profile',profile_id,body.model_dump(exclude_unset=True)))

    @app.post('/api/v1/admin/users')
    def create_user(body:UserCommand,user=Depends(principal)):
        return state_after(user,service.mutate(user,'user','new',body.model_dump(exclude_unset=True)))

    @app.put('/api/v1/admin/users/{user_id:path}/assignments')
    def assignment(user_id:str,body:AssignmentCommand,user=Depends(principal)):
        return state_after(user,service.mutate(user,'assignment',user_id,body.model_dump(exclude_unset=True)))

    @app.put('/api/v1/admin/workspaces/{workspace_id}')
    def workspace(workspace_id:str,body:WorkspaceCommand,user=Depends(principal)):
        return state_after(user,service.mutate(user,'workspace',workspace_id,body.model_dump(exclude_unset=True)))

    @app.put('/api/v1/admin/workspaces/{workspace_id}/knowledge-policy')
    def policy(workspace_id:str,body:PolicyCommand,user=Depends(principal)):
        service.mutate(user,'knowledge-policy',workspace_id,body.model_dump(exclude_unset=True))
        return service.state(user) if service.can_admin(user) else {'policy':service.knowledge_policy(workspace_id,user)}

    @app.put('/api/v1/admin/workspaces/{workspace_id}/verification-profile')
    def verification(workspace_id:str,body:VerificationCommand,user=Depends(principal)):
        return state_after(user,service.mutate(user,'verification-profile',workspace_id,body.model_dump(exclude_unset=True)))
