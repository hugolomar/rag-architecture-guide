"""Pure domain rule for pre-synthesis governed pipeline outcome classification.

This module is the single authority for deterministic pre-synthesis outcomes
(entitlement denial and empty-evidence abstention). When authorized evidence
survives trimming, orchestration proceeds to synthesis where grounded answering,
irrelevance-driven abstention, or policy-conflict clarification is resolved.
"""

from collections.abc import Sequence

from src.domain.enums import BehaviorEnum, LifecycleStatus
from src.domain.queries import RetrievedChunk


def prioritize_current_evidence(evidence: Sequence[RetrievedChunk]) -> list[RetrievedChunk]:
    """Order current documents ahead of superseded/deprecated ones, preserving score order.

    Args:
        evidence: Authorized candidate chunks returned by retrieval.

    Returns:
        New list with CURRENT chunks ranked before DEPRECATED chunks, sorted by
        descending relevance score within each lifecycle tier.
    """
    return sorted(
        evidence,
        key=lambda chunk: (
            0 if chunk.status == LifecycleStatus.CURRENT else 1,
            -chunk.score,
        ),
    )


def resolve_behavior(
    *,
    caller_entitled: bool,
    evidence: list[RetrievedChunk],
) -> BehaviorEnum:
    """Resolve the deterministic pre-synthesis pipeline behavior.

    Precedence (evaluated top-to-bottom, first match wins):

    1. DENY_ACCESS — the caller holds no applicable entitlement for the service.
    2. ABSTAIN — no authorized evidence survived access and lifecycle trimming.
       The response is uniform so callers cannot infer whether restricted
       content exists outside their groups.
    3. GROUND_ANSWER — authorized evidence is available; proceed to synthesis
       to ground an answer, abstain on irrelevance, or clarify conflicting
       active policies.

    Args:
        caller_entitled: True when the caller holds at least one applicable
            entitlement for the knowledge service.
        evidence: Authorized chunks that survived pre-inference security and
            lifecycle trimming.

    Returns:
        The single BehaviorEnum value that governs pre-synthesis control flow.
    """
    if not caller_entitled:
        return BehaviorEnum.DENY_ACCESS

    if not evidence:
        return BehaviorEnum.ABSTAIN

    return BehaviorEnum.GROUND_ANSWER
