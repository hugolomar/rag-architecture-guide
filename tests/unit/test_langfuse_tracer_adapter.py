"""Unit tests for Langfuse and no-op AI observability adapters."""

import os
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from opentelemetry.sdk.trace import TracerProvider

from src.adapters.ai_observability.langfuse_tracer import (
    LangfuseAIObservabilityAdapter,
    NoOpAIObservabilityAdapter,
)
from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.domain.ai_traces import (
    AuditDecisionItem,
    RetrievedChunkTraceItem,
    SemanticQueryTrace,
)
from src.domain.enums import BehaviorEnum, Classification, Department, LifecycleStatus
from src.domain.ports.ai_observability import AIObservabilityPort
from src.domain.prompts import PromptAssemblyMetadata, PromptSource, PromptStage
from src.domain.queries import ModelCompletionStatus, ModelInvocationMetadata

pytestmark = pytest.mark.unit


def _build_trace(
    *,
    behavior: BehaviorEnum = BehaviorEnum.GROUND_ANSWER,
    completion_status: ModelCompletionStatus = ModelCompletionStatus.SUCCESS,
    with_prompt: bool = True,
) -> SemanticQueryTrace:
    prompt_meta = (
        PromptAssemblyMetadata(
            name="rag-synthesis",
            version=2,
            stage=PromptStage.PRODUCTION,
            source=PromptSource.REMOTE,
            evidence_chunk_count=1,
        )
        if with_prompt
        else None
    )
    return SemanticQueryTrace(
        trace_id="0123456789abcdef0123456789abcdef",
        request_id="req-abc-123",
        user_id="user-sub-001",
        query_text="What options configure awslogs?",
        retrieved_chunks=[
            RetrievedChunkTraceItem(
                doc_id="DOC-ENG-001",
                chunk_id="DOC-ENG-001#c0",
                rank=1,
                score=0.91,
                status=LifecycleStatus.CURRENT,
                department=Department.ENGINEERING,
                classification=Classification.INTERNAL,
            )
        ],
        audit_events=[
            AuditDecisionItem(
                stage="query.retrieval",
                reason="authorized_chunks_returned",
                doc_id="DOC-ENG-001",
            )
        ],
        prompt_metadata=prompt_meta,
        assembled_system_prompt="System prompt" if with_prompt else None,
        assembled_user_prompt=(
            '<evidence doc_id="DOC-ENG-001" chunk_id="DOC-ENG-001#c0">\n'
            "[CHUNK_TEXT_OMITTED]\n</evidence>"
            if with_prompt
            else None
        ),
        model_invocation=ModelInvocationMetadata(
            provider="gemini",
            model_id="gemini/gemini-3.8-flash",
            latency_ms=42.5,
            input_tokens=120,
            output_tokens=30,
            total_tokens=150,
            completion_status=completion_status,
        ),
        response_answer="Use awslogs-region.",
        cited_chunk_ids=["DOC-ENG-001#c0"] if behavior == BehaviorEnum.GROUND_ANSWER else [],
        behavior=behavior,
        total_latency_ms=55.0,
    )


# ==========================================
# PORT INHERITANCE & NO-OP ADAPTER
# ==========================================


def test_adapters_inherit_from_ai_observability_port() -> None:
    """Both Langfuse and no-op adapters nominally implement AIObservabilityPort."""
    noop = NoOpAIObservabilityAdapter()
    assert isinstance(noop, AIObservabilityPort)
    assert issubclass(LangfuseAIObservabilityAdapter, AIObservabilityPort)


def test_noop_adapter_handles_trace_and_shutdown_without_error() -> None:
    """No-op adapter accepts traces and shutdowns cleanly with zero network I/O."""
    noop = NoOpAIObservabilityAdapter()
    noop.record_query_trace(_build_trace())
    noop.flush_and_shutdown()


# ==========================================
# ISOLATION & EXPLICIT CONSTRUCTOR WIRING
# ==========================================


