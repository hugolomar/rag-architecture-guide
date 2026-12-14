"""Langfuse and no-op semantic AI observability adapters.

Isolates Langfuse behind AIObservabilityPort using a dedicated non-global
OpenTelemetry TracerProvider so AI-semantic observations never leak into the
operational telemetry pipeline.
"""

import contextlib
import threading
from typing import Any

from langfuse import Langfuse, propagate_attributes
from opentelemetry.sdk.trace import TracerProvider

from src.adapters.ai_observability.redaction import AITraceRedactor
from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.domain.ai_traces import SemanticQueryTrace
from src.domain.ports.ai_observability import AIObservabilityPort
from src.domain.queries import ModelCompletionStatus


class NoOpAIObservabilityAdapter(AIObservabilityPort):
    """Zero-network AI observability adapter used when tracing is disabled."""

    def record_query_trace(self, trace_payload: SemanticQueryTrace) -> None:
        """Accept a semantic trace and discard it without network I/O."""
        _ = trace_payload

    def flush_and_shutdown(self) -> None:
        """Release resources without network I/O."""
        return None


class LangfuseAIObservabilityAdapter(AIObservabilityPort):
    """Semantic AI tracing adapter backed by a dedicated Langfuse client."""

    def __init__(
        self,
        *,
        host: str,
        public_key: str,
        secret_key: str,
        flush_timeout_seconds: float = 3.0,
        mask_otel_spans: Any = None,
        redactor: AITraceRedactor | None = None,
        telemetry_manager: TelemetryManager | None = None,
    ) -> None:
        """Initialize the Langfuse tracing client with an isolated TracerProvider.

        Args:
            host: Base URL of the Langfuse server.
            public_key: Langfuse project public API key.
            secret_key: Langfuse project secret API key.
            flush_timeout_seconds: Maximum seconds to wait during shutdown flush.
            mask_otel_spans: Optional SDK span-masking hook for defense-in-depth.
            redactor: Optional pre-export redactor scrubbing secrets and emails.
            telemetry_manager: Optional operational telemetry manager for health metrics.
        """
        self.flush_timeout_seconds = flush_timeout_seconds
        self._redactor = redactor or AITraceRedactor()
        self._telemetry = telemetry_manager
        self.tracer_provider = TracerProvider()
        effective_mask = mask_otel_spans or self._redactor.build_mask_otel_spans_hook()
        self._client = Langfuse(
            host=host,
            public_key=public_key,
            secret_key=secret_key,
            tracer_provider=self.tracer_provider,
            debug=False,
            mask_otel_spans=effective_mask,
        )

    def record_query_trace(self, trace_payload: SemanticQueryTrace) -> None:
        """Record a correlated semantic trace non-blockingly in Langfuse.

        Args:
            trace_payload: Validated semantic trace for a single query execution.
        """
        try:
            trace_payload = self._redactor.scrub_trace(trace_payload)
            tags = [f"behavior:{trace_payload.behavior.value}"]
            if trace_payload.prompt_metadata is not None:
                tags.append(f"prompt_stage:{trace_payload.prompt_metadata.stage.value}")

            root_input: dict[str, Any] = {"query": trace_payload.query_text}
            if trace_payload.rewrite_artifact is not None:
                root_input["rewrite"] = trace_payload.rewrite_artifact.model_dump(mode="json")

            root_output: dict[str, Any] = {
                "answer": trace_payload.response_answer,
                "behavior": trace_payload.behavior.value,
                "cited_chunk_ids": list(trace_payload.cited_chunk_ids),
            }
            root_metadata: dict[str, Any] = {
                "request_id": trace_payload.request_id,
                "total_latency_ms": trace_payload.total_latency_ms,
                "audit_events": [e.model_dump(mode="json") for e in trace_payload.audit_events],
            }

            with propagate_attributes(
                user_id=trace_payload.user_id,
                tags=tags,
                trace_name="rag.query",
            ):
                with self._client.start_as_current_observation(
                    name="rag.query",
                    trace_context={"trace_id": trace_payload.trace_id},
                    input=root_input,
                    output=root_output,
                    metadata=root_metadata,
                ):
                    ret_obs = self._client.start_observation(
                        name="rag.retrieval",
                        as_type="retriever",
                        output={
                            "retrieved_chunks": [
                                chunk.model_dump(mode="json")
                                for chunk in trace_payload.retrieved_chunks
                            ]
                        },
                        metadata={"candidate_count": len(trace_payload.retrieved_chunks)},
                    )
                    ret_obs.end()

                    if (
                        trace_payload.model_invocation.completion_status
                        != ModelCompletionStatus.SKIPPED
                    ):
                        self._record_generation_observation(trace_payload)
        except Exception:
            if self._telemetry is not None:
                self._telemetry.record_trace_export_error(reason="enqueue_error")
            # Never allow AI observability failures to disrupt governed query execution
            return None

    def _record_generation_observation(self, trace_payload: SemanticQueryTrace) -> None:
        """Emit the child rag.generation observation for an invoked model gateway."""
        invocation = trace_payload.model_invocation
        usage_details: dict[str, int] | None = None
        if (
            invocation.input_tokens is not None
            or invocation.output_tokens is not None
            or invocation.total_tokens is not None
        ):
            usage_details = {}
            if invocation.input_tokens is not None:
                usage_details["input"] = invocation.input_tokens
            if invocation.output_tokens is not None:
                usage_details["output"] = invocation.output_tokens
            if invocation.total_tokens is not None:
                usage_details["total"] = invocation.total_tokens

        gen_input = [
            {"role": "system", "content": trace_payload.assembled_system_prompt or ""},
            {"role": "user", "content": trace_payload.assembled_user_prompt or ""},
        ]
        gen_metadata: dict[str, Any] = {
            "provider": invocation.provider,
            "completion_status": invocation.completion_status.value,
            "latency_ms": invocation.latency_ms,
        }
        if trace_payload.prompt_metadata is not None:
            gen_metadata.update(
                {
                    "prompt_name": trace_payload.prompt_metadata.name,
                    "prompt_version": trace_payload.prompt_metadata.version,
                    "prompt_stage": trace_payload.prompt_metadata.stage.value,
                    "prompt_source": trace_payload.prompt_metadata.source.value,
                }
            )

        gen_obs = self._client.start_observation(
            name="rag.generation",
            as_type="generation",
            model=invocation.model_id,
            input=gen_input,
            output=trace_payload.response_answer,
            usage_details=usage_details,
            metadata=gen_metadata,
        )
        gen_obs.end()

    def flush_and_shutdown(self) -> None:
        """Flush buffered observations and shut down the client within bounded time."""

        def _do_flush() -> None:
            with contextlib.suppress(Exception):
                self._client.flush()
            with contextlib.suppress(Exception):
                self._client.shutdown()

        worker = threading.Thread(target=_do_flush, daemon=True)
        worker.start()
        worker.join(timeout=self.flush_timeout_seconds)
