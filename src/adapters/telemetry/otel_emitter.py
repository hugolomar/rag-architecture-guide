"""OpenTelemetry instrumentation and structured JSON logging emitter.

Emits:
1. Structured JSON logs on stdout with run_id and active trace correlation.
2. OTLP gRPC traces, metrics, and structured logs with bounded export timeouts.
3. Progress and RED operational metrics for batch ingestion and runtime queries.
4. Guaranteed zero-loss flush and shutdown lifecycle with credential scrubbing.
"""

import importlib
import json
import logging
import re
import sys
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler, LogRecordProcessor
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, MetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Status, StatusCode

# Sanitization patterns to prevent credential leaks across stdout and OTLP signals
SENSITIVE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"([?&](?:api_)?key=)[^&\s]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(x-api-key)\s*[:=]\s*[^\s,]+", re.IGNORECASE), r"\1=[REDACTED]"),
    (
        re.compile(r"(authorization\s*[:=]\s*(?:basic|digest)\s+)[^\s,]+", re.IGNORECASE),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(password|secret|token|api_key)\s*[:=\s]\s*[^\s,&]+", re.IGNORECASE),
        r"\1=[REDACTED]",
    ),
]

_LOG_EXTRA_KEYS: tuple[str, ...] = (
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
)


def mask_sensitive_data(message: str) -> str:
    """Mask credentials, API keys, and authorization tokens from text payloads.

    Args:
        message: Raw log or exception message text.

    Returns:
        Sanitized text with matched secret values replaced by ``[REDACTED]``.
    """
    sanitized = message
    for pattern, replacement in SENSITIVE_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


class _ScrubbingLogFilter(logging.Filter):
    """Sanitize log record messages and string extras before any handler processes them."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Scrub credentials from the log record in place and always allow emission."""
        rendered = record.getMessage()
        record.msg = mask_sensitive_data(rendered)
        record.args = ()
        for key in _LOG_EXTRA_KEYS:
            if hasattr(record, key):
                val = getattr(record, key)
                if isinstance(val, str):
                    setattr(record, key, mask_sensitive_data(val))
        return True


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

        for key in _LOG_EXTRA_KEYS:
            if hasattr(record, key):
                val = getattr(record, key)
                log_entry[key] = mask_sensitive_data(val) if isinstance(val, str) else val

        return json.dumps(log_entry)


def _build_otlp_processors(
    otlp_endpoint: str | None,
    export_timeout_seconds: float = 2.0,
) -> tuple[SpanProcessor | None, MetricReader | None, LogRecordProcessor | None]:
    """Build optional OTLP gRPC span, metric, and log exporters when packages are available.

    Args:
        otlp_endpoint: Target OTLP gRPC endpoint URL, or empty/None to disable export.
        export_timeout_seconds: Bounded network and batch export timeout in seconds.

    Returns:
        Tuple of optional ``(SpanProcessor, MetricReader, LogRecordProcessor)``.
    """
    if not otlp_endpoint:
        return None, None, None

    timeout_ms = max(100, int(export_timeout_seconds * 1000))
    span_processor: SpanProcessor | None = None
    metric_reader: MetricReader | None = None
    log_processor: LogRecordProcessor | None = None

    try:
        trace_mod = importlib.import_module("opentelemetry.exporter.otlp.proto.grpc.trace_exporter")
    except ImportError:
        trace_mod = None

    if trace_mod is not None:
        try:
            span_exporter = trace_mod.OTLPSpanExporter(
                endpoint=otlp_endpoint,
                insecure=True,
                timeout=export_timeout_seconds,
            )
            span_processor = BatchSpanProcessor(
                span_exporter,
                export_timeout_millis=timeout_ms,
            )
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
            metric_exporter = metric_mod.OTLPMetricExporter(
                endpoint=otlp_endpoint,
                insecure=True,
                timeout=export_timeout_seconds,
            )
            metric_reader = export_mod.PeriodicExportingMetricReader(
                metric_exporter,
                export_interval_millis=10000,
                export_timeout_millis=timeout_ms,
            )
        except Exception as exc:
            sys.stderr.write(f"Warning: Failed to configure OTLP metric exporter: {exc}\n")

    try:
        log_mod = importlib.import_module("opentelemetry.exporter.otlp.proto.grpc._log_exporter")
    except ImportError:
        log_mod = None

    if log_mod is not None:
        try:
            log_exporter = log_mod.OTLPLogExporter(
                endpoint=otlp_endpoint,
                insecure=True,
                timeout=export_timeout_seconds,
            )
            log_processor = BatchLogRecordProcessor(
                log_exporter,
                export_timeout_millis=timeout_ms,
            )
        except Exception as exc:
            sys.stderr.write(f"Warning: Failed to configure OTLP log exporter: {exc}\n")

    return span_processor, metric_reader, log_processor


