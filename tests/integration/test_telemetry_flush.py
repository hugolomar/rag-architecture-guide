"""Integration tests for real OTLP gRPC wire export and flush lifecycle.

Verifies that traces, operational metrics, and scrubbed structured logs are
delivered over real localhost gRPC sockets upon flush_and_shutdown(), and that
collector outages complete within bounded timeouts without raising.
"""

import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import grpc
import pytest
from opentelemetry.proto.collector.logs.v1 import logs_service_pb2, logs_service_pb2_grpc
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2, metrics_service_pb2_grpc
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc

from src.adapters.telemetry.otel_emitter import TelemetryManager

pytestmark = pytest.mark.integration


# ==========================================
# REAL IN-PROCESS OTLP GRPC TEST RECEIVER
# ==========================================


class _TraceCollectorServicer(trace_service_pb2_grpc.TraceServiceServicer):
    """Real gRPC servicer capturing incoming OTLP ExportTraceServiceRequest protobufs."""

    def __init__(self) -> None:
        self.requests: list[Any] = []

    def Export(self, request: Any, context: Any) -> Any:
        _ = context
        self.requests.append(request)
        return trace_service_pb2.ExportTraceServiceResponse()


class _MetricsCollectorServicer(metrics_service_pb2_grpc.MetricsServiceServicer):
    """Real gRPC servicer capturing incoming OTLP ExportMetricsServiceRequest protobufs."""

    def __init__(self) -> None:
        self.requests: list[Any] = []

    def Export(self, request: Any, context: Any) -> Any:
        _ = context
        self.requests.append(request)
        return metrics_service_pb2.ExportMetricsServiceResponse()


class _LogsCollectorServicer(logs_service_pb2_grpc.LogsServiceServicer):
    """Real gRPC servicer capturing incoming OTLP ExportLogsServiceRequest protobufs."""

    def __init__(self) -> None:
        self.requests: list[Any] = []

    def Export(self, request: Any, context: Any) -> Any:
        _ = context
        self.requests.append(request)
        return logs_service_pb2.ExportLogsServiceResponse()


