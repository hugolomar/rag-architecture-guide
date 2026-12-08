"""Unit tests for OIDC token validator adapter.

Verifies cryptographic JWT verification, issuer/audience validation, expiration
checks, and caller context extraction from token claims.
"""

import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.exceptions import PyJWKClientConnectionError

from src.domain.ports.identity import TokenValidatorPort

pytestmark = pytest.mark.unit


# ==========================================
# RSA KEY FIXTURES & HELPER FUNCTIONS
# ==========================================


@pytest.fixture(scope="module")
def rsa_key_pair() -> tuple[str, str]:
    """Generate an RSA public/private key pair for JWT signing in PEM format."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")

    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )

    return private_pem, public_pem


def _build_test_token(
    private_key_pem: str,
    sub: str = "7f3a1c2e-8b44-4d1a-9e06-2c5b8a1d4f70",
    groups: list[str] | None = None,
    iss: str = "https://idp.crateexpectations.example/realms/enterprise",
    aud: str = "rag-query-api",
    exp_offset: int = 3600,
) -> str:
    """Create a signed JWT token for testing."""
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": sub,
        "iss": iss,
        "aud": aud,
        "iat": now - 10,
        "exp": now + exp_offset,
        "groups": groups or ["all-employees", "engineering-core"],
    }
    return jwt.encode(payload, private_key_pem, algorithm="RS256")


# ==========================================
# HAPPY PATH & CLAIM EXTRACTION
# ==========================================


def test_validator_inherits_from_port(rsa_key_pair: tuple[str, str]) -> None:
    """Verify that OIDCValidatorAdapter satisfies TokenValidatorPort."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter

    _, public_pem = rsa_key_pair
    adapter = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )
    assert isinstance(adapter, TokenValidatorPort)


def test_valid_token_extraction(rsa_key_pair: tuple[str, str]) -> None:
    """Verify successful validation and caller context extraction."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter

    private_pem, public_pem = rsa_key_pair
    token = _build_test_token(
        private_pem,
        sub="jordan-123",
        groups=["all-employees", "engineering-core"],
    )

    validator = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    context = validator.validate_token(token)
    assert context.user_id == "jordan-123"
    assert context.groups == {"all-employees", "engineering-core"}


# ==========================================
# SECURITY REJECTIONS & EDGE CASES
# ==========================================


def test_expired_token_rejection(rsa_key_pair: tuple[str, str]) -> None:
    """Verify that expired tokens fail loud."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
    from src.domain.exceptions import AuthenticationError

    private_pem, public_pem = rsa_key_pair
    token = _build_test_token(private_pem, exp_offset=-60)

    validator = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    with pytest.raises(AuthenticationError, match="Token has expired"):
        validator.validate_token(token)


def test_invalid_issuer_rejection(rsa_key_pair: tuple[str, str]) -> None:
    """Verify that tokens from untrusted issuers fail loud."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
    from src.domain.exceptions import AuthenticationError

    private_pem, public_pem = rsa_key_pair
    token = _build_test_token(private_pem, iss="https://rogue-idp.example")

    validator = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    with pytest.raises(AuthenticationError, match="Invalid issuer"):
        validator.validate_token(token)


def test_invalid_audience_rejection(rsa_key_pair: tuple[str, str]) -> None:
    """Verify that tokens for different audiences fail loud."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
    from src.domain.exceptions import AuthenticationError

    private_pem, public_pem = rsa_key_pair
    token = _build_test_token(private_pem, aud="other-api")

    validator = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    with pytest.raises(AuthenticationError, match="Invalid audience"):
        validator.validate_token(token)


def test_missing_groups_claim_rejection(rsa_key_pair: tuple[str, str]) -> None:
    """Verify that tokens missing mandatory groups claim fail loud."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
    from src.domain.exceptions import AuthenticationError

    private_pem, public_pem = rsa_key_pair
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": "user-1",
            "iss": "https://idp.crateexpectations.example/realms/enterprise",
            "aud": "rag-query-api",
            "exp": now + 3600,
        },
        private_pem,
        algorithm="RS256",
    )

    validator = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    with pytest.raises(AuthenticationError, match="Missing groups claim"):
        validator.validate_token(token)


# ==========================================
# JWKS DISCOVERY & CONFIGURATION EDGE CASES
# ==========================================


def test_jwks_validation_success(rsa_key_pair: tuple[str, str]) -> None:
    """Verify token validation via JWKS signing key resolution."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter

    private_pem, public_pem = rsa_key_pair
    token = _build_test_token(
        private_pem,
        sub="1c9e6b30-5a27-4f83-8d14-6e0a9c3b7d52",
        groups=["all-employees", "engineering-core"],
    )
    public_key_obj = serialization.load_pem_public_key(public_pem.encode("utf-8"))

    with patch("src.adapters.auth.oidc_validator.PyJWKClient") as mock_jwk_cls:
        mock_client = MagicMock()
        mock_client.get_signing_key_from_jwt.return_value = SimpleNamespace(key=public_key_obj)
        mock_jwk_cls.return_value = mock_client

        validator = OIDCValidatorAdapter(
            jwks_url="http://keycloak:8080/realms/enterprise/protocol/openid-connect/certs",
            expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
            expected_audience="rag-query-api",
        )
        context = validator.validate_token(token)

    mock_jwk_cls.assert_called_once_with(
        "http://keycloak:8080/realms/enterprise/protocol/openid-connect/certs",
        cache_keys=True,
        timeout=5.0,
    )
    mock_client.get_signing_key_from_jwt.assert_called_once_with(token)
    assert context.user_id == "1c9e6b30-5a27-4f83-8d14-6e0a9c3b7d52"
    assert context.groups == {"all-employees", "engineering-core"}


