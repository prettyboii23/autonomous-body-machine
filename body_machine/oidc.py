"""GitHub Actions OIDC verification for the Dual Bridge.

Lets workflows in the allow-listed repositories call protected endpoints with a
short-lived GitHub-signed JWT instead of a long-lived shared bridge key.
No extra secret is stored in GitHub: the workflow requests a token for this
audience at run time (``id-token: write``).
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import jwt

logger = logging.getLogger(__name__)

GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com"
GITHUB_OIDC_JWKS_URL = "https://token.actions.githubusercontent.com/.well-known/jwks"
# Only these events on the allow-listed branch may use OIDC. Fork pull requests
# and other events are rejected even if their token names the same repository.
_ALLOWED_EVENTS = frozenset({"schedule", "workflow_dispatch"})


class GitHubOidcGuard:
    """Verify GitHub Actions OIDC JWTs for one audience, allow-listed repositories, and branch."""

    def __init__(self, audience: str, repository: str, ref: str = "refs/heads/main") -> None:
        self.audience = audience.strip()
        self.repository = repository.strip()
        self.ref = ref.strip()
        self._jwk_client: Any | None = None
        self._jwk_client_lock = threading.Lock()

    def _allowed_repositories(self) -> set[str]:
        """Repositories allowed to use OIDC, from the comma-separated allow-list."""
        return {repo.strip().lower() for repo in self.repository.split(",") if repo.strip()}

    @property
    def enabled(self) -> bool:
        return bool(self.audience and self._allowed_repositories() and self.ref)

    def _get_jwk_client(self) -> Any | None:
        if self._jwk_client is not None:
            return self._jwk_client
        with self._jwk_client_lock:
            if self._jwk_client is not None:
                return self._jwk_client
            try:
                self._jwk_client = jwt.PyJWKClient(
                    GITHUB_OIDC_JWKS_URL, cache_jwk_set=True, lifespan=300, timeout=15
                )
            except Exception as exc:  # pragma: no cover - depends on PyJWT internals
                logger.warning("GitHub OIDC JWKS client init failed: %s", exc)
                return None
        return self._jwk_client

    def verify_token(self, token: str) -> bool:
        """Return True only for a valid GitHub-signed token for our repo/branch/events."""
        if not self.enabled or not token:
            return False
        client = self._get_jwk_client()
        if client is None:
            return False
        try:
            signing_key = client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=GITHUB_OIDC_ISSUER,
                options={
                    "require": ["exp", "iat", "aud", "iss", "repository", "ref", "event_name"]
                },
            )
        except Exception as exc:
            logger.info("Rejected GitHub OIDC token: %s", exc)
            return False
        if str(claims.get("repository", "")).lower() not in self._allowed_repositories():
            logger.warning("Rejected GitHub OIDC token for repository=%s", claims.get("repository"))
            return False
        if str(claims.get("ref", "")) != self.ref:
            logger.info("Rejected GitHub OIDC token for ref=%s", claims.get("ref"))
            return False
        if str(claims.get("event_name", "")) not in _ALLOWED_EVENTS:
            logger.info("Rejected GitHub OIDC token for event=%s", claims.get("event_name"))
            return False
        return True

    def verify_authorization(self, authorization: str | None) -> bool:
        """Accept an ``Authorization: Bearer <jwt>`` header produced by GitHub Actions."""
        if not authorization:
            return False
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return False
        return self.verify_token(token.strip())
