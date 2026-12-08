"""OpenTelemetry instrumentation and structured JSON logging emitter.

Emits:
1. Structured JSON logs on stdout with run_id correlation.
2. Distributed trace stage spans (ingestion.run, ingestion.manifest.validate, etc.).
3. Progress metrics for documents processed, rejected, and chunks created.
4. Guaranteed zero-loss flush and shutdown lifecycle.
"""

import importlib
import json
import logging
import re
import sys
import uuid
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, MetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

# Sanitization patterns to prevent credential leaks
SENSITIVE_PATTERNS = [
    (re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
    (
        re.compile(r"(password|secret|token|api_key)\s*[:=\s]\s*[^\s,]+", re.IGNORECASE),
        r"\1=[REDACTED]",
    ),
]


def mask_sensitive_data(message: str) -> str:
    """Mask credentials and authorization tokens from text payloads."""
    sanitized = message
    for pattern, replacement in SENSITIVE_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


class _DynamicStdoutHandler(logging.StreamHandler[Any]):
    """StreamHandler delegating dynamically to the active sys.stdout."""

    @property
    def stream(self) -> Any:
        return sys.stdout

    @stream.setter
    def stream(self, value: Any) -> None:
        pass


class JsonLogFormatter(logging.Formatter):
    """Newline-delimited JSON log formatter for batch and query stdout logging."""

    def __init__(self, run_id: str) -> None:
        super().__init__()
        self.run_id = run_id

    def format(self, record: logging.LogRecord) -> str:
        """Format the log record as a structured JSON string."""
        log_entry: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "run_id": self.run_id,
            "stage": getattr(record, "stage", "general"),
            "message": mask_sensitive_data(record.getMessage()),
        }

        # Include extra correlation, batch, and audit attributes when present
        for key in (
            "doc_count",
            "chunks_indexed",
            "archived_count",
            "active_count",
            "trace_id",
            "span_id",
            "request_id",
            "user_id",
            "groups",
            "behavior",
            "latency_ms",
            "status_code",
            "error_code",
        ):
            if hasattr(record, key):
                val = getattr(record, key)
                log_entry[key] = mask_sensitive_data(val) if isinstance(val, str) else val

        return json.dumps(log_entry)


def _build_otlp_processors(
    otlp_endpoint: str | None,
) -> tuple[SpanProcessor | None, MetricReader | None]:
    """Build optional OTLP gRPC span processor and metric reader when exporter packages exist."""
    if not otlp_endpoint:
        return None, None

    span_processor: SpanProcessor | None = None
    metric_reader: MetricReader | None = None

    try:
        trace_mod = importlib.import_module("opentelemetry.exporter.otlp.proto.grpc.trace_exporter")
    except ImportError:
        trace_mod = None

    if trace_mod is not None:
        try:
            span_exporter = trace_mod.OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True)
            span_processor = BatchSpanProcessor(span_exporter)
        except Exception as exc:
            sys.stderr.write(f"Warning: Failed to configure OTLP span exporter: {exc}\n")

    try:
        metric_mod = importlib.import_module(
            "opentelemetry.exporter.otlp.proto.grpc.metric_exporter"
        )
        export_mod = importlib.import_module("opentelemetry.sdk.metrics.export")
    except ImportError:
        metric_mod = None
        export_mod = None

    if metric_mod is not None and export_mod is not None:
        try:
            metric_exporter = metric_mod.OTLPMetricExporter(endpoint=otlp_endpoint, insecure=True)
            metric_reader = export_mod.PeriodicExportingMetricReader(metric_exporter)
        except Exception as exc:
            sys.stderr.write(f"Warning: Failed to configure OTLP metric exporter: {exc}\n")

    return span_processor, metric_reader


