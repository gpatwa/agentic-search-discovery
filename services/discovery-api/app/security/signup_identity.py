"""Verify the sign-in token that proves a person is behind a sign-up request.

Provider-neutral OIDC: any identity provider that issues RS256 JWTs and publishes a JWKS (Entra External ID,
Keycloak, Ory Kratos) works. The provider does the hard part (passwords, email verification, bot checks); the API
only checks the token and keeps one account per ``issuer|subject``. Entra External ID does not emit
``email_verified`` by default, so that check can be switched off. The token is never logged.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

import httpx
from jose import JWTError, jwt

from app.security.auth import ALGORITHMS, AuthError, JwksCache


@dataclass(frozen=True)
class SignupIdentity:
    subject: str  # f"{iss}|{sub}", unique across issuers
    email: str | None


class SignupIdentityVerifier:
    def __init__(
        self,
        issuer: str,
        audience: str,
        jwks_url: str,
        required_scope: str | None = None,
        require_email_verified: bool = True,
        leeway_seconds: int = 60,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not issuer or not audience or not jwks_url:
            raise ValueError("issuer, audience and jwks_url are required")
        self._issuer = issuer
        self._audience = audience
        self._required_scope = required_scope
        self._require_email_verified = require_email_verified
        self._leeway = leeway_seconds
        self._jwks = JwksCache(jwks_url, transport=transport, clock=clock)

    def verify(self, token: str) -> SignupIdentity:
        try:
            header = jwt.get_unverified_header(token)
        except JWTError as exc:
            raise AuthError(401, "malformed token") from exc
        if header.get("alg") not in ALGORITHMS:
            raise AuthError(401, "unsupported algorithm")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise AuthError(401, "no key id")
        key = self._jwks.key_for(kid)
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                audience=self._audience,
                issuer=self._issuer,
                # The API receives only the ID token, so there is no access token to check ``at_hash`` against.
                # Keycloak (and most providers) put ``at_hash`` in the ID token, and python-jose refuses such a
                # token when no access token is supplied.
                options={"leeway": self._leeway, "require_exp": True, "require_iat": False, "verify_at_hash": False},
            )
        except JWTError as exc:
            raise AuthError(401, f"invalid token ({type(exc).__name__})") from exc
        if self._required_scope and self._required_scope not in str(claims.get("scp", "")).split():
            raise AuthError(401, "token lacks the required scope")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise AuthError(401, "no subject")
        email = claims.get("email")
        email = email if isinstance(email, str) and email else None
        if self._require_email_verified and claims.get("email_verified") not in (True, "true"):
            raise AuthError(401, "email not verified")
        return SignupIdentity(subject=f"{self._issuer}|{sub}", email=email)
