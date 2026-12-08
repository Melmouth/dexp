"""Real asymmetric OIDC access-token validation with operator-defined authorization.

OIDC logout is not a universal token revocation protocol. A bounded token age and
our server-side revoke-before register limit validity; deployments may add IdP
revocation notifications through the authenticated administration channel.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import time
from urllib.parse import urlparse

import jwt
from fastapi import HTTPException


@dataclass(frozen=True)
class Principal:
    user_id: str
    subject: str
    issuer: str
    display_name: str
    groups: tuple[str, ...]
    issued_at: int
    expires_at: int
    token_id: str | None = None
    login_issued_at: int | None = None
    password_change_required: bool = False
    credential_version: int | None = None


def credential_deadline(principal, max_age_seconds):
    return min(principal.expires_at, principal.issued_at + max_age_seconds)


def revocation_epoch(principal):
    login_issued_at = getattr(principal, 'login_issued_at', None)
    return principal.issued_at if login_issued_at is None else login_issued_at


def user_identifier(issuer: str, subject: str):
    return hashlib.sha256((issuer + '\0' + subject).encode()).hexdigest()


class OIDCAuthenticator:
    def __init__(self, config, *, jwks_client=None):
        self.config = config
        if not config.issuer or not config.audience or not config.jwks_url:
            raise ValueError('issuer, audience and jwks_url must be configured before accepting users')
        for endpoint in (config.issuer,config.jwks_url):
            parsed=urlparse(endpoint)
            if (parsed.scheme!='https' or not parsed.netloc or parsed.username or parsed.password
                    or parsed.fragment or parsed.query):
                raise ValueError('OIDC issuer and JWKS endpoints require credential-free HTTPS addresses')
        self.keys = jwks_client or jwt.PyJWKClient(config.jwks_url, timeout=5, lifespan=300)

    def authenticate(self, token: str) -> Principal:
        try:
            if not isinstance(token, str) or len(token) > 32768:
                raise ValueError('Invalid token')
            signing_key = self.keys.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, signing_key, algorithms=list(self.config.algorithms),
                                audience=self.config.audience, issuer=self.config.issuer,
                                options={'require': ['exp', 'iat', 'sub', 'iss', 'aud']}, leeway=5)
            subject = claims['sub']
            issued = claims['iat']
            expires = claims['exp']
            if (not isinstance(subject, str) or not subject or len(subject) > 256
                    or type(issued) is not int or type(expires) is not int
                    or time.time() - issued > self.config.max_token_age_seconds
                    or issued > time.time() + 5 or expires <= issued):
                raise ValueError('Invalid token claims')
            groups = claims.get(self.config.groups_claim, [])
            if (not isinstance(groups, list) or len(groups) > 256 or any(
                    not isinstance(g, str) or not g or len(g) > 256 for g in groups)):
                raise ValueError('Invalid group claim')
            name = claims.get('name') or claims.get('preferred_username') or subject
            if not isinstance(name, str):
                name = subject
            token_id = claims.get('jti')
            if token_id is not None and (not isinstance(token_id, str) or len(token_id) > 256):
                raise ValueError('Invalid token identifier')
            return Principal(user_identifier(claims['iss'], subject), subject, claims['iss'],
                             name[:256], tuple(sorted(set(groups))), issued, expires, token_id)
        except (jwt.PyJWTError, ValueError, TypeError, KeyError, OSError):
            raise HTTPException(401, detail={'code': 'authentication_required',
                                           'message': 'Connexion entreprise requise.'},
                                headers={'WWW-Authenticate': 'Bearer'}) from None

    def workspace_ids(self, principal):
        return [w.id for w in self.config.workspaces if self.can_access(principal, w)]

    @staticmethod
    def can_access(principal, workspace):
        return (principal.user_id in workspace.users or principal.subject in workspace.users
                or bool(set(principal.groups) & set(workspace.groups)))

    def is_operator(self, principal):
        return bool(set(principal.groups) & set(self.config.operator_groups))
