"""Pre-export redaction pipeline for semantic AI traces and OTel span attributes."""

import re
from typing import Any

from langfuse.types import MaskOtelSpansParams, MaskOtelSpansResult, OtelSpanPatch

from src.adapters.telemetry.otel_emitter import SENSITIVE_PATTERNS
from src.domain.ai_traces import SemanticQueryTrace

_EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def _parse_custom_patterns(custom_patterns_raw: str) -> list[re.Pattern[str]]:
    """Compile semicolon- or newline-delimited custom redaction regexes."""
    if not custom_patterns_raw or not custom_patterns_raw.strip():
        return []
    compiled: list[re.Pattern[str]] = []
    for raw_part in re.split(r"[;\n]+", custom_patterns_raw):
        pattern_text = raw_part.strip()
        if not pattern_text:
            continue
        try:
            compiled.append(re.compile(pattern_text))
        except re.error as exc:
            raise ValueError(f"Invalid custom redaction regex '{pattern_text}': {exc}") from exc
    return compiled


class AITraceRedactor:
    """Scrubs secrets, credentials, emails, and custom patterns from AI traces."""

    def __init__(self, custom_patterns_raw: str = "") -> None:
        """Initialize redactor with default secret/email rules and optional custom regexes.

        Args:
            custom_patterns_raw: Optional semicolon- or newline-separated regex patterns.

        Raises:
            ValueError: If any custom regex pattern fails compilation.
        """
        self._custom_patterns = _parse_custom_patterns(custom_patterns_raw)

    def scrub_text(self, text: str) -> str:
        """Scrub credentials, email addresses, and custom patterns from a string.

        Args:
            text: Raw text field destined for an AI trace.

        Returns:
            Redacted text safe for AI observability export.
        """
        cleaned = text
        for pattern, replacement in SENSITIVE_PATTERNS:
            cleaned = pattern.sub(replacement, cleaned)
        cleaned = _EMAIL_PATTERN.sub("[REDACTED_EMAIL]", cleaned)
        for custom_pattern in self._custom_patterns:
            cleaned = custom_pattern.sub("[REDACTED_CUSTOM]", cleaned)
        return cleaned

    def scrub_trace(self, trace_payload: SemanticQueryTrace) -> SemanticQueryTrace:
        """Return a scrubbed copy of a SemanticQueryTrace prior to export.

        Args:
            trace_payload: Validated semantic trace payload.

        Returns:
            New immutable SemanticQueryTrace with sensitive text fields redacted.
        """
        updates: dict[str, Any] = {
            "query_text": self.scrub_text(trace_payload.query_text),
            "response_answer": self.scrub_text(trace_payload.response_answer),
        }
        if trace_payload.rewrite_artifact is not None:
            updates["rewrite_artifact"] = trace_payload.rewrite_artifact.model_copy(
                update={
                    "original_query": self.scrub_text(
                        trace_payload.rewrite_artifact.original_query
                    ),
                    "rewritten_query": self.scrub_text(
                        trace_payload.rewrite_artifact.rewritten_query
                    ),
                }
            )
        if trace_payload.assembled_system_prompt is not None:
            updates["assembled_system_prompt"] = self.scrub_text(
                trace_payload.assembled_system_prompt
            )
        if trace_payload.assembled_user_prompt is not None:
            updates["assembled_user_prompt"] = self.scrub_text(trace_payload.assembled_user_prompt)

        return trace_payload.model_copy(update=updates)

    def build_mask_otel_spans_hook(self) -> Any:
        """Build a Langfuse SDK ``mask_otel_spans`` callback applying this redactor."""

        def _mask_otel_spans(*, params: MaskOtelSpansParams) -> MaskOtelSpansResult | None:
            patches: dict[Any, OtelSpanPatch] = {}
            for identifier, span in params.spans.items():
                replacements: dict[str, Any] = {}
                for key, value in span.attributes.items():
                    if isinstance(value, str):
                        masked = self.scrub_text(value)
                        if masked != value:
                            replacements[key] = masked
                if replacements:
                    patches[identifier] = OtelSpanPatch(set_attributes=replacements)
            return MaskOtelSpansResult(span_patches=patches)

        return _mask_otel_spans
