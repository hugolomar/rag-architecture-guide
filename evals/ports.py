"""Nominal behavioral port for Phase 2 semantic answer judging."""

from abc import ABC, abstractmethod

from evals.models import JudgeScoringResult, SemanticJudgeInput


class SemanticJudgePort(ABC):
    """Provider-agnostic behavioral contract for Phase 2 semantic answer judging."""

    @abstractmethod
    def score_case(self, sample: SemanticJudgeInput) -> JudgeScoringResult:
        """Score a grounded RAG answer for faithfulness, answer relevance, and citation consistency.

        Args:
            sample: Validated query, generated answer, authorized context chunks, and citations.

        Returns:
            JudgeScoringResult carrying normalized [0.0, 1.0] metric scores, latency_ms,
            and estimated_cost_usd.

        Raises:
            SemanticJudgeOperationalError: On judge timeout, rate limit, provider failure,
                or malformed/non-finite output.
        """
