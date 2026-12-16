"""Unit tests for RagasSemanticJudgeAdapter metric wiring, clamping, and error translation."""

import math
import os
from collections.abc import Sequence
from typing import Any

import pytest

from evals.adapters.ragas_judge import RagasSemanticJudgeAdapter
from evals.exceptions import SemanticJudgeOperationalError
from evals.models import JudgeContextChunk, SemanticErrorCategory, SemanticJudgeInput
from evals.ports import SemanticJudgePort
from src.domain.models import GovernedChunk, VectorizedChunk
from src.domain.ports.embeddings import EmbedderPort
from src.domain.queries import Citation

pytestmark = pytest.mark.unit


# ==========================================
# Test Doubles & Helpers
# ==========================================


class _StubEmbedder(EmbedderPort):
    """Minimal in-memory EmbedderPort for local RAGAS embedding bridge testing."""

    @property
    def dense_model_name(self) -> str:
        return "stub-dense"

    @property
    def sparse_model_name(self) -> str:
        return "stub-sparse"

    @property
    def dimension(self) -> int:
        return 2

    def embed_dense(self, texts: list[str]) -> list[list[float]]:
        return [[0.5, 0.5] for _ in texts]

    def embed_sparse(self, texts: list[str]) -> list[tuple[list[int], list[float]]]:
        return [([0], [1.0]) for _ in texts]

    def vectorize_chunks(self, chunks: Sequence[GovernedChunk]) -> list[VectorizedChunk]:
        _ = chunks
        return []


def _build_sample(*, citations: tuple[Citation, ...] | None = None) -> SemanticJudgeInput:
    chunk = JudgeContextChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text="awslogs-region sets the CloudWatch region.",
    )
    resolved = (
        (Citation(doc_id="DOC-ENG-001", chunk_id="DOC-ENG-001#c0"),)
        if citations is None
        else citations
    )
    return SemanticJudgeInput(
        test_id="TC-RAGAS-1",
        query="Which awslogs option sets the CloudWatch region?",
        answer="Use awslogs-region to set the CloudWatch region.",
        retrieved_contexts=(chunk,),
        citations=resolved,
    )


class _FakeAsyncMetric:
    def __init__(self, value: Any = 0.9, exc: Exception | None = None) -> None:
        self._value = value
        self._exc = exc

    async def ascore(self, **kwargs: Any) -> Any:
        _ = kwargs
        if self._exc is not None:
            raise self._exc
        return self._value


# ==========================================
# Nominal Subtyping, Normalization & Guards
# ==========================================


def test_ragas_adapter_inherits_nominally_and_does_not_mutate_environ() -> None:
    """Adapter inherits from SemanticJudgePort and never mutates os.environ."""
    before = dict(os.environ)
    adapter = RagasSemanticJudgeAdapter(
        judge_model_id="gemini/gemini-3.8-flash",
        embedder=_StubEmbedder(),
        api_key="test-secret-key",
        timeout_seconds=15.0,
        answer_relevancy_strictness=1,
    )
    assert isinstance(adapter, SemanticJudgePort)
    assert dict(os.environ) == before


def test_ragas_adapter_scores_and_normalizes_citation_rubric_and_clamps_relevancy() -> None:
    """Normalizes 1-5 citation rubric via (raw-1)/4 and clamps relevancy epsilon to [0, 1]."""
    adapter = RagasSemanticJudgeAdapter(
        judge_model_id="gemini/gemini-3.8-flash",
        embedder=_StubEmbedder(),
        faithfulness_metric=_FakeAsyncMetric(0.88),
        relevancy_metric=_FakeAsyncMetric(1.0002),
        citation_metric=_FakeAsyncMetric(4.0),
    )
    result = adapter.score_case(_build_sample())
    assert result.scores.faithfulness == 0.88
    assert result.scores.answer_relevance == 1.0
    assert result.scores.citation_consistency == 0.75


def test_ragas_adapter_returns_zero_citation_consistency_for_empty_or_unretrieved_citations() -> (
    None
):
    """Empty or unretrieved citations yield 0.0 without calling the citation rubric judge."""
    exploding_citation = _FakeAsyncMetric(exc=RuntimeError("should not be called"))
    adapter = RagasSemanticJudgeAdapter(
        judge_model_id="gemini/gemini-3.8-flash",
        embedder=_StubEmbedder(),
        faithfulness_metric=_FakeAsyncMetric(0.9),
        relevancy_metric=_FakeAsyncMetric(0.8),
        citation_metric=exploding_citation,
    )
    res_empty = adapter.score_case(_build_sample(citations=()))
    assert res_empty.scores.citation_consistency == 0.0

    res_missing = adapter.score_case(
        _build_sample(citations=(Citation(doc_id="DOC-ENG-999", chunk_id="DOC-ENG-999#c0"),))
    )
    assert res_missing.scores.citation_consistency == 0.0


# ==========================================
# NaN & Operational Error Translation
# ==========================================


@pytest.mark.parametrize("bad_val", [math.nan, math.inf, None])
def test_ragas_adapter_rejects_nan_inf_or_none_as_malformed_output(bad_val: Any) -> None:
    """Non-finite or None judge outputs raise MALFORMED_JUDGE_OUTPUT."""
    adapter = RagasSemanticJudgeAdapter(
        judge_model_id="gemini/gemini-3.8-flash",
        embedder=_StubEmbedder(),
        faithfulness_metric=_FakeAsyncMetric(bad_val),
        relevancy_metric=_FakeAsyncMetric(0.8),
        citation_metric=_FakeAsyncMetric(5.0),
    )
    with pytest.raises(SemanticJudgeOperationalError, match="(?i)non-finite|malformed") as exc_info:
        adapter.score_case(_build_sample())
    assert exc_info.value.category == SemanticErrorCategory.MALFORMED_JUDGE_OUTPUT


def test_ragas_adapter_translates_timeout_rate_limit_and_scrubs_secrets() -> None:
    """Timeout and rate-limit exceptions map to closed categories with scrubbed diagnostics."""
    timeout_adapter = RagasSemanticJudgeAdapter(
        judge_model_id="gemini/gemini-3.8-flash",
        embedder=_StubEmbedder(),
        faithfulness_metric=_FakeAsyncMetric(exc=TimeoutError("timeout")),
        relevancy_metric=_FakeAsyncMetric(0.8),
        citation_metric=_FakeAsyncMetric(5.0),
    )
    with pytest.raises(SemanticJudgeOperationalError, match="timed out") as exc_t:
        timeout_adapter.score_case(_build_sample())
    assert exc_t.value.category == SemanticErrorCategory.JUDGE_TIMEOUT

    rate_adapter = RagasSemanticJudgeAdapter(
        judge_model_id="gemini/gemini-3.8-flash",
        embedder=_StubEmbedder(),
        faithfulness_metric=_FakeAsyncMetric(
            exc=RuntimeError("429 RateLimitError Bearer sk-live-secret-9999")
        ),
        relevancy_metric=_FakeAsyncMetric(0.8),
        citation_metric=_FakeAsyncMetric(5.0),
    )
    with pytest.raises(SemanticJudgeOperationalError, match="rate limit") as exc_r:
        rate_adapter.score_case(_build_sample())
    assert exc_r.value.category == SemanticErrorCategory.JUDGE_RATE_LIMIT
    assert "sk-live-secret-9999" not in exc_r.value.diagnostic
