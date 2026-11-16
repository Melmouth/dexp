"""Public execution failures and payload-free native diagnostics.

An interrupted provider turn does not erase earlier runtime receipts. None of
these classifications authorizes an automatic retry or resumes an old task.
"""
from __future__ import annotations

import re

from .native_policy import ProviderAdmissionError


_CODE = re.compile(r'[a-z][a-z0-9_]{0,127}\Z')
_CLASS = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,79}\Z')
_METHODS = frozenset({
    'initialize', 'initialized', 'account/read', 'thread/start', 'thread/resume',
    'turn/start', 'turn/interrupt', 'turn/completed', 'error', 'mcpServerStatus/list',
    'mcpServer/elicitation/request', 'item/started', 'item/completed',
    'item/agentMessage/delta', 'thread/tokenUsage/updated', 'account/rateLimits/updated',
    'thread/compacted', 'hook/started', 'hook/completed', 'item/hookStarted',
    'item/hookCompleted',
})
_PHASES = frozenset({
    'decode_frame', 'notification', 'request', 'protocol_response', 'process_exit',
    'diagnostic', 'provider_send', 'provider_result', 'emission', 'unknown',
    'emission_authorization', 'emission_persistence',
    'server_processing',
})
NONCRITICAL_NOTIFICATIONS = frozenset({
    'thread/tokenUsage/updated', 'account/rateLimits/updated',
    'hook/started', 'hook/completed', 'item/hookStarted', 'item/hookCompleted',
})


def stable_code(value, fallback='provider_unavailable'):
    return value if isinstance(value, str) and _CODE.fullmatch(value) else fallback


def diagnostic(*, phase, method=None, exception=None, original_code=None):
    """Closed metadata only: never exception text, IDs, arguments or source data."""
    result = {'phase': phase if isinstance(phase, str) and phase in _PHASES else 'unknown'}
    if method is not None:
        result['method'] = method if isinstance(method, str) and method in _METHODS else 'unrecognized_method'
    if exception is not None:
        name = exception if isinstance(exception, str) else type(exception).__name__
        result['exception_type'] = name if _CLASS.fullmatch(name) else 'Exception'
    if original_code is not None:
        result['original_code'] = stable_code(original_code, 'unclassified_error')
    return result


class NativeEventFailure(ProviderAdmissionError):
    """Keep an original typed code across the asynchronous RPC disconnect path."""
    def __init__(self, code, *, phase, method=None, exception=None, original_code=None):
        self.code = stable_code(code, 'native_event_processing_failed')
        self.diagnostic = diagnostic(phase=phase, method=method, exception=exception,
                                     original_code=original_code)
        super().__init__(self.code, 'Le traitement natif a été interrompu.')


class NonCriticalNativeEvent(Exception):
    """Raised only while decoding optional telemetry, never by event persistence."""
    def __init__(self, *, method, exception='ValueError'):
        self.diagnostic = diagnostic(phase='notification', method=method, exception=exception)
        super().__init__('Optional native notification could not be decoded')


def native_failure(exception, *, phase, method=None):
    if isinstance(exception, NativeEventFailure):
        if method is not None and 'method' not in exception.diagnostic:
            exception.diagnostic.update(diagnostic(phase=exception.diagnostic['phase'], method=method))
        return exception
    original = getattr(exception, 'code', None)
    code = stable_code(original, 'native_event_processing_failed')
    return NativeEventFailure(code, phase=phase, method=method, exception=exception,
                              original_code=original if code == original else None)


def category(code):
    if code in {'context_budget_exceeded','context_result_budget_exceeded','api_context_length_exceeded'}:
        return 'context'
    if code in {'provider_cancelled', 'cancelled', 'interrupted'}:
        return 'cancelled'
    if code in {'deadline_exceeded', 'native_request_timeout', 'native_account_status_timeout'}:
        return 'deadline'
    if code in {'api_rate_limited', 'rate_limited', 'quota_exceeded'}:
        return 'rate_limit'
    if code in {'api_credentials_rejected', 'api_credential_unavailable', 'subscription_login_required',
                'native_account_changed', 'identity_expired', 'identity_revoked', 'authentication_error'}:
        return 'authentication'
    if any(word in code for word in ('denied', 'forbidden', 'permission', 'policy', 'unexpected_mcp',
                                     'model_selection_mismatch')):
        return 'authorization'
    if code in {'native_frame_too_large', 'invalid_native_frame', 'invalid_native_notification',
                'native_message_id_missing', 'api_response_invalid', 'api_tool_arguments_invalid',
                'provider_empty_response'}:
        return 'protocol'
    if code in {'native_event_processing_failed', 'event_too_large', 'native_diagnostic_failed', 'server_processing_failed'}:
        return 'processing'
    if code in {'native_disconnected', 'native_rpc_refused', 'native_start_failed',
                'api_transport_interrupted', 'api_stream_truncated', 'api_response_incomplete'}:
        return 'transport'
    if code in {'invalid_arguments', 'invalid_relation_request'}:
        return 'contract'
    return 'unavailable'


def error_payload(exception, *, phase='provider_send', partial_results_preserved=False):
    """Additive error-event contract shared by native and API execution paths."""
    original = getattr(exception, 'code', None)
    programming_error = original is None and isinstance(exception, (KeyError, IndexError, TypeError, AttributeError))
    code = 'server_processing_failed' if programming_error else stable_code(original)
    if programming_error:phase = 'server_processing'
    kind = category(code)
    action = ('reauthenticate' if kind == 'authentication' else
              'contact_operator' if kind in {'authorization', 'processing', 'protocol', 'contract', 'unavailable'} else
              'retry_new_request' if kind in {'transport', 'deadline', 'rate_limit', 'context'} else
              'review_partial_results')
    message = {
        'context': 'La demande dépasse la place disponible pour ce modèle. Réduisez son périmètre ou choisissez un modèle avec davantage de contexte.',
        'authentication': 'La connexion doit être vérifiée avant une nouvelle demande.',
        'authorization': 'Les droits ou les conditions de sécurité ne permettent pas de poursuivre.',
        'deadline': 'Le traitement a dépassé son délai. Aucun nouvel essai automatique n’a été lancé.',
        'cancelled': 'Le traitement a été interrompu.',
        'rate_limit': 'La limite du moteur empêche de poursuivre cette demande.',
        'protocol': 'Un événement du moteur n’a pas pu être interprété de façon sûre.',
        'processing': 'La transmission d’un événement a été interrompue. Les résultats déjà enregistrés sont conservés.',
        'contract': 'La demande ne respecte pas le contrat attendu.',
        'transport': 'La connexion au moteur a été interrompue. Aucun nouvel essai automatique n’a été lancé.',
        'unavailable': 'Le moteur n’a pas pu terminer cette demande.',
    }[kind]
    if programming_error:
        message = 'Le service n’a pas pu terminer cette demande. Les résultats déjà enregistrés sont conservés.'
    details = getattr(exception, 'diagnostic', None)
    if isinstance(details, dict):
        details = diagnostic(phase=details.get('phase'), method=details.get('method'),
            exception=details.get('exception_type'), original_code=details.get('original_code'))
    else:
        details = diagnostic(phase=phase, exception=exception, original_code=code)
    return {'schema_version': 1, 'code': code, 'message': message, 'category': kind,
            'can_resume': False,
            'recovery': {'action': action, 'automatic': False, 'review_required': True},
            'partial_results_preserved': partial_results_preserved is True,
            'diagnostic': details}