def test_langfuse_adapter_uses_isolated_tracer_provider_and_no_env_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Adapter creates an isolated TracerProvider and passes explicit credentials."""
    for var in ("LANGFUSE_HOST", "LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)

    telemetry = TelemetryManager(service_name="rag-test")
    captured_kwargs: dict[str, Any] = {}

    def _fake_langfuse(**kwargs: Any) -> MagicMock:
        captured_kwargs.update(kwargs)
        return MagicMock()

    with patch(
        "src.adapters.ai_observability.langfuse_tracer.Langfuse", side_effect=_fake_langfuse
    ):
        adapter = LangfuseAIObservabilityAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            flush_timeout_seconds=3.0,
        )

    assert captured_kwargs["host"] == "http://langfuse-web:3000"
    assert captured_kwargs["public_key"] == "pk-lf-test"
    assert captured_kwargs["secret_key"] == "sk-lf-test"
    assert captured_kwargs["debug"] is False
    assert isinstance(captured_kwargs["tracer_provider"], TracerProvider)
    assert captured_kwargs["tracer_provider"] is not telemetry.tracer_provider
    assert "LANGFUSE_PUBLIC_KEY" not in os.environ
    assert "LANGFUSE_SECRET_KEY" not in os.environ
    assert adapter.tracer_provider is captured_kwargs["tracer_provider"]


# ==========================================
# TRACE MAPPING, ERROR SWALLOWING & FLUSH
# ==========================================


def test_langfuse_adapter_records_root_retrieval_and_generation_observations() -> None:
    """Grounded trace creates rag.query root, rag.retrieval child, and rag.generation child."""
    mock_client = MagicMock()
    root_span = MagicMock()

    root_ctx = MagicMock()
    root_ctx.__enter__.return_value = root_span
    root_ctx.__exit__.return_value = False
    mock_client.start_as_current_observation.return_value = root_ctx

    ret_obs = MagicMock()
    gen_obs = MagicMock()
    mock_client.start_observation.side_effect = [ret_obs, gen_obs]

    with patch("src.adapters.ai_observability.langfuse_tracer.Langfuse", return_value=mock_client):
        adapter = LangfuseAIObservabilityAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
        )

    with patch("src.adapters.ai_observability.langfuse_tracer.propagate_attributes") as mock_prop:
        prop_ctx = MagicMock()
        prop_ctx.__enter__.return_value = None
        prop_ctx.__exit__.return_value = False
        mock_prop.return_value = prop_ctx

        adapter.record_query_trace(_build_trace())

    root_call = mock_client.start_as_current_observation.call_args.kwargs
    assert root_call["name"] == "rag.query"
    assert root_call["trace_context"] == {"trace_id": "0123456789abcdef0123456789abcdef"}

    prop_call = mock_prop.call_args.kwargs
    assert prop_call["user_id"] == "user-sub-001"
    assert "behavior:ground_answer" in prop_call["tags"]
    assert "prompt_stage:production" in prop_call["tags"]

    assert mock_client.start_observation.call_count == 2
    ret_kwargs = mock_client.start_observation.call_args_list[0].kwargs
    gen_kwargs = mock_client.start_observation.call_args_list[1].kwargs
    assert ret_kwargs["name"] == "rag.retrieval"
    assert gen_kwargs["name"] == "rag.generation"
    assert gen_kwargs["as_type"] == "generation"
    assert gen_kwargs["model"] == "gemini/gemini-3.8-flash"
    assert gen_kwargs["usage_details"] == {"input": 120, "output": 30, "total": 150}
    assert ret_obs.end.called
    assert gen_obs.end.called


def test_langfuse_adapter_skips_generation_observation_when_model_skipped() -> None:
    """Early deny_access or abstain traces omit the rag.generation child observation."""
    mock_client = MagicMock()
    root_ctx = MagicMock()
    root_ctx.__enter__.return_value = MagicMock()
    root_ctx.__exit__.return_value = False
    mock_client.start_as_current_observation.return_value = root_ctx

    ret_obs = MagicMock()
    mock_client.start_observation.return_value = ret_obs

    with patch("src.adapters.ai_observability.langfuse_tracer.Langfuse", return_value=mock_client):
        adapter = LangfuseAIObservabilityAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
        )

    with patch("src.adapters.ai_observability.langfuse_tracer.propagate_attributes") as mock_prop:
        prop_ctx = MagicMock()
        prop_ctx.__enter__.return_value = None
        prop_ctx.__exit__.return_value = False
        mock_prop.return_value = prop_ctx

        adapter.record_query_trace(
            _build_trace(
                behavior=BehaviorEnum.DENY_ACCESS,
                completion_status=ModelCompletionStatus.SKIPPED,
                with_prompt=False,
            )
        )

    assert mock_client.start_observation.call_count == 1
    assert mock_client.start_observation.call_args.kwargs["name"] == "rag.retrieval"


def test_langfuse_adapter_swallows_export_errors_and_bounds_flush() -> None:
    """SDK exceptions during trace recording or flush never propagate to callers."""
    mock_client = MagicMock()
    mock_client.start_as_current_observation.side_effect = RuntimeError("SDK boom")

    with patch("src.adapters.ai_observability.langfuse_tracer.Langfuse", return_value=mock_client):
        adapter = LangfuseAIObservabilityAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            flush_timeout_seconds=3.0,
        )

    adapter.record_query_trace(_build_trace())

    mock_client.flush.side_effect = RuntimeError("Flush error")
    adapter.flush_and_shutdown()
    assert mock_client.flush.called
    assert mock_client.shutdown.called


def test_langfuse_adapter_bounds_hanging_flush_by_timeout() -> None:
    """flush_and_shutdown returns promptly within flush_timeout_seconds if SDK flush hangs."""
    import time

    mock_client = MagicMock()
    mock_client.flush.side_effect = lambda: time.sleep(0.6)

    with patch("src.adapters.ai_observability.langfuse_tracer.Langfuse", return_value=mock_client):
        adapter = LangfuseAIObservabilityAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            flush_timeout_seconds=0.1,
        )

    start = time.perf_counter()
    adapter.flush_and_shutdown()
    elapsed = time.perf_counter() - start
    assert elapsed < 0.4


def test_langfuse_adapter_applies_redactor_before_export() -> None:
    """record_query_trace scrubs emails, Bearer tokens, and custom regexes before SDK calls."""
    from src.adapters.ai_observability.redaction import AITraceRedactor

    mock_client = MagicMock()
    root_ctx = MagicMock()
    root_ctx.__enter__.return_value = MagicMock()
    root_ctx.__exit__.return_value = False
    mock_client.start_as_current_observation.return_value = root_ctx
    mock_client.start_observation.return_value = MagicMock()

    with patch("src.adapters.ai_observability.langfuse_tracer.Langfuse", return_value=mock_client):
        adapter = LangfuseAIObservabilityAdapter(
            host="http://langfuse-web:3000",
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            redactor=AITraceRedactor(custom_patterns_raw=r"PROJ-\d+"),
        )

    dirty_trace = _build_trace().model_copy(
        update={
            "query_text": "Ask alice@example.com with Bearer tok999 for PROJ-42",
            "response_answer": "Contact alice@example.com about PROJ-42",
        }
    )

    with patch("src.adapters.ai_observability.langfuse_tracer.propagate_attributes") as mock_prop:
        prop_ctx = MagicMock()
        prop_ctx.__enter__.return_value = None
        prop_ctx.__exit__.return_value = False
        mock_prop.return_value = prop_ctx

        adapter.record_query_trace(dirty_trace)

    root_kwargs = mock_client.start_as_current_observation.call_args.kwargs
    exported_query = root_kwargs["input"]["query"]
    exported_answer = root_kwargs["output"]["answer"]
    assert "alice@example.com" not in exported_query
    assert "tok999" not in exported_query
    assert "PROJ-42" not in exported_query
    assert "[REDACTED_EMAIL]" in exported_query
    assert "Bearer [REDACTED]" in exported_query
    assert "[REDACTED_CUSTOM]" in exported_query
    assert "alice@example.com" not in exported_answer
    assert "PROJ-42" not in exported_answer
