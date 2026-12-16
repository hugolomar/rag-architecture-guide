"""Unit tests for MockSemanticJudgeAdapter deterministic offline scoring."""

import pytest

from evals.adapters.mock_judge import MockSemanticJudgeAdapter
from evals.models import JudgeContextChunk, SemanticJudgeInput
from evals.ports import SemanticJudgePort
from src.domain.queries import Citation

pytestmark = pytest.mark.unit


# ==========================================
# Factory Helpers
# ==========================================


def _build_sample(
    *,
    test_id: str = "TC-MOCK-1",
    query: str = "Which awslogs option sets the CloudWatch region?",
    answer: str = "The awslogs-region option sets the CloudWatch region.",
    citations: tuple[Citation, ...] | None = None,
) -> SemanticJudgeInput:
    chunk = JudgeContextChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text="Use awslogs-region to set the CloudWatch region and awslogs-group for the log group.",
    )
    resolved_citations = (
        (Citation(doc_id="DOC-ENG-001", chunk_id="DOC-ENG-001#c0"),)
        if citations is None
        else citations
    )
    return SemanticJudgeInput(
        test_id=test_id,
        query=query,
        answer=answer,
        retrieved_contexts=(chunk,),
        citations=resolved_citations,
    )


# ==========================================
# Nominal Subtyping & Determinism
# ==========================================


def test_mock_judge_inherits_nominally_and_is_deterministic() -> None:
    """MockSemanticJudgeAdapter inherits from SemanticJudgePort and repeats identical scores."""
    adapter = MockSemanticJudgeAdapter()
    assert isinstance(adapter, SemanticJudgePort)

    sample = _build_sample()
    first = adapter.score_case(sample)
    second = adapter.score_case(sample)

    assert first.scores == second.scores
    assert first.estimated_cost_usd == 0.0
    assert 0.0 <= first.scores.faithfulness <= 1.0
    assert 0.0 <= first.scores.answer_relevance <= 1.0
    assert 0.0 <= first.scores.citation_consistency <= 1.0


def test_mock_judge_is_agnostic_to_test_id() -> None:
    """Changing test_id alone must never alter scores."""
    adapter = MockSemanticJudgeAdapter()
    res_a = adapter.score_case(_build_sample(test_id="TC-ALPHA"))
    res_b = adapter.score_case(_build_sample(test_id="TC-OMEGA"))
    assert res_a.scores == res_b.scores


# ==========================================
# Citation Consistency Guards
# ==========================================


def test_mock_judge_scores_zero_citation_consistency_when_citations_missing_or_unretrieved() -> (
    None
):
    """Empty citations or citations absent from retrieved_contexts score 0.0 consistency."""
    adapter = MockSemanticJudgeAdapter()
    no_cit = adapter.score_case(_build_sample(citations=()))
    assert no_cit.scores.citation_consistency == 0.0

    wrong_cit = adapter.score_case(
        _build_sample(citations=(Citation(doc_id="DOC-ENG-999", chunk_id="DOC-ENG-999#c0"),))
    )
    assert wrong_cit.scores.citation_consistency == 0.0
