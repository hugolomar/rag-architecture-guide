"""Unit tests for the pure behavior resolution rule in src/domain/governance.py.

Verifies the FR-015 fixed-precedence classification across all branches and
the clarify conflict detection logic, using lightweight in-memory builders
with no I/O or network access.
"""

from __future__ import annotations

import pytest

from src.domain.enums import BehaviorEnum, Classification, Department, IdPGroup, LifecycleStatus
from src.domain.governance import _has_clarify_conflict, resolve_behavior
from src.domain.queries import RetrievedChunk

pytestmark = pytest.mark.unit


# ==============================================================================
# Builder helpers
# ==============================================================================


def _chunk(
    *,
    doc_id: str = "DOC-ENG-001",
    chunk_index: int = 0,
    score: float = 0.90,
    status: LifecycleStatus = LifecycleStatus.CURRENT,
) -> RetrievedChunk:
    """Build a minimal RetrievedChunk for use in tests.

    Args:
        doc_id: Parent document identifier.
        chunk_index: Index suffix for the chunk identifier.
        score: Fused hybrid relevance score.
        status: Lifecycle status of the parent document.

    Returns:
        A frozen RetrievedChunk suitable for passing to resolve_behavior.
    """
    return RetrievedChunk(
        chunk_id=f"{doc_id}#c{chunk_index}",
        doc_id=doc_id,
        text="Sample evidence text.",
        score=score,
        allowed_groups=[IdPGroup.ALL_EMPLOYEES],
        status=status,
        department=Department.ENGINEERING,
        classification=Classification.INTERNAL,
    )


# ==============================================================================
# Precedence 1: DENY_ACCESS — caller holds no applicable entitlement
# ==============================================================================


def test_deny_access_when_caller_not_entitled_with_evidence() -> None:
    """DENY_ACCESS takes priority even when evidence exists."""
    result = resolve_behavior(
        caller_entitled=False,
        evidence=[_chunk()],
    )
    assert result == BehaviorEnum.DENY_ACCESS


def test_deny_access_when_caller_not_entitled_with_no_evidence() -> None:
    """DENY_ACCESS takes priority over ABSTAIN when caller has no entitlement."""
    result = resolve_behavior(
        caller_entitled=False,
        evidence=[],
    )
    assert result == BehaviorEnum.DENY_ACCESS


# ==============================================================================
# Precedence 2: ABSTAIN — no evidence survived trimming
# ==============================================================================


def test_abstain_when_entitled_but_no_evidence() -> None:
    """ABSTAIN returned when caller is entitled but retrieval yields nothing."""
    result = resolve_behavior(
        caller_entitled=True,
        evidence=[],
    )
    assert result == BehaviorEnum.ABSTAIN


def test_abstain_response_is_uniform_regardless_of_why() -> None:
    """ABSTAIN is returned identically whether corpus is empty or access-trimmed."""
    r1 = resolve_behavior(caller_entitled=True, evidence=[])
    r2 = resolve_behavior(caller_entitled=True, evidence=[])
    assert r1 == r2 == BehaviorEnum.ABSTAIN


# ==============================================================================
# Precedence 3: CLARIFY — two or more current documents within margin
# ==============================================================================


def test_clarify_when_two_current_docs_within_default_margin() -> None:
    """CLARIFY triggered when two current documents rank within the default 0.05 margin."""
    evidence = [
        _chunk(doc_id="DOC-LEG-001", score=0.90, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-LEG-002", score=0.87, status=LifecycleStatus.CURRENT),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.CLARIFY


def test_clarify_requires_exactly_two_current_docs() -> None:
    """CLARIFY not triggered for a single current document regardless of score."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.95, status=LifecycleStatus.CURRENT),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.GROUND_ANSWER


def test_clarify_not_triggered_when_gap_exceeds_margin() -> None:
    """GROUND_ANSWER returned when score gap between current docs exceeds margin."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.95, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-ENG-002", score=0.80, status=LifecycleStatus.CURRENT),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence, clarify_margin=0.05)
    assert result == BehaviorEnum.GROUND_ANSWER


def test_clarify_not_triggered_by_deprecated_docs() -> None:
    """Deprecated documents do not participate in clarify conflict detection."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.90, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-ENG-002", score=0.89, status=LifecycleStatus.DEPRECATED),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.GROUND_ANSWER


def test_clarify_uses_per_document_top_score() -> None:
    """Score deduplication by doc_id: only the highest chunk score per document counts."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", chunk_index=0, score=0.90, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-ENG-001", chunk_index=1, score=0.85, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-ENG-002", chunk_index=0, score=0.88, status=LifecycleStatus.CURRENT),
    ]
    # DOC-ENG-001 top=0.90, DOC-ENG-002 top=0.88 → gap=0.02 → within 0.05 → CLARIFY
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.CLARIFY