def _find_unused_localhost_port() -> int:
    """Reserve and release an unused ephemeral TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# ==========================================
# OTLP WIRE DELIVERY & FLUSH LIFECYCLE TESTS
# ==========================================


def test_telemetry_stage_spans_metrics_and_flush(capsys: pytest.CaptureFixture[str]) -> None:
    """Verify trace span attributes, structured log JSON output, and provider shutdown."""
    mgr = TelemetryManager(service_name="test-ingestion-flush")

    with mgr.start_stage_span("manifest.validate") as span:
        assert span.is_recording()
        span.set_attribute("doc_count", 36)

    assert not span.is_recording()
    assert getattr(span, "name", "") == "ingestion.manifest.validate"
    assert getattr(span, "end_time", None) is not None
    span_attrs = getattr(span, "attributes", {})
    assert span_attrs["run_id"] == mgr.run_id
    assert span_attrs["stage"] == "manifest.validate"
    assert span_attrs["doc_count"] == 36

    mgr.log(
        "INFO",
        "Batch manifest validated successfully",
        stage="manifest.validate",
        doc_count=36,
    )
    captured = capsys.readouterr()
    assert captured.out, "Expected structured JSON log on stdout"
    log_data = json.loads(captured.out.strip().splitlines()[-1])
    assert log_data["run_id"] == mgr.run_id
    assert log_data["level"] == "INFO"
    assert log_data["stage"] == "manifest.validate"
    assert log_data["doc_count"] == 36
    assert "Batch manifest validated successfully" in log_data["message"]

    mgr.record_documents_processed(35)
    mgr.record_documents_rejected(1)
    mgr.record_chunks_created(312)

    mgr.flush_and_shutdown()
    assert mgr.is_shutdown is True
    assert mgr.tracer_provider._atexit_handler is None
    assert getattr(mgr.meter_provider, "_shutdown", False) is True

    # Calling shutdown again must be idempotent
    mgr.flush_and_shutdown()


def test_otlp_grpc_export_delivers_traces_metrics_and_scrubbed_logs_on_flush() -> None:
    """Verify real OTLP gRPC export delivers correlated spans, metrics, and scrubbed logs."""
    trace_servicer = _TraceCollectorServicer()
    metrics_servicer = _MetricsCollectorServicer()
    logs_servicer = _LogsCollectorServicer()

    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    trace_service_pb2_grpc.add_TraceServiceServicer_to_server(trace_servicer, server)  # type: ignore[no-untyped-call]  # generated protobuf stub
    metrics_service_pb2_grpc.add_MetricsServiceServicer_to_server(metrics_servicer, server)  # type: ignore[no-untyped-call]  # generated protobuf stub
    logs_service_pb2_grpc.add_LogsServiceServicer_to_server(logs_servicer, server)  # type: ignore[no-untyped-call]  # generated protobuf stub
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()

    try:
        mgr = TelemetryManager(
            service_name="rag-integration-wire",
            otlp_endpoint=f"http://127.0.0.1:{port}",
            export_timeout_seconds=2.0,
        )

        with mgr.start_stage_span("run") as root_span:
            root_trace_hex = format(root_span.get_span_context().trace_id, "032x")
            with mgr.start_stage_span("storage.upsert"):
                mgr.log(
                    "ERROR",
                    "Upstream call failed with Bearer wire-secret-token-999 and ?key=wire-key-111",
                    stage="storage",
                )

        mgr.record_documents_processed(12)
        mgr.record_chunks_created(48)
        mgr.record_query_metrics(
            status_code=200,
            behavior="ground_answer",
            error_code=None,
            latency_ms=42.5,
        )

        mgr.flush_and_shutdown()
    finally:
        server.stop(grace=1.0)

    # 1. Verify trace spans arrived over gRPC sharing the same root trace_id
    received_spans = [
        span
        for req in trace_servicer.requests
        for rs in req.resource_spans
        for ss in rs.scope_spans
        for span in ss.spans
    ]
    span_names = {span.name for span in received_spans}
    assert {"ingestion.run", "ingestion.storage.upsert"}.issubset(span_names)
    for span in received_spans:
        assert span.trace_id.hex() == root_trace_hex

    # 2. Verify operational metrics arrived over gRPC with expected instrument names and deltas
    received_metrics_by_name: dict[str, list[Any]] = {}
    for req in metrics_servicer.requests:
        for rm in req.resource_metrics:
            for sm in rm.scope_metrics:
                for metric in sm.metrics:
                    received_metrics_by_name.setdefault(metric.name, []).append(metric)

    assert {
        "ingestion.documents.processed",
        "ingestion.chunks.created",
        "api.query.requests",
        "api.query.duration",
    }.issubset(received_metrics_by_name.keys())

    # Cumulative temporality emits on both force_flush() and shutdown(); inspect the final snapshot.
    docs_val = max(
        dp.as_int
        for m in received_metrics_by_name["ingestion.documents.processed"]
        for dp in m.sum.data_points
    )
    chunks_val = max(
        dp.as_int
        for m in received_metrics_by_name["ingestion.chunks.created"]
        for dp in m.sum.data_points
    )
    requests_val = max(
        dp.as_int
        for m in received_metrics_by_name["api.query.requests"]
        for dp in m.sum.data_points
    )
    duration_count = max(
        dp.count
        for m in received_metrics_by_name["api.query.duration"]
        for dp in m.histogram.data_points
    )
    duration_sum = max(
        dp.sum
        for m in received_metrics_by_name["api.query.duration"]
        for dp in m.histogram.data_points
    )
    assert docs_val == 12
    assert chunks_val == 48
    assert requests_val == 1
    assert duration_count == 1
    assert duration_sum == pytest.approx(42.5)

    # 3. Verify scrubbed structured log arrived over gRPC with correlated trace_id
    received_logs = [
        rec
        for req in logs_servicer.requests
        for rl in req.resource_logs
        for sl in rl.scope_logs
        for rec in sl.log_records
    ]
    assert received_logs, "Expected at least one OTLP log record over gRPC"
    bodies = [rec.body.string_value for rec in received_logs]
    combined = "\n".join(bodies)
    assert root_trace_hex in combined
    assert "wire-secret-token-999" not in combined
    assert "wire-key-111" not in combined
    assert "[REDACTED]" in combined


def test_otlp_unreachable_collector_flushes_within_bounded_timeout_without_raising(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify flushing against a closed local port degrades gracefully within bounded timeout."""
    closed_port = _find_unused_localhost_port()
    mgr = TelemetryManager(
        service_name="rag-resilience-test",
        otlp_endpoint=f"http://127.0.0.1:{closed_port}",
        export_timeout_seconds=0.5,
    )

    with mgr.start_stage_span("run"):
        mgr.log("INFO", "Collector offline resilience check", stage="init")
    mgr.record_documents_processed(1)

    started = time.monotonic()
    mgr.flush_and_shutdown()
    elapsed = time.monotonic() - started
    _ = capsys.readouterr()

    assert mgr.is_shutdown is True
    assert elapsed < 5.0, f"Expected bounded flush under 5.0s, took {elapsed:.2f}s"
