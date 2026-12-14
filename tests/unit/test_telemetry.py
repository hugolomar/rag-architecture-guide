"""Unit tests for telemetry formatting, data hygiene, and lifecycle.

Verifies that structured logs produce JSON on stdout with run_id, stage,
and ensure confidential document text or credentials are not leaked.
"""

import json
import logging
from typing import Any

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
        (
            "Upstream URL https://generativelanguage.googleapis.com/v1?key=AIzaSySecretKey999&alt=json",
            "AIzaSySecretKey999",
        ),
        (
            "Upstream header x-api-key: gcp-secret-header-456 rejected",
            "gcp-secret-header-456",
        ),
        (
            "Header Authorization: Basic dXNlcjpwYXNz failed",
            "dXNlcjpwYXNz",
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
    """Verify stage spans share a single root trace_id, prefix with 'ingestion.', and correlate logs."""
    mgr = TelemetryManager(service_name="rag-ingestion-test", run_id="run-span-001")
    with mgr.start_stage_span("run") as root_span:
        assert root_span.is_recording()
        with mgr.start_stage_span("manifest_validation") as child_span:
            assert child_span.is_recording()
            assert child_span.get_span_context().trace_id == root_span.get_span_context().trace_id
            assert getattr(child_span, "name", "") == "ingestion.manifest_validation"
            attrs = getattr(child_span, "attributes", {})
            assert attrs["run_id"] == "run-span-001"
            assert attrs["stage"] == "manifest_validation"
    mgr.flush_and_shutdown()


def test_telemetry_manager_log_enriches_active_span_and_scrubs_otlp_payload(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify active span trace/span IDs attach to logs and secrets are scrubbed before OTLP export."""
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

    mgr = TelemetryManager(service_name="rag-ingestion-test", run_id="run-otlp-001")
    exporter = InMemoryLogRecordExporter()  # type: ignore[no-untyped-call]  # OTel SDK constructor lacks type annotations
    mgr.logger_provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))

    with mgr.start_stage_span("storage.upsert") as span:
        expected_trace_id = format(span.get_span_context().trace_id, "032x")
        expected_span_id = format(span.get_span_context().span_id, "016x")
        mgr.log(
            "ERROR",
            "Request failed for https://api.example.com?key=secret-url-key-777 with Bearer raw-tok-888",
            stage="storage",
        )

    captured = capsys.readouterr()
    stdout_record = json.loads(captured.out.strip().splitlines()[-1])
    assert stdout_record["trace_id"] == expected_trace_id
    assert stdout_record["span_id"] == expected_span_id
    assert "secret-url-key-777" not in stdout_record["message"]
    assert "raw-tok-888" not in stdout_record["message"]

    exported_logs = exporter.get_finished_logs()
    assert len(exported_logs) == 1
    otlp_body = str(exported_logs[0].log_record.body)
    assert expected_trace_id in otlp_body
    assert "secret-url-key-777" not in otlp_body
    assert "raw-tok-888" not in otlp_body
    assert "[REDACTED]" in otlp_body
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
    """Verify TelemetryManager records API request, error, and duration RED metric deltas."""
    mgr = TelemetryManager(
        service_name="rag-query-api-test",
        otlp_endpoint="",
    )
    assert mgr.otlp_endpoint is None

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
    metric_totals: dict[str, float] = {}
    for resource_metric in metrics_data.resource_metrics:
        for scope_metric in resource_metric.scope_metrics:
            for metric in scope_metric.metrics:
                total = 0.0
                for point in getattr(metric.data, "data_points", []):
                    total += float(getattr(point, "value", getattr(point, "count", 0.0)))
                metric_totals[metric.name] = total

    assert metric_totals["api.query.requests"] == 2.0
    assert metric_totals["api.query.errors"] == 1.0
    assert metric_totals["api.query.duration"] == 2.0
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

    span_proc, metric_reader, log_proc = _build_otlp_processors("http://bad-endpoint:4317")
    captured = capsys.readouterr()

    assert span_proc is None
    assert metric_reader is None
    assert log_proc is None
    assert "Warning:" in captured.err


def test_flush_and_shutdown_warns_when_provider_flush_times_out(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify bounded flush timeout emits non-fatal stderr warning without raising."""
    mgr = TelemetryManager(service_name="rag-timeout-test", export_timeout_seconds=0.5)
    monkeypatch.setattr(mgr.tracer_provider, "force_flush", lambda timeout_millis=0: False)
    monkeypatch.setattr(mgr.meter_provider, "force_flush", lambda timeout_millis=0: False)
    monkeypatch.setattr(mgr.logger_provider, "force_flush", lambda timeout_millis=0: False)

    mgr.flush_and_shutdown()
    captured = capsys.readouterr()

    assert mgr.is_shutdown is True
    assert "Warning: Tracer flush timed out" in captured.err
    assert "Warning: Meter flush timed out" in captured.err
    assert "Warning: Logger flush timed out" in captured.err


def test_start_stage_span_records_scrubbed_error_event_on_exception() -> None:
    """Verify start_stage_span sets ERROR status and scrubs secrets in exception events."""
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.trace import StatusCode

    mgr = TelemetryManager(service_name="rag-stage-err-test", run_id="run-err-001")
    exporter = InMemorySpanExporter()
    mgr.tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))

    with pytest.raises(RuntimeError, match="Qdrant failure"):
        with mgr.start_stage_span("storage.upsert"):
            raise RuntimeError("Qdrant failure with Bearer tok-stage-999 and ?key=stage-key-111")

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].status.status_code == StatusCode.ERROR
    assert len(spans[0].events) == 1
    msg = str((spans[0].events[0].attributes or {}).get("exception.message", ""))
    assert "tok-stage-999" not in msg
    assert "stage-key-111" not in msg
    assert "[REDACTED]" in msg
    mgr.flush_and_shutdown()


def test_telemetry_manager_records_ai_observability_health_metrics_and_logs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TelemetryManager exposes AI observability metrics and scrubbed non-sensitive logs."""
    mgr = TelemetryManager(service_name="rag-query-api", log_level="INFO")

    mgr.record_prompt_resolution(
        stage="production",
        source="fallback",
        latency_ms=1501.2,
        fallback_reason="timeout",
        emit_warning=True,
    )
    mgr.record_trace_export_error(reason="enqueue_error")

    metrics_data = mgr.metric_reader.get_metrics_data()
    metric_names: dict[str, list[Any]] = {}
    assert metrics_data is not None
    for rm in metrics_data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                metric_names[metric.name] = list(metric.data.data_points)

    assert "ai_observability.prompt.latency" in metric_names
    assert "ai_observability.prompt.fallback" in metric_names
    assert "ai_observability.trace.export_errors" in metric_names
    assert metric_names["ai_observability.prompt.fallback"][0].value == 1
    assert metric_names["ai_observability.trace.export_errors"][0].value == 1

    captured = capsys.readouterr().out
    assert "ai_observability.fallback" in captured
    assert "ai_observability.export" in captured
    mgr.flush_and_shutdown()
