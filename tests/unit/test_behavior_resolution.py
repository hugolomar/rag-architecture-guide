"""Unit tests for the pure pre-synthesis behavior resolution rule in src/domain/governance.py.

Verifies deterministic classification across entitlement denial, empty-evidence
abstention, and proceeding to synthesis when authorized evidence is present.
"""

from __future__ import annotations

import inspect

import pytest

from src.domain.enums import BehaviorEnum, Classification, Department, IdPGroup, LifecycleStatus
from src.domain.governance import resolve_behavior
from src.domain.queries import RetrievedChunk

pytestmark = pytest.mark.unit


# ==========================================
# BUILDER HELPERS
# ==========================================


def _chunk(
    *,
    doc_id: str = "DOC-ENG-001",
    chunk_index: int = 0,
    score: float = 0.90,
    status: LifecycleStatus = LifecycleStatus.CURRENT,
) -> RetrievedChunk:
    """Build a minimal RetrievedChunk for use in unit tests."""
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


# ==========================================
# PRECEDENCE 1: DENY_ACCESS
# ==========================================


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


# ==========================================
# PRECEDENCE 2: ABSTAIN
# ==========================================


def test_abstain_when_entitled_but_no_evidence() -> None:
    """ABSTAIN is returned when caller is entitled but retrieval yields nothing."""
    result = resolve_behavior(
        caller_entitled=True,
        evidence=[],
    )
    assert result == BehaviorEnum.ABSTAIN


def test_abstain_response_is_uniform_regardless_of_why() -> None:
    """ABSTAIN is returned identically whenever evidence is empty."""
    r1 = resolve_behavior(caller_entitled=True, evidence=[])
    r2 = resolve_behavior(caller_entitled=True, evidence=[])
    assert r1 == r2 == BehaviorEnum.ABSTAIN


# ==========================================
# PRECEDENCE 3: PROCEED TO SYNTHESIS (GROUND_ANSWER)
# ==========================================


def test_proceeds_to_synthesis_for_single_current_doc() -> None:
    """Entitled caller with authorized evidence proceeds to synthesis."""
    result = resolve_behavior(
        caller_entitled=True,
        evidence=[_chunk(doc_id="DOC-SEC-001", score=0.95)],
    )
    assert result == BehaviorEnum.GROUND_ANSWER


def test_tied_rrf_scores_do_not_trigger_domain_clarify() -> None:
    """Closely tied RRF scores across distinct current documents proceed to synthesis."""
    evidence = [
        _chunk(doc_id="DOC-ENG-012", score=0.5, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-ENG-010", score=0.5, status=LifecycleStatus.CURRENT),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.GROUND_ANSWER


def test_proceeds_to_synthesis_with_mixed_current_and_deprecated_docs() -> None:
    """Mixed current and deprecated documents proceed to synthesis."""
    evidence = [
        _chunk(doc_id="DOC-HR-001", score=0.91, status=LifecycleStatus.CURRENT),
        _chunk(doc_id="DOC-HR-002", score=0.90, status=LifecycleStatus.DEPRECATED),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.GROUND_ANSWER


def test_proceeds_to_synthesis_with_only_deprecated_docs() -> None:
    """Authorized deprecated documents proceed to synthesis when no current doc exists."""
    evidence = [
        _chunk(doc_id="DOC-ENG-001", score=0.90, status=LifecycleStatus.DEPRECATED),
        _chunk(doc_id="DOC-ENG-002", score=0.89, status=LifecycleStatus.DEPRECATED),
    ]
    result = resolve_behavior(caller_entitled=True, evidence=evidence)
    assert result == BehaviorEnum.GROUND_ANSWER


# ==========================================
# DETERMINISM & SIGNATURE CONTRACT
# ==========================================


@pytest.mark.parametrize(
    ("entitled", "n_chunks", "expected"),
    [
        (False, 0, BehaviorEnum.DENY_ACCESS),
        (False, 2, BehaviorEnum.DENY_ACCESS),
        (True, 0, BehaviorEnum.ABSTAIN),
        (True, 1, BehaviorEnum.GROUND_ANSWER),
        (True, 2, BehaviorEnum.GROUND_ANSWER),
    ],
)
def test_resolve_behavior_is_deterministic(
    entitled: bool,
    n_chunks: int,
    expected: BehaviorEnum,
) -> None:
    """Calling resolve_behavior twice with identical inputs always returns the same result."""
    evidence = [_chunk(doc_id=f"DOC-ENG-{i:03d}", score=0.5) for i in range(1, n_chunks + 1)]
    r1 = resolve_behavior(caller_entitled=entitled, evidence=evidence)
    r2 = resolve_behavior(caller_entitled=entitled, evidence=evidence)
    assert r1 == r2 == expected


def test_resolve_behavior_has_no_score_margin_parameter() -> None:
    """Verify resolve_behavior does not classify clarify using uncalibrated score margins."""
    params = inspect.signature(resolve_behavior).parameters
    assert "clarify_margin" not in params