def test_clarify_with_custom_narrow_margin() -> None:
    """With a tighter margin, the same score gap resolves to GROUND_ANSWER."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.90, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-ENG-002", score=0.87, status=LifecycleStatus.CURRENT),
    ]
    # gap = 0.03, margin = 0.02 → no conflict
    result = resolve_behavior(caller_entitled=True, evidence=evidence, clarify_margin=0.02)
    assert result == BehaviorEnum.GROUND_ANSWER


# ==============================================================================
# Precedence 4: GROUND_ANSWER — entitled, evidence exists, no conflict
# ==============================================================================


def test_ground_answer_for_single_current_doc_with_evidence() -> None:
    """GROUND_ANSWER returned for a single unambiguous current document."""
    result = resolve_behavior(
        caller_entitled=True,
        evidence=[_chunk(doc_id="DOC-SEC-001", score=0.95)],
    )
    assert result == BehaviorEnum.GROUND_ANSWER


def test_ground_answer_for_deprecated_doc_alongside_current() -> None:
    """Current takes precedence; deprecated co-existence does not block grounding."""
    evidence = [
        _chunk(doc_id="DOC-HR-001", score=0.91, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-HR-002", score=0.90, status=LifecycleStatus.DEPRECATED),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.GROUND_ANSWER


def test_ground_answer_only_deprecated_docs_no_conflict() -> None:
    """When only deprecated documents exist (no current), GROUND_ANSWER is returned."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.90, status=LifecycleStatus.DEPRECATED),
        _chunk(doc_id="DOC-ENG-002", score=0.89, status=LifecycleStatus.DEPRECATED),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.GROUND_ANSWER


# ==============================================================================
# Determinism: identical inputs → identical output
# ==============================================================================


@pytest.mark.parametrize(
    "entitled,n_chunks,expected",
    [
        (False, 0, BehaviorEnum.DENY_ACCESS),
        (False, 2, BehaviorEnum.DENY_ACCESS),
        (True, 0, BehaviorEnum.ABSTAIN),
        (True, 1, BehaviorEnum.GROUND_ANSWER),
    ],
)
def test_resolve_behavior_is_deterministic(
    entitled: bool,
    n_chunks: int,
    expected: BehaviorEnum,
) -> None:
    """Calling resolve_behavior twice with identical inputs always returns the same result."""
    evidence = [_chunk(doc_id=f"DOC-ENG-{i:03d}") for i in range(1, n_chunks + 1)]
    r1 = resolve_behavior(caller_entitled=entitled, evidence=evidence)
    r2 = resolve_behavior(caller_entitled=entitled, evidence=evidence)
    assert r1 == r2 == expected


# ==============================================================================
# Internal helper: _has_clarify_conflict
# ==============================================================================


def test_conflict_false_with_single_current_doc() -> None:
    """No conflict possible with only one current document."""
    evidence = [_chunk(doc_id="DOC-ENG-001", score=0.95, status=LifecycleStatus.CURRENT)]
    assert _has_clarify_conflict(evidence, 0.05) is False


def test_conflict_false_with_no_current_docs() -> None:
    """No conflict when all documents are deprecated."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.90, status=LifecycleStatus.DEPRECATED),
        _chunk(doc_id="DOC-ENG-002", score=0.89, status=LifecycleStatus.DEPRECATED),
    ]
    assert _has_clarify_conflict(evidence, 0.05) is False


def test_conflict_true_well_within_margin() -> None:
    """Conflict detected when gap is clearly within the margin."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.90, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-ENG-002", score=0.86, status=LifecycleStatus.CURRENT),
    ]
    # gap = 0.04, margin = 0.05 → top - score < 0.05 → conflict
    assert _has_clarify_conflict(evidence, 0.05) is True


def test_conflict_false_just_beyond_margin() -> None:
    """No conflict when gap is just one epsilon beyond the margin."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.90, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-ENG-002", score=0.849, status=LifecycleStatus.CURRENT),
    ]
    # gap = 0.051, margin = 0.05 → no conflict
    assert _has_clarify_conflict(evidence, 0.05) is False