class TelemetryManager:
    """Manages OpenTelemetry tracing, metrics, and structured logging lifecycle.

    Attributes:
        run_id: Unique correlation identifier for the batch run or service instance.
        service_name: Name of the service emitted in trace and metric resources.
        otlp_endpoint: Configured OTLP collector endpoint URL, if any.
        is_shutdown: Flag indicating whether providers and exporters were flushed and shut down.
    """

    def __init__(
        self,
        service_name: str = "rag-ingestion",
        run_id: str | None = None,
        log_level: str = "INFO",
        otlp_endpoint: str | None = None,
    ) -> None:
        """Initialize telemetry providers, RED metrics, and logging configuration."""
        self.run_id = run_id or f"run-{uuid.uuid4().hex[:8]}"
        self.service_name = service_name
        self.otlp_endpoint: str | None = (
            otlp_endpoint.strip() if otlp_endpoint and otlp_endpoint.strip() else None
        )

        # Resource attributes
        self.resource = Resource.create(
            {
                "service.name": self.service_name,
                "service.version": "0.1.0",
                "run_id": self.run_id,
            }
        )

        otlp_span_processor, otlp_metric_reader = _build_otlp_processors(self.otlp_endpoint)

        # Tracing initialization
        self.tracer_provider = TracerProvider(resource=self.resource)
        if otlp_span_processor is not None:
            self.tracer_provider.add_span_processor(otlp_span_processor)
        self.tracer = self.tracer_provider.get_tracer(self.service_name)

        # Metrics initialization (in-memory reader ensures deterministic collection alongside OTLP)
        self.metric_reader = InMemoryMetricReader()
        metric_readers: list[MetricReader] = [self.metric_reader]
        if otlp_metric_reader is not None:
            metric_readers.append(otlp_metric_reader)
        self.meter_provider = MeterProvider(resource=self.resource, metric_readers=metric_readers)
        self.meter = self.meter_provider.get_meter(self.service_name)

        # Batch Ingestion Progress Counters
        self.docs_processed_counter = self.meter.create_counter(
            name="ingestion.documents.processed",
            description="Number of canonical documents successfully processed",
            unit="1",
        )
        self.docs_rejected_counter = self.meter.create_counter(
            name="ingestion.documents.rejected",
            description="Number of documents rejected or excluded from indexing",
            unit="1",
        )
        self.chunks_created_counter = self.meter.create_counter(
            name="ingestion.chunks.created",
            description="Number of governed chunks created and indexed",
            unit="1",
        )

        # Runtime API RED Metrics (Rate, Errors, Duration)
        self.query_requests_counter = self.meter.create_counter(
            name="api.query.requests",
            description="Total governed query requests processed",
            unit="1",
        )
        self.query_errors_counter = self.meter.create_counter(
            name="api.query.errors",
            description="Total failed governed query requests",
            unit="1",
        )
        self.query_duration_histogram = self.meter.create_histogram(
            name="api.query.duration_ms",
            description="Query execution latency in milliseconds",
            unit="ms",
        )

        # Structured logger setup
        self.logger = logging.getLogger(f"rag.{self.service_name}.{self.run_id}")
        self.logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))
        self.logger.propagate = False

        self._handler = _DynamicStdoutHandler()
        self._handler.setFormatter(JsonLogFormatter(run_id=self.run_id))
        self.logger.addHandler(self._handler)
        self.is_shutdown: bool = False

    def log(self, level: str, message: str, stage: str = "general", **kwargs: Any) -> None:
        """Emit a structured log message."""
        log_func = getattr(self.logger, level.lower(), self.logger.info)
        extra = {"stage": stage, **kwargs}
        log_func(message, extra=extra)

    def record_query_metrics(
        self,
        *,
        status_code: int,
        behavior: str | None,
        error_code: str | None,
        latency_ms: float,
    ) -> None:
        """Record API RED metrics (request rate, error count, and latency histogram)."""
        attrs: dict[str, str | int] = {"status_code": status_code}
        if behavior is not None:
            attrs["behavior"] = behavior
        if error_code is not None:
            attrs["error_code"] = error_code

        self.query_requests_counter.add(1, attrs)
        self.query_duration_histogram.record(latency_ms, attrs)
        if status_code >= 400:
            self.query_errors_counter.add(1, attrs)

    def log_audit(
        self,
        *,
        trace_id: str,
        span_id: str,
        request_id: str,
        latency_ms: float,
        user_id: str | None = None,
        groups: list[str] | None = None,
        behavior: str | None = None,
        status_code: int = 200,
        error_code: str | None = None,
        level: str = "INFO",
    ) -> None:
        """Emit a structured query audit record without PII or document body text."""
        audit_fields: dict[str, Any] = {
            "trace_id": trace_id,
            "span_id": span_id,
            "request_id": request_id,
            "status_code": status_code,
            "latency_ms": latency_ms,
        }
        if user_id is not None:
            audit_fields["user_id"] = user_id
        if groups is not None:
            audit_fields["groups"] = groups
        if behavior is not None:
            audit_fields["behavior"] = behavior
        if error_code is not None:
            audit_fields["error_code"] = error_code

        summary = (
            f"Query executed with behavior={behavior}"
            if behavior is not None
            else f"Query failed with error_code={error_code or status_code}"
        )
        self.log(level, summary, stage="query.audit", **audit_fields)

    def start_stage_span(self, stage_name: str) -> trace.Span:
        """Create and start a trace span for an ingestion pipeline stage."""
        span_name = (
            f"ingestion.{stage_name}" if not stage_name.startswith("ingestion.") else stage_name
        )
        span = self.tracer.start_span(span_name)
        span.set_attribute("run_id", self.run_id)
        span.set_attribute("stage", stage_name)
        return span

    def record_documents_processed(self, count: int = 1) -> None:
        """Increment processed documents counter."""
        self.docs_processed_counter.add(count, {"run_id": self.run_id})

    def record_documents_rejected(self, count: int = 1) -> None:
        """Increment rejected/excluded documents counter."""
        self.docs_rejected_counter.add(count, {"run_id": self.run_id})

    def record_chunks_created(self, count: int = 1) -> None:
        """Increment chunks created counter."""
        self.chunks_created_counter.add(count, {"run_id": self.run_id})

    def flush_and_shutdown(self) -> None:
        """Explicitly flush all exporters and shut down providers (zero telemetry loss)."""
        try:
            self.tracer_provider.force_flush()
            self.tracer_provider.shutdown()
        except Exception as exc:
            sys.stderr.write(f"Warning: Tracer flush error: {exc}\n")

        try:
            self.meter_provider.force_flush()
            self.meter_provider.shutdown()
        except Exception as exc:
            sys.stderr.write(f"Warning: Meter flush error: {exc}\n")

        try:
            self._handler.flush()
        except Exception as exc:
            sys.stderr.write(f"Warning: Log handler flush error: {exc}\n")

        self.is_shutdown = True
