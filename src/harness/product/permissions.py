"""Product collaboration permissions, independent of model and business tools."""
from __future__ import annotations

from dataclasses import dataclass


ROLES = frozenset({'viewer', 'analyst', 'curator', 'owner'})
SHARE_ROLES = frozenset({'reader', 'contributor'})
_ACTIONS = {
    'workspace.read': ROLES,
    'workspace.manage': frozenset({'owner'}),
    'conversation.create': frozenset({'analyst', 'curator', 'owner'}),
    'conversation.execute': frozenset({'analyst', 'curator', 'owner'}),
    'conversation.share': frozenset({'analyst', 'curator', 'owner'}),
    'knowledge.publish': frozenset({'curator', 'owner'}),
    'source.activate': frozenset({'analyst', 'curator', 'owner'}),
    'connection.use': frozenset({'analyst', 'curator', 'owner'}),
}


def allows(role, action):
    return role in _ACTIONS.get(action, ())


def capability_allowed(role, capability):
    """Broad legacy grants never substitute for an effect-specific role check."""
    if role not in ROLES:
        return False
    if capability.read_only:
        return role != 'viewer'
    if capability.permission == 'knowledge.propose':
        return allows(role, 'conversation.execute')
    name = capability.name.removeprefix('legacy.')
    if name in {'preprod_activate', 'preprod_deactivate', 'access.activate', 'access.deactivate'}:
        return allows(role, 'source.activate')
    effect = getattr(capability, 'mutation_class', None)
    if effect == 'artifact':
        return allows(role, 'conversation.execute')
    if effect == 'knowledge':
        return allows(role, 'knowledge.publish')
    return role == 'owner'


@dataclass(frozen=True)
class SessionAccess:
    workspace_id: str
    owner_user_id: str
    actor_user_id: str
    role: str
    sources: tuple[str, ...]
    membership_revision: int
    requires_own_binding: bool
    participant_revision: int = 0
    workspace_role: str = 'owner'

    def to_dict(self):
        return {'workspace_id': self.workspace_id, 'owner_user_id': self.owner_user_id,
                'actor_user_id': self.actor_user_id, 'access': self.role,
                'effective_sources': list(self.sources), 'membership_revision': self.membership_revision,
                'requires_own_binding': self.requires_own_binding,
                'participant_revision': self.participant_revision,
                'workspace_role': self.workspace_role,
                'can_execute': self.role != 'reader' and allows(self.workspace_role, 'conversation.execute'),
                'can_publish_knowledge': self.role != 'reader' and allows(self.workspace_role, 'knowledge.publish')}
