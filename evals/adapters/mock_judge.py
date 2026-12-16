"""Deterministic offline semantic judge adapter for dry-run evaluation."""

import re
import time

from evals.models import JudgeScoringResult, SemanticJudgeInput, SemanticMetricScores
from evals.ports import SemanticJudgePort

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


def _tokenize(text: str) -> set[str]:
    """Extract normalized lowercase alphanumeric tokens of length >= 2."""
    return set(_TOKEN_RE.findall(text.lower()))


def _clamp_unit(value: float) -> float:
    """Clamp a score into [0.0, 1.0] rounded to 4 decimal places."""
    return round(min(max(value, 0.0), 1.0), 4)


class MockSemanticJudgeAdapter(SemanticJudgePort):
    """Deterministic, zero-network semantic judge for offline dry-run pipelines.

    Computes repeatable [0.0, 1.0] scores strictly from lexical token overlap and
    citation membership over the supplied ``SemanticJudgeInput``, without reading
    ``test_id`` or performing network calls.
    """

    def score_case(self, sample: SemanticJudgeInput) -> JudgeScoringResult:
        """Compute deterministic offline semantic scores for a grounded answer.

        Args:
            sample: Validated query, answer, retrieved contexts, and citations.

        Returns:
            JudgeScoringResult with deterministic scores and zero estimated cost.
        """
        start = time.perf_counter()
        answer_tokens = _tokenize(sample.answer)
        query_tokens = _tokenize(sample.query)
        context_map = {chunk.chunk_id: chunk.text for chunk in sample.retrieved_contexts}
        all_context_tokens = _tokenize(" ".join(context_map.values()))

        if answer_tokens and all_context_tokens:
            faithfulness = _clamp_unit(len(answer_tokens & all_context_tokens) / len(answer_tokens))
        else:
            faithfulness = 0.0

        if query_tokens and answer_tokens:
            overlap = len(query_tokens & answer_tokens) / len(query_tokens)
            answer_relevance = _clamp_unit(0.5 + 0.5 * overlap)
        else:
            answer_relevance = 0.0

        if not sample.citations:
            citation_consistency = 0.0
        else:
            cited_texts = [
                context_map[c.chunk_id] for c in sample.citations if c.chunk_id in context_map
            ]
            if len(cited_texts) != len(sample.citations):
                citation_consistency = 0.0
            else:
                cited_tokens = _tokenize(" ".join(cited_texts))
                if answer_tokens and cited_tokens:
                    citation_consistency = _clamp_unit(
                        len(answer_tokens & cited_tokens) / len(answer_tokens)
                    )
                else:
                    citation_consistency = 0.0

        latency_ms = round((time.perf_counter() - start) * 1000, 3)
        return JudgeScoringResult(
            scores=SemanticMetricScores(
                faithfulness=faithfulness,
                answer_relevance=answer_relevance,
                citation_consistency=citation_consistency,
            ),
            latency_ms=latency_ms,
            estimated_cost_usd=0.0,
        )
