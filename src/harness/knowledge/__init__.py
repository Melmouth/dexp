"""Provider-independent, actor-scoped knowledge governance."""
from .context import KnowledgeContext, KnowledgeError, current_context, knowledge_scope, peek_context
from .schema import SCHEMA_SQL, install_schema
from .policies import install_policies
from .service import KnowledgeService
from .adapters import intercept_model_call, PROPOSAL_NAMES, HUMAN_ONLY_NAMES, READ_NAMES

__all__ = ['KnowledgeContext', 'KnowledgeError', 'KnowledgeService', 'SCHEMA_SQL',
           'current_context', 'install_schema', 'install_policies', 'knowledge_scope', 'peek_context',
           'intercept_model_call', 'PROPOSAL_NAMES', 'HUMAN_ONLY_NAMES', 'READ_NAMES']