def test_jwks_connection_error_scrubs_transport_details(rsa_key_pair: tuple[str, str]) -> None:
    """Verify JWKS fetch errors raise AuthenticationError without raw transport noise."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
    from src.domain.exceptions import AuthenticationError

    private_pem, _ = rsa_key_pair
    token = _build_test_token(private_pem)

    with patch("src.adapters.auth.oidc_validator.PyJWKClient") as mock_jwk_cls:
        mock_client = MagicMock()
        mock_client.get_signing_key_from_jwt.side_effect = PyJWKClientConnectionError(
            "HTTPConnectionPool(host='keycloak', port=8080): Max retries exceeded"
        )
        mock_jwk_cls.return_value = mock_client

        validator = OIDCValidatorAdapter(
            jwks_url="http://keycloak:8080/realms/enterprise/protocol/openid-connect/certs",
            expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
            expected_audience="rag-query-api",
        )
        with pytest.raises(AuthenticationError, match="Unable to resolve token signing key") as exc:
            validator.validate_token(token)

    assert "HTTPConnectionPool" not in str(exc.value)


def test_unconfigured_validator_fails_loudly(rsa_key_pair: tuple[str, str]) -> None:
    """Verify validator fails cleanly when neither public_key nor jwks_url is configured."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
    from src.domain.exceptions import AuthenticationError

    private_pem, _ = rsa_key_pair
    token = _build_test_token(private_pem)

    validator = OIDCValidatorAdapter(
        public_key="",
        jwks_url="",
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    with pytest.raises(AuthenticationError, match="not configured"):
        validator.validate_token(token)


def test_api_settings_includes_oidc_jwks_url() -> None:
    """Verify APISettings exposes oidc_jwks_url configuration field."""
    from src.api.config import APISettings

    settings = APISettings(
        oidc_jwks_url="http://keycloak:8080/realms/enterprise/protocol/openid-connect/certs"
    )
    assert (
        settings.oidc_jwks_url
        == "http://keycloak:8080/realms/enterprise/protocol/openid-connect/certs"
    )


def test_non_catalog_groups_are_filtered_to_empty_entitlements(
    rsa_key_pair: tuple[str, str],
) -> None:
    """Verify tokens carrying only unrecognized IdP groups resolve to an empty group set."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter

    private_pem, public_pem = rsa_key_pair
    token = _build_test_token(
        private_pem,
        sub="user-unentitled",
        groups=["default-roles-enterprise", "offline_access"],
    )

    validator = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    context = validator.validate_token(token)
    assert context.user_id == "user-unentitled"
    assert context.groups == set()


def test_mixed_catalog_and_non_catalog_groups_retains_valid_entitlements(
    rsa_key_pair: tuple[str, str],
) -> None:
    """Verify unrecognized IdP groups are ignored while valid catalog entitlements remain."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
    from src.domain.enums import IdPGroup

    private_pem, public_pem = rsa_key_pair
    token = _build_test_token(
        private_pem,
        sub="user-mixed",
        groups=["offline_access", "engineering-core", "uma_authorization"],
    )

    validator = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    context = validator.validate_token(token)
    assert context.user_id == "user-mixed"
    assert context.groups == {IdPGroup.ENGINEERING_CORE}


def test_empty_groups_claim_returns_empty_entitlements(
    rsa_key_pair: tuple[str, str],
) -> None:
    """Verify an explicit empty groups list resolves cleanly to an empty group set."""
    from src.adapters.auth.oidc_validator import OIDCValidatorAdapter

    private_pem, public_pem = rsa_key_pair
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": "user-empty-groups",
            "iss": "https://idp.crateexpectations.example/realms/enterprise",
            "aud": "rag-query-api",
            "iat": now - 10,
            "exp": now + 3600,
            "groups": [],
        },
        private_pem,
        algorithm="RS256",
    )

    validator = OIDCValidatorAdapter(
        public_key=public_pem,
        expected_issuer="https://idp.crateexpectations.example/realms/enterprise",
        expected_audience="rag-query-api",
    )

    context = validator.validate_token(token)
    assert context.user_id == "user-empty-groups"
    assert context.groups == set()