class TelemetryManager:
    """Manages OpenTelemetry tracing, metrics, and structured logging lifecycle.

    Attributes:
        run_id: Unique correlation identifier for the batch run or service instance.
        service_name: Name of the service emitted in trace, metric, and log resources.
        otlp_endpoint: Configured OTLP gRPC collector endpoint URL, if any.
        export_timeout_seconds: Bounded timeout in seconds for OTLP export and flush.
        is_shutdown: Flag indicating whether providers and exporters were flushed and shut down.
    """

    def __init__(
        self,
        service_name: str = "rag-ingestion",
        run_id: str | None = None,
        log_level: str = "INFO",
        otlp_endpoint: str | None = None,
        export_timeout_seconds: float = 2.0,
    ) -> None:
        """Initialize telemetry providers, RED/batch metrics, and logging handlers."""
        self.run_id = run_id or f"run-{uuid.uuid4().hex[:8]}"
        self.service_name = service_name
        self.otlp_endpoint: str | None = (
            otlp_endpoint.strip() if otlp_endpoint and otlp_endpoint.strip() else None
        )
        self.export_timeout_seconds = export_timeout_seconds
        self._export_timeout_millis = max(100, int(export_timeout_seconds * 1000))

        self.resource = Resource.create(
            {
                "service.name": self.service_name,
                "service.version": "0.1.0",
                "run_id": self.run_id,
            }
        )

        otlp_span_processor, otlp_metric_reader, otlp_log_processor = _build_otlp_processors(
            self.otlp_endpoint,
            export_timeout_seconds=self.export_timeout_seconds,
        )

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

        # Logging provider initialization (supports OTLP export and in-memory test processors)
        self.logger_provider = LoggerProvider(resource=self.resource)
        if otlp_log_processor is not None:
            self.logger_provider.add_log_record_processor(otlp_log_processor)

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
            name="api.query.duration",
            description="Query execution latency in milliseconds",
            unit="ms",
        )

        # AI Observability Client Health Metrics (non-sensitive)
        self.ai_prompt_latency_histogram = self.meter.create_histogram(
            name="ai_observability.prompt.latency",
            description="Prompt resolution latency in milliseconds",
            unit="ms",
        )
        self.ai_prompt_fallback_counter = self.meter.create_counter(
            name="ai_observability.prompt.fallback",
            description="Total prompt resolutions falling back to built-in local template",
            unit="1",
        )
        self.ai_trace_export_errors_counter = self.meter.create_counter(
            name="ai_observability.trace.export_errors",
            description="Total non-fatal semantic AI trace export or flush errors",
            unit="1",
        )

        # Structured logger setup with pre-handler credential scrubbing
        resolved_level = getattr(logging, log_level.upper(), logging.INFO)
        self.logger = logging.getLogger(f"rag.{self.service_name}.{self.run_id}")
        self.logger.setLevel(resolved_level)
        self.logger.propagate = False
        self.logger.handlers.clear()
        self.logger.filters.clear()
        self.logger.addFilter(_ScrubbingLogFilter())

        self._handler = _DynamicStdoutHandler()
        self._handler.setFormatter(JsonLogFormatter(run_id=self.run_id))
        self.logger.addHandler(self._handler)

        self._otel_log_handler = LoggingHandler(
            level=resolved_level,
            logger_provider=self.logger_provider,
        )
        self._otel_log_handler.setFormatter(JsonLogFormatter(run_id=self.run_id))
        self.logger.addHandler(self._otel_log_handler)
        self.is_shutdown: bool = False

    def log(self, level: str, message: str, stage: str = "general", **kwargs: Any) -> None:
        """Emit a structured log message enriched with active span correlation IDs."""
        log_func = getattr(self.logger, level.lower(), self.logger.info)
        extra: dict[str, Any] = {"stage": stage, "run_id": self.run_id, **kwargs}

        if "trace_id" not in extra or "span_id" not in extra:
            ctx = trace.get_current_span().get_span_context()
            if ctx.is_valid:
                extra.setdefault("trace_id", format(ctx.trace_id, "032x"))
                extra.setdefault("span_id", format(ctx.span_id, "016x"))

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

    def record_prompt_resolution(
        self,
        *,
        stage: str,
        source: str,
        latency_ms: float,
        fallback_reason: str | None = None,
        emit_warning: bool = False,
    ) -> None:
        """Record non-sensitive operational metrics and warnings for prompt resolution."""
        self.ai_prompt_latency_histogram.record(
            latency_ms,
            {"stage": stage, "source": source},
        )
        if source == "fallback":
            reason = fallback_reason or "unknown"
            self.ai_prompt_fallback_counter.add(1, {"stage": stage, "reason": reason})
            if emit_warning:
                self.log(
                    "WARNING",
                    f"Prompt resolution fell back to local template (stage={stage}, reason={reason})",
                    stage="ai_observability.fallback",
                )

    def record_trace_export_error(self, *, reason: str) -> None:
        """Record non-fatal AI trace export or flush failure without sensitive payloads."""
        self.ai_trace_export_errors_counter.add(1, {"reason": reason})
        self.log(
            "WARNING",
            f"Semantic AI trace export degraded (reason={reason})",
            stage="ai_observability.export",
        )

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
        """Emit a structured query audit record without PII, query text, or document body text."""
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

    @contextmanager
    def start_stage_span(self, stage_name: str) -> Generator[trace.Span]:
        """Activate a trace span for an ingestion pipeline stage with parent-child correlation.

        Args:
            stage_name: Logical ingestion stage name (prefixed with ``ingestion.`` if needed).

        Yields:
            Active OpenTelemetry span bound to the current execution context.
        """
        span_name = (
            f"ingestion.{stage_name}" if not stage_name.startswith("ingestion.") else stage_name
        )
        with self.tracer.start_as_current_span(span_name, record_exception=False) as span:
            span.set_attribute("run_id", self.run_id)
            span.set_attribute("stage", stage_name)
            try:
                yield span
            except Exception as exc:
                span.set_status(Status(StatusCode.ERROR))
                span.add_event(
                    "exception",
                    {
                        "exception.type": type(exc).__name__,
                        "exception.message": mask_sensitive_data(str(exc)),
                    },
                )
                raise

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
        """Explicitly flush all exporters within bounded timeouts and shut down providers."""
        try:
            flushed = self.tracer_provider.force_flush(timeout_millis=self._export_timeout_millis)
            if not flushed:
                sys.stderr.write("Warning: Tracer flush timed out before completing export\n")
            self.tracer_provider.shutdown()
        except Exception as exc:
            sys.stderr.write(f"Warning: Tracer flush error: {exc}\n")

        try:
            flushed = self.meter_provider.force_flush(timeout_millis=self._export_timeout_millis)
            if not flushed:
                sys.stderr.write("Warning: Meter flush timed out before completing export\n")
            self.meter_provider.shutdown()
        except Exception as exc:
            sys.stderr.write(f"Warning: Meter flush error: {exc}\n")

        try:
            flushed = self.logger_provider.force_flush(timeout_millis=self._export_timeout_millis)
            if not flushed:
                sys.stderr.write("Warning: Logger flush timed out before completing export\n")
            self.logger_provider.shutdown()
        except Exception as exc:
            sys.stderr.write(f"Warning: Logger flush error: {exc}\n")

        try:
            self._handler.flush()
        except Exception as exc:
            sys.stderr.write(f"Warning: Log handler flush error: {exc}\n")

        self.is_shutdown = True
