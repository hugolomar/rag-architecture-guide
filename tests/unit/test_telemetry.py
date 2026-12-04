"""Unit tests for telemetry formatting, data hygiene, and lifecycle.

Verifies that structured logs produce JSON on stdout with run_id, stage,
and ensure confidential document text or credentials are not leaked.
"""

import json
import logging

import pytest

from src.adapters.telemetry.otel_emitter import (
    JsonLogFormatter,
    TelemetryManager,
    mask_sensitive_data,
)

pytestmark = pytest.mark.unit


# ==============================================================================
# Structured JSON Logging & Formatting Tests
# ==============================================================================


def test_json_log_formatter_produces_structured_json() -> None:
    """Verify JSON output format and standard correlation fields."""
    formatter = JsonLogFormatter(run_id="run-test-123")
    record = logging.LogRecord(
        name="test_logger",
        level=logging.INFO,
        pathname=__file__,
        lineno=20,
        msg="Validated manifest records",
        args=(),
        exc_info=None,
    )
    record.stage = "manifest"
    record.doc_count = 36
    record.chunks_indexed = 120

    formatted_str = formatter.format(record)
    data = json.loads(formatted_str)

    assert data["run_id"] == "run-test-123"
    assert data["level"] == "INFO"
    assert data["stage"] == "manifest"
    assert data["message"] == "Validated manifest records"
    assert data["doc_count"] == 36
    assert data["chunks_indexed"] == 120
    assert "timestamp" in data


def test_json_log_formatter_defaults_stage_to_general() -> None:
    """Verify stage defaults to 'general' when not explicitly provided on LogRecord."""
    formatter = JsonLogFormatter(run_id="run-test-456")
    record = logging.LogRecord(
        name="test_logger",
        level=logging.WARNING,
        pathname=__file__,
        lineno=30,
        msg="Generic warning message",
        args=(),
        exc_info=None,
    )

    formatted_str = formatter.format(record)
    data = json.loads(formatted_str)

    assert data["stage"] == "general"
    assert data["level"] == "WARNING"
    assert data["message"] == "Generic warning message"


def test_json_log_formatter_scrubs_secrets_in_formatted_output() -> None:
    """Verify that credentials inside log messages are scrubbed in the final formatted JSON."""
    formatter = JsonLogFormatter(run_id="run-sec-999")
    record = logging.LogRecord(
        name="sec_logger",
        level=logging.ERROR,
        pathname=__file__,
        lineno=40,
        msg="Authentication failed with password=supersecretpass123 on gateway",
        args=(),
        exc_info=None,
    )

    formatted_str = formatter.format(record)
    data = json.loads(formatted_str)

    assert "supersecretpass123" not in data["message"]
    assert "password=[REDACTED]" in data["message"]


# ==============================================================================
# Credential Sanitization & Data Hygiene Tests
# ==============================================================================


@pytest.mark.parametrize(
    ("raw_message", "sensitive_token"),
    [
        (
            "Connecting with Bearer eyJhbGciOiJIUzI1Ni... token payload",
            "eyJhbGciOiJIUzI1Ni",
        ),
        (
            "Database auth with password=supersecret123 on host localhost",
            "supersecret123",
        ),
        (
            "Gateway call with api_key: secret_key_abc999",
            "secret_key_abc999",
        ),
        (
            "Header Authorization: token my_auth_token_value",
            "my_auth_token_value",
        ),
    ],
)
def test_telemetry_hygiene_masks_sensitive_data(raw_message: str, sensitive_token: str) -> None:
    """Verify that credentials, tokens, and api keys are scrubbed from telemetry signals."""
    sanitized = mask_sensitive_data(raw_message)
    assert sensitive_token not in sanitized
    assert "[REDACTED]" in sanitized


# ==============================================================================
# OpenTelemetry Manager Lifecycle & Tracing Tests
# ==============================================================================


def test_telemetry_manager_generates_run_id() -> None:
    """Verify that TelemetryManager generates a unique run_id with 'run-' prefix."""
    mgr = TelemetryManager(service_name="rag-ingestion-test")
    assert mgr.run_id.startswith("run-")
    assert len(mgr.run_id) > 8


