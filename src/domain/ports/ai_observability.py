"""Abstract port for semantic AI query tracing."""

from abc import ABC, abstractmethod

from src.domain.ai_traces import SemanticQueryTrace


class AIObservabilityPort(ABC):
    """Abstract behavioral port for recording semantic AI traces."""

    @abstractmethod
    def record_query_trace(self, trace_payload: SemanticQueryTrace) -> None:
        """Scrub and enqueue a semantic trace without blocking the caller.

        Implementations must never raise transport or SDK failures to the caller
        and must scrub sensitive patterns before export.

        Args:
            trace_payload: Complete semantic record of one query execution.
        """
        raise NotImplementedError

    @abstractmethod
    def flush_and_shutdown(self) -> None:
        """Flush buffered traces within a bounded timeout and release resources."""
        raise NotImplementedError
