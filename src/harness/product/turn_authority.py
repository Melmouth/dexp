"""Bounded execution authority for an already admitted server turn."""
from types import SimpleNamespace

from .auth import credential_deadline, revocation_epoch
from .store import ProductError


def admit_turn(store, config, principal):
    if store.revoked(principal):
        raise ProductError('identity_revoked', 'Votre connexion a été révoquée.', 401)
    now = store.clock()
    expiry = credential_deadline(principal, config.max_token_age_seconds)
    if now >= expiry:
        raise ProductError('identity_expired', 'Votre connexion a expiré.', 401)
    return {'principal_issued_at': revocation_epoch(principal),
            'principal_expires_at': expiry,
            'turn_expires_at': now + config.max_task_seconds}


def turn_deadline(binding):
    return binding.get('turn_expires_at', binding.get('principal_expires_at', 0))


def require_turn_identity(store, binding):
    actor = SimpleNamespace(user_id=binding['user_id'], issued_at=binding.get('principal_issued_at', 0))
    # Older bindings use the original credential lifetime and error contract.
    admitted = 'turn_expires_at' in binding
    if store.revoked(actor):
        code = 'identity_revoked' if admitted else 'identity_expired'
        raise ProductError(code, 'Votre connexion a été révoquée.', 401)
    if store.clock() >= turn_deadline(binding):
        if admitted:
            raise ProductError('deadline_exceeded', 'Le travail a atteint son échéance serveur.', 409)
        raise ProductError('identity_expired', 'Votre connexion a expiré.', 401)
