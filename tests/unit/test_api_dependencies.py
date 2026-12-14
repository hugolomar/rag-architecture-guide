"""Unit tests for FastAPI composition root dependencies and runtime settings."""

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from src.api.config import APISettings
from src.api.dependencies import (
    build_telemetry_manager,
    get_generator,
    get_orchestrator,
    get_qdrant_client,
    get_retriever,
    get_settings,
    get_token_validator,
)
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
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://alloy:4317")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "custom-api-service")
    monkeypatch.setenv("OTEL_EXPORT_TIMEOUT_SECONDS", "3.5")

    settings = APISettings(_env_file=None)

    assert settings.log_level == "DEBUG"
    assert settings.otel_exporter_otlp_endpoint == "http://alloy:4317"
    assert settings.otel_service_name == "custom-api-service"
    assert settings.otel_export_timeout_seconds == 3.5


def test_build_telemetry_manager_wires_otlp_endpoint() -> None:
    """Verify build_telemetry_manager forwards OTLP endpoint, timeout, and service name."""
    settings = APISettings(
        _env_file=None,
        otel_exporter_otlp_endpoint="http://alloy:4317",
        otel_service_name="custom-query-api",
        otel_export_timeout_seconds=0.5,
    )

    manager = build_telemetry_manager(settings)
    try:
        assert manager.service_name == "custom-query-api"
        assert manager.otlp_endpoint == "http://alloy:4317"
        assert manager.export_timeout_seconds == 0.5
    finally:
        manager.flush_and_shutdown()


def test_dependency_fallbacks_cache_singletons_on_app_state() -> None:
    """Verify fallback DI providers cache constructed singletons on app.state across requests."""
    dummy_app = FastAPI()
    request = Request({"type": "http", "app": dummy_app})
    settings = APISettings(_env_file=None, qdrant_in_memory=True, use_mock_generation=True)

    v1 = get_token_validator(request=request, settings=settings)
    v2 = get_token_validator(request=request, settings=settings)
    assert v1 is v2

    c1 = get_qdrant_client(request=request, settings=settings)
    c2 = get_qdrant_client(request=request, settings=settings)
    assert c1 is c2

    r1 = get_retriever(request=request, settings=settings, client=c1)
    r2 = get_retriever(request=request, settings=settings, client=c1)
    assert r1 is r2

    g1 = get_generator(request=request, settings=settings)
    g2 = get_generator(request=request, settings=settings)
    assert g1 is g2

    from src.api.dependencies import get_ai_observer, get_prompt_registry, get_telemetry_manager

    t1 = get_telemetry_manager(request=request, settings=settings)
    ao1 = get_ai_observer(request=request, settings=settings, telemetry_manager=t1)
    pr1 = get_prompt_registry(request=request, settings=settings, telemetry_manager=t1)
    o1 = get_orchestrator(
        request=request,
        settings=settings,
        token_validator=v1,
        retriever=r1,
        generator=g1,
        telemetry_manager=t1,
        ai_observer=ao1,
        prompt_registry=pr1,
    )
    o2 = get_orchestrator(
        request=request,
        settings=settings,
        token_validator=v1,
        retriever=r1,
        generator=g1,
        telemetry_manager=t1,
        ai_observer=ao1,
        prompt_registry=pr1,
    )
    assert o1 is o2
    assert o1._tracer is t1.tracer
    t1.flush_and_shutdown()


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
            *,
            trace_id: str = "",
            request_id: str = "",
        ) -> tuple[GenerationResult, CallerContext]:
            _ = (query, bearer_token, top_k, trace_id, request_id)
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


def test_lifespan_sets_default_litellm_local_model_cost_map_without_overwriting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify lifespan configures LITELLM_LOCAL_MODEL_COST_MAP at startup via setdefault."""
    import os

    from src.api import main as api_main

    monkeypatch.delenv("LITELLM_LOCAL_MODEL_COST_MAP", raising=False)
    monkeypatch.setattr(
        api_main,
        "APISettings",
        lambda: APISettings(_env_file=None, qdrant_in_memory=True, use_mock_generation=True),
    )

    with TestClient(api_main.create_app()):
        assert os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "true"

    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "false")
    with TestClient(api_main.create_app()):
        assert os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "false"


def test_lifespan_flushes_telemetry_when_startup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify lifespan finally block still flushes telemetry if startup warmup fails."""
    from src.api import main as api_main

    fake_manager = MagicMock()
    fake_manager.is_shutdown = False
    monkeypatch.setattr(
        api_main,
        "APISettings",
        lambda: APISettings(_env_file=None, qdrant_in_memory=False, use_mock_generation=True),
    )
    monkeypatch.setattr(api_main, "build_telemetry_manager", lambda settings: fake_manager)
    monkeypatch.setattr(api_main, "build_qdrant_client", lambda settings: MagicMock())

    broken_embedder = MagicMock()
    broken_embedder.warmup.side_effect = RuntimeError("weights missing")
    monkeypatch.setattr(api_main, "build_embedder", lambda settings: broken_embedder)

    with pytest.raises(RuntimeError, match="weights missing"):
        with TestClient(api_main.create_app()):
            pass

    fake_manager.flush_and_shutdown.assert_called_once()


def test_build_qdrant_client_applies_timeout_budget() -> None:
    """Verify remote QdrantClient instances receive an explicit bounded timeout."""
    from unittest.mock import patch

    from src.api.dependencies import build_qdrant_client

    settings = APISettings(
        _env_file=None,
        qdrant_in_memory=False,
        qdrant_host="qdrant",
        qdrant_port=6333,
        timeout_budget_seconds=7.0,
    )
    with patch("src.api.dependencies.QdrantClient") as mock_qdrant_cls:
        build_qdrant_client(settings)

    mock_qdrant_cls.assert_called_once_with(host="qdrant", port=6333, timeout=7)


def test_validation_handler_serializes_non_json_error_ctx() -> None:
    """Verify 422 handler safely encodes RequestValidationError errors containing Exception ctx."""
    import asyncio
    import inspect

    from fastapi.exceptions import RequestValidationError

    from src.api.main import create_app

    test_app = create_app()
    handler = test_app.exception_handlers[RequestValidationError]
    exc = RequestValidationError(
        [
            {
                "type": "value_error",
                "loc": ("body", "query"),
                "msg": "Value error, invalid query",
                "input": "abc",
                "ctx": {"error": ValueError("non-serializable exception")},
            }
        ]
    )
    req = Request({"type": "http", "app": test_app})
    maybe_coro = handler(req, exc)
    assert inspect.isawaitable(maybe_coro)
    response = asyncio.run(maybe_coro)

    assert response.status_code == 422
    assert b"Value error, invalid query" in response.body
