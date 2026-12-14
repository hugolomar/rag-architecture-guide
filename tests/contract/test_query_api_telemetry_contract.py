"""Telemetry contract tests for FastAPI /query.

Verifies trace propagation, structured audit logging hygiene, and RED metric
updates using TestClient plus deterministic in-memory orchestration doubles.
"""

import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from src.api.dependencies import get_orchestrator
from src.api.main import app
from src.domain.enums import (
    BehaviorEnum,
    Classification,
    Department,
    IdPGroup,
    LifecycleStatus,
)
from src.domain.ports.generation import GenerationPort
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.prompts import AssembledPrompt
from src.domain.queries import (
    CallerContext,
    GatewaySynthesisResult,
    ModelCompletionStatus,
    ModelInvocationMetadata,
    RetrievedChunk,
)
from src.orchestration.query_orchestrator import QueryOrchestrator

pytestmark = pytest.mark.contract


class DummyValidator(TokenValidatorPort):
    """Stub validator returning a valid employee caller."""

    def validate_token(self, token: str) -> CallerContext:
        _ = token
        return CallerContext(user_id="user-tel", groups={IdPGroup.ALL_EMPLOYEES})


class DummyRetriever(RetrievalPort):
    """Stub retriever returning a single governed chunk."""

    def retrieve(
        self,
        query: str,
        caller_groups: set[IdPGroup],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        _ = (query, caller_groups, top_k)
        return [
            RetrievedChunk(
                chunk_id="DOC-TEL-001#c0",
                doc_id="DOC-TEL-001",
                text="Telemetry sample.",
                score=0.9,
                allowed_groups=[IdPGroup.ALL_EMPLOYEES],
                status=LifecycleStatus.CURRENT,
                department=Department.ENGINEERING,
                classification=Classification.INTERNAL,
            )
        ]


class DummyGenerator(GenerationPort):
    """Stub generator returning a deterministic grounded answer."""

    def generate(
        self,
        prompt: AssembledPrompt,
        user_id: str,
    ) -> GatewaySynthesisResult:
        _ = user_id
        return GatewaySynthesisResult(
            answer="Telemetry test answer.",
            behavior=BehaviorEnum.GROUND_ANSWER,
            cited_chunk_ids=[prompt.context[0].chunk_id],
            invocation=ModelInvocationMetadata(
                provider="mock",
                model_id="mock",
                latency_ms=1.0,
                completion_status=ModelCompletionStatus.SUCCESS,
            ),
        )


def _build_orchestrator() -> QueryOrchestrator:
    """Construct a deterministic baseline orchestrator for API telemetry contract tests."""
    return QueryOrchestrator(
        token_validator=DummyValidator(),
        retriever=DummyRetriever(),
        generator=DummyGenerator(),
    )


@pytest.fixture
def telemetry_client() -> Iterator[TestClient]:
    """Fixture providing TestClient with deterministic dependency overrides."""
    app.dependency_overrides[get_orchestrator] = _build_orchestrator
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


def _metric_count(metric_name: str) -> float:
    """Return the aggregate count or counter value of a named in-memory OTEL metric."""
    manager = app.state.telemetry_manager
    metrics_data = manager.metric_reader.get_metrics_data()
    assert metrics_data is not None

    total = 0.0
    for resource_metric in metrics_data.resource_metrics:
        for scope_metric in resource_metric.scope_metrics:
            for metric in scope_metric.metrics:
                if metric.name != metric_name:
                    continue
                for point in getattr(metric.data, "data_points", []):
                    total += float(getattr(point, "value", getattr(point, "count", 0.0)))
    return total


# ==========================================
# TELEMETRY & AUDIT CONTRACT TESTS
# ==========================================


def test_query_returns_valid_trace_id_and_latency(
    telemetry_client: TestClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify successful queries emit trace identifiers, scrubbed audit logs, and duration deltas."""
    before_duration_count = _metric_count("api.query.duration")
    response = telemetry_client.post(
        "/query",
        headers={
            "Authorization": "Bearer secret-test-token-12345",
            "X-Request-ID": "req-audit-test-001",
        },
        json={"query": "Test query for telemetry"},
    )

    assert response.status_code == 200
    assert response.headers.get("X-Request-ID") == "req-audit-test-001"

    data = response.json()
    assert "trace_id" in data
    assert len(data["trace_id"]) == 32
    assert isinstance(data["latency_ms"], float)
    assert data["latency_ms"] >= 0.0

    captured = capsys.readouterr()
    log_lines = [line for line in captured.out.splitlines() if line.strip().startswith("{")]
    assert log_lines, "Expected structured JSON audit log on stdout"
    audit_record = json.loads(log_lines[-1])
    assert audit_record["trace_id"] == data["trace_id"]
    assert audit_record["request_id"] == "req-audit-test-001"
    assert audit_record["user_id"] == "user-tel"
    assert audit_record["groups"] == ["all-employees"]
    assert audit_record["behavior"] == "ground_answer"
    assert isinstance(audit_record["latency_ms"], float)
    assert len(audit_record["span_id"]) == 16

    assert "secret-test-token-12345" not in captured.out
    assert "Telemetry sample." not in captured.out
    assert "Test query for telemetry" not in captured.out
    assert _metric_count("api.query.duration") >= before_duration_count + 1.0


def test_query_error_path_emits_audit_log_and_increments_red_error_counter(
    telemetry_client: TestClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify failed queries emit scrubbed audit logs and increment error counters."""
    from src.domain.exceptions import AuthenticationError

    class ErrorValidator(TokenValidatorPort):
        def validate_token(self, token: str) -> CallerContext:
            _ = token
            raise AuthenticationError("Rejected token")

    app.dependency_overrides[get_orchestrator] = lambda: QueryOrchestrator(
        token_validator=ErrorValidator(),
        retriever=DummyRetriever(),
        generator=DummyGenerator(),
    )
    before_errors = _metric_count("api.query.errors")
    before_requests = _metric_count("api.query.requests")

    response = telemetry_client.post(
        "/query",
        headers={
            "Authorization": "Bearer secret-bad-token-999",
            "X-Request-ID": "req-audit-err-401",
        },
        json={"query": "Test error telemetry"},
    )

    assert response.status_code == 401
    captured = capsys.readouterr()
    log_lines = [line for line in captured.out.splitlines() if line.strip().startswith("{")]
    assert log_lines, "Expected structured JSON audit log on 401 failure"
    audit_record = json.loads(log_lines[-1])
    assert audit_record["status_code"] == 401
    assert audit_record["error_code"] == "authentication_error"
    assert audit_record["request_id"] == "req-audit-err-401"
    assert len(audit_record["trace_id"]) == 32
    assert len(audit_record["span_id"]) == 16
    assert "secret-bad-token-999" not in captured.out

    after_errors = _metric_count("api.query.errors")
    after_requests = _metric_count("api.query.requests")
    assert after_errors >= before_errors + 1.0
    assert after_requests >= before_requests + 1.0


def test_query_error_span_scrubs_credentials_from_exception_events(
    telemetry_client: TestClient,
) -> None:
    """Verify OTel exception events redact sensitive credentials."""
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from src.domain.exceptions import GenerationProviderError

    class LeakyErrorGenerator(GenerationPort):
        def generate(
            self,
            prompt: AssembledPrompt,
            user_id: str,
        ) -> GatewaySynthesisResult:
            _ = (prompt, user_id)
            raise GenerationProviderError(
                "Upstream failed with api_key=super-secret-gemini-key and Bearer tok12345"
            )

    exporter = InMemorySpanExporter()
    manager = app.state.telemetry_manager
    manager.tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))

    app.dependency_overrides[get_orchestrator] = lambda: QueryOrchestrator(
        token_validator=DummyValidator(),
        retriever=DummyRetriever(),
        generator=LeakyErrorGenerator(),
    )
    response = telemetry_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-token"},
        json={"query": "Test span exception scrubbing"},
    )

    assert response.status_code == 502
    spans = exporter.get_finished_spans()
    assert spans
    events = spans[-1].events
    assert len(events) == 1
    assert events[0].name == "exception"
    msg = str((events[0].attributes or {}).get("exception.message", ""))
    assert "super-secret-gemini-key" not in msg
    assert "tok12345" not in msg
    assert "[REDACTED]" in msg
