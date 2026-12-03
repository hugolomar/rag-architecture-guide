"""Unit tests for FastAPI composition root dependencies and runtime settings."""

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from src.api.config import APISettings
from src.api.dependencies import get_orchestrator, get_settings, get_token_validator
from src.api.main import app
from src.domain.ports.identity import TokenValidatorPort
from src.domain.queries import CallerContext, GenerationResult
from src.orchestration.query_orchestrator import QueryOrchestrator

pytestmark = pytest.mark.unit


# ==========================================
# DEPENDENCY INJECTION & SINGLETON REUSE
# ==========================================


def test_get_token_validator_reuses_app_state_singleton() -> None:
    """Verify get_token_validator returns the lifespan singleton instead of re-instantiating."""
    singleton_validator = MagicMock(spec=TokenValidatorPort)
    dummy_app = FastAPI()
    dummy_app.state.token_validator = singleton_validator
    request = Request({"type": "http", "app": dummy_app})
    settings = APISettings(_env_file=None)

    resolved = get_token_validator(request=request, settings=settings)

    assert resolved is singleton_validator


def test_api_settings_reads_log_level_and_otel_env_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify APISettings reads LOG_LEVEL and standard OpenTelemetry environment variables."""
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel:4318")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "custom-api-service")

    settings = APISettings(_env_file=None)

    assert settings.log_level == "DEBUG"
    assert settings.otel_exporter_otlp_endpoint == "http://otel:4318"
    assert settings.otel_service_name == "custom-api-service"


def test_query_timeout_detail_reflects_configured_budget() -> None:
    """Verify HTTP 504 detail message reports the active timeout_budget_seconds value."""

    class _StubValidator(TokenValidatorPort):
        def validate_token(self, token: str) -> CallerContext:
            return CallerContext(user_id="user-1", groups=set())

    class _TimingOutOrchestrator(QueryOrchestrator):
        def execute_with_context(
            self,
            query: str,
            bearer_token: str,
            top_k: int = 3,
        ) -> tuple[GenerationResult, CallerContext]:
            raise TimeoutError("exceeded")

    orchestrator = _TimingOutOrchestrator(
        token_validator=_StubValidator(),
        retriever=MagicMock(),
        generator=MagicMock(),
    )
    custom_settings = APISettings(_env_file=None, timeout_budget_seconds=2.5)

    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    app.dependency_overrides[get_settings] = lambda: custom_settings
    try:
        client = TestClient(app)
        response = client.post(
            "/query",
            headers={"Authorization": "Bearer any-token"},
            json={"query": "Test timeout budget message", "top_k": 3},
        )
        assert response.status_code == 504
        body = response.json()
        assert body["detail"] == "Execution timeout budget exceeded (2.5 seconds)"
        assert body["error_code"] == "timeout_exceeded"
    finally:
        app.dependency_overrides.clear()
