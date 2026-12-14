"""Unit tests for Langfuse and local fallback prompt registry adapters."""

import os
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from src.adapters.ai_observability.prompt_registry import (
    LangfusePromptRegistryAdapter,
    LocalFallbackPromptRegistryAdapter,
)
from src.domain.ports.prompt_registry import PromptRegistryPort
from src.domain.prompts import (
    DEFAULT_SYSTEM_TEMPLATE,
    DEFAULT_USER_TEMPLATE,
    PromptSource,
    PromptStage,
)

pytestmark = pytest.mark.unit


def _make_remote_chat_prompt(
    *,
    name: str = "rag-synthesis",
    version: int = 2,
    system_text: str = "Remote system instructions.",
    user_text: str = "Q: {{query}}\nE: {{evidence}}",
) -> MagicMock:
    prompt_obj = MagicMock()
    prompt_obj.name = name
    prompt_obj.version = version
    prompt_obj.prompt = [
        {"role": "system", "content": system_text},
        {"role": "user", "content": user_text},
    ]
    return prompt_obj


# ==========================================
# PORT INHERITANCE & LOCAL FALLBACK ADAPTER
# ==========================================


def test_adapters_inherit_from_prompt_registry_port() -> None:
    """Both remote and local fallback adapters nominally implement PromptRegistryPort."""
    local = LocalFallbackPromptRegistryAdapter()
    assert isinstance(local, PromptRegistryPort)
    assert issubclass(LangfusePromptRegistryAdapter, PromptRegistryPort)


def test_local_fallback_adapter_preserves_requested_stage_and_name() -> None:
    """Local fallback returns built-in template tagged with requested name and stage."""
    local = LocalFallbackPromptRegistryAdapter()
    resolved = local.resolve_prompt("custom-prompt", PromptStage.STAGING)

    assert resolved.name == "custom-prompt"
    assert resolved.stage == PromptStage.STAGING
    assert resolved.source == PromptSource.FALLBACK
    assert resolved.fallback_reason == "disabled"
    assert resolved.version is None
    assert resolved.system_template == DEFAULT_SYSTEM_TEMPLATE
    assert resolved.user_template == DEFAULT_USER_TEMPLATE


# ==========================================
# REMOTE RESOLUTION, TTL CACHE & ROLLBACK
# ==========================================