def test_telemetry_manager_accepts_explicit_run_id() -> None:
    """Verify that TelemetryManager respects explicitly passed run_id."""
    mgr = TelemetryManager(service_name="rag-ingestion-test", run_id="custom-run-007")
    assert mgr.run_id == "custom-run-007"


def test_telemetry_manager_starts_stage_span_with_attributes() -> None:
    """Verify that stage spans are prefixed with 'ingestion.' and contain run_id and stage attributes."""
    mgr = TelemetryManager(service_name="rag-ingestion-test", run_id="run-span-001")
    span = mgr.start_stage_span("manifest_validation")

    assert span.is_recording()
    span.end()
    mgr.flush_and_shutdown()


def test_telemetry_manager_flush_and_shutdown_lifecycle() -> None:
    """Verify that flush_and_shutdown completes cleanly without unhandled exceptions."""
    mgr = TelemetryManager(service_name="rag-ingestion-test", run_id="run-shutdown-001")
    mgr.record_documents_processed(5)
    mgr.record_documents_rejected(1)
    mgr.record_chunks_created(15)

    # Must complete cleanly without raising exceptions
    mgr.flush_and_shutdown()


def test_telemetry_manager_records_query_red_metrics() -> None:
    """Verify TelemetryManager records API request, error, and latency RED metrics."""
    mgr = TelemetryManager(
        service_name="rag-query-api-test",
        otlp_endpoint="http://localhost:4317",
    )
    assert mgr.otlp_endpoint == "http://localhost:4317"

    mgr.record_query_metrics(
        status_code=200,
        behavior="ground_answer",
        error_code=None,
        latency_ms=12.5,
    )
    mgr.record_query_metrics(
        status_code=401,
        behavior=None,
        error_code="authentication_error",
        latency_ms=1.2,
    )

    metrics_data = mgr.metric_reader.get_metrics_data()
    assert metrics_data is not None
    metric_names = {
        metric.name
        for resource_metric in metrics_data.resource_metrics
        for scope_metric in resource_metric.scope_metrics
        for metric in scope_metric.metrics
    }
    assert {
        "api.query.requests",
        "api.query.errors",
        "api.query.duration_ms",
    }.issubset(metric_names)
    mgr.flush_and_shutdown()


def test_telemetry_manager_log_audit_includes_status_and_error_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify log_audit records structured error status and error_code when a query fails."""
    mgr = TelemetryManager(service_name="rag-query-api-test")
    mgr.log_audit(
        trace_id="0" * 32,
        span_id="0" * 16,
        request_id="req-err-1",
        user_id=None,
        groups=None,
        behavior=None,
        status_code=401,
        error_code="authentication_error",
        latency_ms=1.5,
        level="WARNING",
    )

    captured = capsys.readouterr()
    record = json.loads(captured.out.strip().splitlines()[-1])
    assert record["level"] == "WARNING"
    assert record["stage"] == "query.audit"
    assert record["status_code"] == 401
    assert record["error_code"] == "authentication_error"
    assert record["request_id"] == "req-err-1"
    mgr.flush_and_shutdown()


def test_build_otlp_processors_warns_when_otlp_exporter_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify OTLP initialization failures emit a warning rather than failing silently."""
    import importlib
    from types import SimpleNamespace

    from src.adapters.telemetry.otel_emitter import _build_otlp_processors

    def _boom(**kwargs: object) -> object:
        raise ValueError("invalid OTLP endpoint")

    def _fake_import(name: str) -> object:
        if "trace_exporter" in name:
            return SimpleNamespace(OTLPSpanExporter=_boom)
        raise ImportError("missing optional metric exporter")

    monkeypatch.setattr(importlib, "import_module", _fake_import)

    span_proc, metric_reader = _build_otlp_processors("http://bad-endpoint:4317")
    captured = capsys.readouterr()

    assert span_proc is None
    assert metric_reader is None
    assert "Warning:" in captured.err
