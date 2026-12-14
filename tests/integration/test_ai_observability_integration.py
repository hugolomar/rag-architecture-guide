"""Integration tests for end-to-end AI observability, redaction, fallback, and plane isolation."""

import gzip
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.adapters.ai_observability.langfuse_tracer import LangfuseAIObservabilityAdapter
from src.adapters.ai_observability.prompt_registry import LangfusePromptRegistryAdapter
from src.adapters.ai_observability.redaction import AITraceRedactor
from src.adapters.generation.mock_adapter import MockGenerationAdapter
from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.api.dependencies import (
    get_ai_observer,
    get_orchestrator,
    get_prompt_registry,
    get_telemetry_manager,
)
from src.api.main import app
from src.domain.enums import Classification, Department, IdPGroup, LifecycleStatus
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.prompts import PromptStage
from src.domain.queries import CallerContext, RetrievedChunk
from src.orchestration.query_orchestrator import QueryOrchestrator

pytestmark = pytest.mark.integration


class _StubValidator(TokenValidatorPort):
    def validate_token(self, token: str) -> CallerContext:
        _ = token
        return CallerContext(user_id="user-int-001", groups={IdPGroup.ENGINEERING_CORE})


class _StubRetriever(RetrievalPort):
    def retrieve(
        self,
        query: str,
        caller_groups: set[IdPGroup],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        _ = (query, caller_groups, top_k)
        return [
            RetrievedChunk(
                chunk_id="DOC-ENG-001#c0",
                doc_id="DOC-ENG-001",
                text="CONFIDENTIAL_BODY: awslogs-region sets the CloudWatch region.",
                score=0.95,
                allowed_groups=[IdPGroup.ENGINEERING_CORE],
                status=LifecycleStatus.CURRENT,
                department=Department.ENGINEERING,
                classification=Classification.INTERNAL,
            )
        ]


def _start_mock_langfuse_server(
    *,
    prompt_versions: dict[str, int],
    delay_seconds: float = 0.0,
) -> tuple[ThreadingHTTPServer, list[dict[str, Any]]]:
    captured_requests: list[dict[str, Any]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            _ = (format, args)

        def do_GET(self) -> None:
            if delay_seconds > 0:
                time.sleep(delay_seconds)
            if self.path.startswith("/api/public/v2/prompts/"):
                stage = "staging" if "label=staging" in self.path else "production"
                version = prompt_versions.get(stage, 1)
                body = json.dumps(
                    {
                        "name": "rag-synthesis",
                        "version": version,
                        "type": "chat",
                        "labels": [stage],
                        "tags": [],
                        "config": {},
                        "prompt": [
                            {"role": "system", "content": f"System v{version}"},
                            {"role": "user", "content": "Q: {{query}}\nE: {{evidence}}"},
                        ],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            if self.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
            captured_requests.append({"path": self.path, "body": raw})
            resp = json.dumps({"successes": [], "errors": []}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, captured_requests


def test_end_to_end_ai_trace_redaction_and_operational_isolation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """FastAPI /query exports redacted AI traces to Langfuse with zero leaks to OTel."""
    server, captured = _start_mock_langfuse_server(prompt_versions={"production": 2})
    base_url = f"http://127.0.0.1:{server.server_address[1]}"

    telemetry = TelemetryManager(
        service_name="rag-int-test",
        log_level="INFO",
        otlp_endpoint=None,
        export_timeout_seconds=1.0,
    )
    span_exporter = InMemorySpanExporter()
    telemetry.tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))

    redactor = AITraceRedactor(custom_patterns_raw=r"SECRET-\d+")
    registry = LangfusePromptRegistryAdapter(
        host=base_url,
        public_key="pk-lf-int-timeout",
        secret_key="sk-lf-int-timeout",
        fetch_timeout_seconds=1.5,
        cache_ttl_seconds=60.0,
        telemetry_manager=telemetry,
    )
    observer = LangfuseAIObservabilityAdapter(
        host=base_url,
        public_key="pk-lf-int",
        secret_key="sk-lf-int",
        flush_timeout_seconds=2.0,
        redactor=redactor,
        telemetry_manager=telemetry,
    )
    orchestrator = QueryOrchestrator(
        token_validator=_StubValidator(),
        retriever=_StubRetriever(),
        generator=MockGenerationAdapter(),
        tracer=telemetry.tracer,
        ai_observer=observer,
        prompt_registry=registry,
        prompt_name="rag-synthesis",
        prompt_stage=PromptStage.PRODUCTION,
    )

    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    app.dependency_overrides[get_ai_observer] = lambda: observer
    app.dependency_overrides[get_prompt_registry] = lambda: registry
    app.dependency_overrides[get_telemetry_manager] = lambda: telemetry
    try:
        client = TestClient(app)
        resp = client.post(
            "/query",
            headers={"Authorization": "Bearer super-secret-jwt-token"},
            json={"query": "awslogs for alice@example.com SECRET-42", "top_k": 3},
        )
        assert resp.status_code == 200
        observer.flush_and_shutdown()
    finally:
        app.dependency_overrides.clear()
        telemetry.flush_and_shutdown()
        server.shutdown()

    stdout_logs = capsys.readouterr().out
    assert "alice@example.com" not in stdout_logs
    assert "SECRET-42" not in stdout_logs
    assert "CONFIDENTIAL_BODY" not in stdout_logs
    assert "super-secret-jwt-token" not in stdout_logs

    otel_spans = span_exporter.get_finished_spans()
    span_names = {s.name for s in otel_spans}
    assert "query.prompt_resolution" in span_names
    for span in otel_spans:
        attrs_str = str(span.attributes or {})
        assert "alice@example.com" not in attrs_str
        assert "CONFIDENTIAL_BODY" not in attrs_str
        assert "SECRET-42" not in attrs_str

    assert len(captured) >= 1
    combined_exported = b"".join(item["body"] for item in captured).decode("utf-8", errors="ignore")
    # Positive markers prove the decompressed OTLP payload is genuinely inspectable
    assert "rag.query" in combined_exported
    assert "[CHUNK_TEXT_OMITTED]" in combined_exported
    assert "[REDACTED_EMAIL]" in combined_exported
    assert "[REDACTED_CUSTOM]" in combined_exported
    # Negative markers confirm zero secret, email, or chunk-body leakage
    assert "CONFIDENTIAL_BODY" not in combined_exported
    assert "alice@example.com" not in combined_exported
    assert "SECRET-42" not in combined_exported
    assert "super-secret-jwt-token" not in combined_exported


def test_end_to_end_prompt_timeout_fallback_stays_under_budget() -> None:
    """Slow Langfuse server triggers <1.5s fallback while /query returns 200 within budget."""
    server, _ = _start_mock_langfuse_server(prompt_versions={"production": 1}, delay_seconds=2.5)
    base_url = f"http://127.0.0.1:{server.server_address[1]}"

    registry = LangfusePromptRegistryAdapter(
        host=base_url,
        public_key="pk-lf-int-timeout",
        secret_key="sk-lf-int-timeout",
        fetch_timeout_seconds=0.5,
        cache_ttl_seconds=60.0,
    )
    orchestrator = QueryOrchestrator(
        token_validator=_StubValidator(),
        retriever=_StubRetriever(),
        generator=MockGenerationAdapter(),
        prompt_registry=registry,
        prompt_name="rag-synthesis",
        prompt_stage=PromptStage.PRODUCTION,
    )

    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    try:
        client = TestClient(app)
        start = time.perf_counter()
        resp = client.post(
            "/query",
            headers={"Authorization": "Bearer valid-token"},
            json={"query": "awslogs region", "top_k": 3},
        )
        elapsed = time.perf_counter() - start
        assert resp.status_code == 200
        assert elapsed < 2.0
    finally:
        app.dependency_overrides.clear()
        server.shutdown()


def test_end_to_end_stage_switch_and_ttl_rollback() -> None:
    """Switching stage and expiring TTL resolves updated prompt version without redeploy."""
    versions = {"staging": 3, "production": 1}
    now = [1000.0]
    server, _ = _start_mock_langfuse_server(prompt_versions=versions)
    base_url = f"http://127.0.0.1:{server.server_address[1]}"

    try:
        registry = LangfusePromptRegistryAdapter(
            host=base_url,
            public_key="pk-lf-int-rollback",
            secret_key="sk-lf-int-rollback",
            fetch_timeout_seconds=1.5,
            cache_ttl_seconds=60.0,
            clock=lambda: now[0],
        )
        staging_v3 = registry.resolve_prompt("rag-synthesis", PromptStage.STAGING)
        assert staging_v3.version == 3

        # Rollback staging label on server and advance clock past 60s TTL
        versions["staging"] = 1
        now[0] = 1065.0
        rolled_back = registry.resolve_prompt("rag-synthesis", PromptStage.STAGING)
        assert rolled_back.version == 1
    finally:
        server.shutdown()
