"""Abstract port for evidence-grounded generative answering."""

from abc import ABC, abstractmethod

from src.domain.queries import GenerationResult, RetrievedChunk


class GenerationPort(ABC):
    """Abstract behavioral port for evidence-grounded generation."""

    @abstractmethod
    def generate(
        self,
        query: str,
        context: list[RetrievedChunk],
        user_id: str,
    ) -> GenerationResult:
        """Synthesize answer strictly from retrieved context and classify behavior.

        Must isolate evidence within protective delimiters to prevent prompt injection.

        Args:
            query: Natural language inquiry.
            context: List of authorized evidence chunks retrieved for the query.
            user_id: Verified caller identifier for audit correlation.

        Returns:
            GenerationResult containing answer text, governed behavior, and citations.
        """
        raise NotImplementedError
