"""OIDC JWT bearer token validator adapter.

Implements TokenValidatorPort by verifying cryptographic signatures (RS256)
via OIDC JWKS discovery or an explicit public key, enforcing issuer, audience,
and expiration constraints and extracting authoritative caller identity and
group claims.
"""

from typing import Any

import jwt
from jwt import PyJWKClient
from jwt.exceptions import (
    ExpiredSignatureError,
    InvalidAudienceError,
    InvalidIssuerError,
    PyJWKClientError,
    PyJWTError,
)

from src.domain.enums import IdPGroup
from src.domain.exceptions import AuthenticationError
from src.domain.ports.identity import TokenValidatorPort
from src.domain.queries import CallerContext

_VALID_IDP_GROUPS: frozenset[str] = frozenset(member.value for member in IdPGroup)


class OIDCValidatorAdapter(TokenValidatorPort):
    """Verifies OIDC bearer tokens against JWKS endpoints or static public keys."""

    def __init__(
        self,
        expected_issuer: str,
        expected_audience: str,
        public_key: str = "",
        jwks_url: str = "",
        algorithm: str = "RS256",
        jwks_timeout: float = 5.0,
    ) -> None:
        """Initialize the OIDC validator.

        Args:
            expected_issuer: Authoritative OIDC issuer URL.
            expected_audience: Expected client audience identifier.
            public_key: Optional RSA public key in PEM format for static verification.
            jwks_url: Optional OIDC JWKS endpoint URL for dynamic key resolution.
            algorithm: Cryptographic algorithm (defaults to RS256).
            jwks_timeout: Timeout in seconds for JWKS HTTP key retrieval.
        """
        self.public_key = public_key.strip()
        self.jwks_url = jwks_url.strip()
        self.expected_issuer = expected_issuer
        self.expected_audience = expected_audience
        self.algorithm = algorithm
        self._jwk_client: PyJWKClient | None = (
            PyJWKClient(self.jwks_url, cache_keys=True, timeout=jwks_timeout)
            if self.jwks_url
            else None
        )

    def _resolve_verification_key(self, token: str) -> Any:
        """Resolve the cryptographic verification key from JWKS or static PEM configuration."""
        if self._jwk_client is not None:
            try:
                return self._jwk_client.get_signing_key_from_jwt(token).key
            except PyJWKClientError as exc:
                raise AuthenticationError("Unable to resolve token signing key") from exc

        if self.public_key:
            return self.public_key

        raise AuthenticationError("OIDC validator is not configured with a public key or JWKS URL")

    def validate_token(self, token: str) -> CallerContext:
        """Validate bearer token signature, claims, and expiry, returning verified caller context.

        Args:
            token: Encoded JWT bearer token string.

        Returns:
            CallerContext containing verified user_id and groups set.

        Raises:
            AuthenticationError: When token is missing, expired, forged, or invalid.
        """
        if not token or not token.strip():
            raise AuthenticationError("Missing authorization token")

        clean_token = token.strip()
        if clean_token.lower().startswith("bearer "):
            clean_token = clean_token[7:].strip()

        verification_key = self._resolve_verification_key(clean_token)

        try:
            payload: dict[str, Any] = jwt.decode(
                clean_token,
                verification_key,
                algorithms=[self.algorithm],
                issuer=self.expected_issuer,
                audience=self.expected_audience,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except ExpiredSignatureError as exc:
            raise AuthenticationError(f"Token has expired: {exc}") from exc
        except InvalidIssuerError as exc:
            raise AuthenticationError(f"Invalid issuer: {exc}") from exc
        except InvalidAudienceError as exc:
            raise AuthenticationError(f"Invalid audience: {exc}") from exc
        except PyJWTError as exc:
            raise AuthenticationError(f"Invalid token signature or structure: {exc}") from exc

        sub = payload.get("sub")
        if not sub or not isinstance(sub, str):
            raise AuthenticationError("Missing subject (sub) claim in token")

        raw_groups = payload.get("groups")
        if raw_groups is None or not isinstance(raw_groups, list):
            raise AuthenticationError("Missing groups claim in token")

        groups = {IdPGroup(g) for g in raw_groups if isinstance(g, str) and g in _VALID_IDP_GROUPS}

        return CallerContext(
            user_id=sub,
            groups=groups,
        )