def test_langfuse_registry_uses_explicit_credentials_and_resolves_stage_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Adapter passes explicit credentials without env mutation and resolves stage labels."""
    for var in ("LANGFUSE_HOST", "LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)

    mock_client = MagicMock()
    mock_client.get_prompt.side_effect = [
        _make_remote_chat_prompt(version=3, system_text="Staging sys"),
        _make_remote_chat_prompt(version=2, system_text="Prod sys"),
    ]
    captured_kwargs: dict[str, Any] = {}

    def _fake_langfuse(**kwargs: Any) -> MagicMock:
        captured_kwargs.update(kwargs)
        return mock_client

    with patch(
        "src.adapters.ai_observability.prompt_registry.Langfuse", side_effect=_fake_langfuse
    ):
        adapter = LangfusePromptRegistryAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            fetch_timeout_seconds=1.5,
            cache_ttl_seconds=60.0,
        )

    assert captured_kwargs["host"] == "http://langfuse-web:3000"
    assert captured_kwargs["public_key"] == "pk-lf-test"
    assert captured_kwargs["secret_key"] == "sk-lf-test"
    assert captured_kwargs["debug"] is False
    assert "LANGFUSE_PUBLIC_KEY" not in os.environ

    staging_prompt = adapter.resolve_prompt("rag-synthesis", PromptStage.STAGING)
    prod_prompt = adapter.resolve_prompt("rag-synthesis", PromptStage.PRODUCTION)

    assert staging_prompt.version == 3
    assert staging_prompt.stage == PromptStage.STAGING
    assert staging_prompt.source == PromptSource.REMOTE
    assert staging_prompt.system_template == "Staging sys"

    assert prod_prompt.version == 2
    assert prod_prompt.stage == PromptStage.PRODUCTION
    assert prod_prompt.source == PromptSource.REMOTE
    assert prod_prompt.system_template == "Prod sys"


def test_langfuse_registry_caches_by_stage_and_picks_up_rollback_after_ttl() -> None:
    """Subsequent calls within TTL hit cache; expiry fetches updated rollback version."""
    now = [100.0]
    mock_client = MagicMock()
    mock_client.get_prompt.side_effect = [
        _make_remote_chat_prompt(version=2, system_text="V2"),
        _make_remote_chat_prompt(version=1, system_text="V1 rollback"),
    ]

    with patch("src.adapters.ai_observability.prompt_registry.Langfuse", return_value=mock_client):
        adapter = LangfusePromptRegistryAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            cache_ttl_seconds=60.0,
            clock=lambda: now[0],
        )

    first = adapter.resolve_prompt("rag-synthesis", PromptStage.PRODUCTION)
    assert first.source == PromptSource.REMOTE
    assert first.version == 2

    now[0] = 130.0
    cached = adapter.resolve_prompt("rag-synthesis", PromptStage.PRODUCTION)
    assert cached.source == PromptSource.CACHE
    assert cached.version == 2
    assert mock_client.get_prompt.call_count == 1

    # Advance past 60s TTL -> picks up rolled-back v1
    now[0] = 161.0
    rolled_back = adapter.resolve_prompt("rag-synthesis", PromptStage.PRODUCTION)
    assert rolled_back.source == PromptSource.REMOTE
    assert rolled_back.version == 1
    assert rolled_back.system_template == "V1 rollback"
    assert mock_client.get_prompt.call_count == 2


def test_langfuse_registry_cache_is_thread_safe_under_concurrent_access() -> None:
    """Concurrent resolutions do not corrupt cache state or raise."""
    mock_client = MagicMock()
    mock_client.get_prompt.return_value = _make_remote_chat_prompt(version=4)

    with patch("src.adapters.ai_observability.prompt_registry.Langfuse", return_value=mock_client):
        adapter = LangfusePromptRegistryAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            cache_ttl_seconds=60.0,
        )

    results: list[int | None] = []
    errors: list[Exception] = []

    def _worker() -> None:
        try:
            res = adapter.resolve_prompt("rag-synthesis", PromptStage.PRODUCTION)
            results.append(res.version)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert results == [4] * 12


# ==========================================
# BOUNDED TIMEOUT & FALLBACK MODES
# ==========================================


def test_langfuse_registry_falls_back_within_hard_fetch_timeout() -> None:
    """A slow Langfuse server exceeding fetch_timeout_seconds triggers deterministic fallback."""
    mock_client = MagicMock()

    def _slow_fetch(*args: Any, **kwargs: Any) -> MagicMock:
        _ = (args, kwargs)
        time.sleep(0.5)
        return _make_remote_chat_prompt(version=9)

    mock_client.get_prompt.side_effect = _slow_fetch

    with patch("src.adapters.ai_observability.prompt_registry.Langfuse", return_value=mock_client):
        adapter = LangfusePromptRegistryAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            fetch_timeout_seconds=0.1,
        )

    start = time.perf_counter()
    resolved = adapter.resolve_prompt("rag-synthesis", PromptStage.PRODUCTION)
    elapsed = time.perf_counter() - start

    assert elapsed < 0.35
    assert resolved.source == PromptSource.FALLBACK
    assert resolved.fallback_reason == "timeout"
    assert resolved.system_template == DEFAULT_SYSTEM_TEMPLATE
    assert resolved.user_template == DEFAULT_USER_TEMPLATE


@pytest.mark.parametrize(
    ("exc", "expected_reason"),
    [
        (ConnectionError("Connection refused"), "unreachable"),
        (RuntimeError("401 Unauthorized"), "auth_error"),
        (RuntimeError("404 NotFoundError: prompt not found"), "not_found"),
    ],
)
def test_langfuse_registry_falls_back_on_remote_errors(
    exc: Exception,
    expected_reason: str,
) -> None:
    """Connection, auth, and missing-label errors fall back deterministically."""
    mock_client = MagicMock()
    mock_client.get_prompt.side_effect = exc

    with patch("src.adapters.ai_observability.prompt_registry.Langfuse", return_value=mock_client):
        adapter = LangfusePromptRegistryAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
        )

    resolved = adapter.resolve_prompt("rag-synthesis", PromptStage.STAGING)
    assert resolved.source == PromptSource.FALLBACK
    assert resolved.fallback_reason == expected_reason
    assert resolved.stage == PromptStage.STAGING


def test_langfuse_registry_rejects_malformed_remote_template() -> None:
    """A remote prompt missing {{query}} or {{evidence}} is rejected in favor of local fallback."""
    mock_client = MagicMock()
    mock_client.get_prompt.return_value = _make_remote_chat_prompt(
        version=5,
        user_text="Broken template missing evidence placeholder: {{query}}",
    )

    with patch("src.adapters.ai_observability.prompt_registry.Langfuse", return_value=mock_client):
        adapter = LangfusePromptRegistryAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
        )

    resolved = adapter.resolve_prompt("rag-synthesis", PromptStage.PRODUCTION)
    assert resolved.source == PromptSource.FALLBACK
    assert resolved.fallback_reason == "invalid_template"
    assert resolved.user_template == DEFAULT_USER_TEMPLATE
