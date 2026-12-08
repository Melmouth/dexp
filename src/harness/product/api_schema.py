"""Canonical API v1 request schema; additive presentation v2 does not fork it."""
from __future__ import annotations


def api_schema():
    from .models import (SessionCreate,MessageCreate,DecisionCreate,SessionRevision,
                         ConversationRename,RevokeUser,RuntimeToolCall)
    from .login import DesktopStart,DesktopExchange
    from .local_login import LocalLogin
    from .identity_routes import LocalIdentityCreate,LocalIdentityUpdate,LocalPasswordReset,PersonalPasswordChange
    from .provider_routes import ProviderLoginStart,ProviderLogout
    from .collaboration_routes import MembershipChange,ParticipantChange,ParticipantCreate,SourceActivation
    from .document_routes import ExtractionRetry
    from .object_reference_routes import SampleRequest
    from .knowledge_routes import (VersionCommand,DecisionCommand,CertificationCommand,CorrectionCommand,
                                   PolicyCommand as KnowledgePolicyCommand)
    from .admin_routes import (ProfileCommand,AssignmentCommand,UserCommand,WorkspaceCommand,VerificationCommand,
                              PolicyCommand as WorkspaceKnowledgePolicyCommand)
    models=(SessionCreate,MessageCreate,DecisionCreate,SessionRevision,ConversationRename,
            DesktopStart,DesktopExchange,ProviderLoginStart,ProviderLogout,RevokeUser,RuntimeToolCall,
            MembershipChange,ParticipantChange,ParticipantCreate,SourceActivation,ExtractionRetry,SampleRequest,
            VersionCommand,DecisionCommand,CertificationCommand,CorrectionCommand,ProfileCommand,
            AssignmentCommand,UserCommand,WorkspaceCommand,VerificationCommand,
            LocalLogin,LocalIdentityCreate,LocalIdentityUpdate,LocalPasswordReset,PersonalPasswordChange)
    definitions={model.__name__:model.model_json_schema() for model in models}
    definitions['KnowledgePolicyCommand']=KnowledgePolicyCommand.model_json_schema()
    definitions['WorkspaceKnowledgePolicyCommand']=WorkspaceKnowledgePolicyCommand.model_json_schema()
    return {'$schema':'https://json-schema.org/draft/2020-12/schema',
            'title':'Data Explorer API v1','schema_version':1,'presentation_version':2,
            '$defs':definitions}
