"""Pure domain rule for governed pipeline outcome classification.

This module is the single classification authority for the system. Every layer
that needs an outcome — the HTTP route, the orchestrator, and evaluation
fixtures — calls resolve_behavior(); no adapter, route handler, or test fixture
may classify independently.
"""

from __future__ import annotations

from src.domain.enums import BehaviorEnum, LifecycleStatus
from src.domain.queries import RetrievedChunk


def resolve_behavior(
    *,
    caller_entitled: bool,
    evidence: list[RetrievedChunk],
    clarify_margin: float = 0.05,
) -> BehaviorEnum:
    """Resolve the governed outcome in fixed precedence order.

    The mapping from pipeline state to outcome is total and mutually exclusive.
    Identical inputs always yield an identical classification — the function
    is pure and free of I/O or side effects.

    Precedence (evaluated top-to-bottom, first match wins):

    1. DENY_ACCESS — the caller holds no applicable entitlement for the service.
       In the current corpus every authenticated employee holds at least
       ``all-employees``, so this branch has no production trigger today;
       it is preserved for interface stability.

    2. ABSTAIN — no authorized evidence survived access and lifecycle trimming.
       The response is uniform: the caller cannot infer whether matching
       content exists outside their groups.

    3. CLARIFY — two or more mutually incompatible *current* documents appear
       in the authorized evidence within ``clarify_margin`` of each other.
       Ambiguity detection is a pure domain rule; it never inspects query text
       or document identifiers.

    4. GROUND_ANSWER — otherwise.

    Args:
        caller_entitled: True when the caller holds at least one applicable
            entitlement for the knowledge service (i.e. is authenticated and
            has at least one group claim).
        evidence: Authorized chunks that survived pre-inference security and
            lifecycle trimming, ordered by descending fused relevance score.
        clarify_margin: Maximum relative score gap between the top-ranked
            current document and any other current document that triggers the
            CLARIFY branch.  Scores are ordinal, not calibrated probabilities,
            so this margin compares scores relative to one another; no absolute
            floor applies.

    Returns:
        The single BehaviorEnum value that applies to this pipeline state.
    """
    # Precedence 1: entitlement-level denial
    if not caller_entitled:
        return BehaviorEnum.DENY_ACCESS

    # Precedence 2: no evidence survived trimming
    if not evidence:
        return BehaviorEnum.ABSTAIN

    # Precedence 3: mutual incompatibility among current documents
    if _has_clarify_conflict(evidence, clarify_margin):
        return BehaviorEnum.CLARIFY

    # Precedence 4: grounded answer
    return BehaviorEnum.GROUND_ANSWER


def _has_clarify_conflict(
    evidence: list[RetrievedChunk],
    clarify_margin: float,
) -> bool:
    """Return True when two or more current documents rank within clarify_margin.

    Only current-status documents participate in ambiguity detection; deprecated
    documents may co-exist without triggering clarification because current takes
    precedence.  A single current document, regardless of score, never triggers
    CLARIFY — a confident answer is always preferable to an unnecessary
    clarification request.

    Args:
        evidence: Authorized evidence chunks ordered by descending score.
        clarify_margin: Maximum score gap between the top current chunk and any
            other current chunk to consider them "closely ranked".

    Returns:
        True if two or more current-status document sources rank within the
        margin of each other, False otherwise.
    """
    # Collect the highest score per current-status document (preserves doc identity)
    current_top_scores: dict[str, float] = {}
    for chunk in evidence:
        if chunk.status == LifecycleStatus.CURRENT:
            doc_id = chunk.doc_id
            if doc_id not in current_top_scores or chunk.score > current_top_scores[doc_id]:
                current_top_scores[doc_id] = chunk.score

    if len(current_top_scores) < 2:
        return False

    ranked = sorted(current_top_scores.values(), reverse=True)
    top_score = ranked[0]

    # Check whether any other current document falls within the margin of the top
    return any(top_score - score <= clarify_margin for score in ranked[1:])
