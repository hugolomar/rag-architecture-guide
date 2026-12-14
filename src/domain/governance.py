"""Pure domain rules for the governed query pipeline.

The module is organized in the order a query is processed:

1. Pre-synthesis evidence and behavior: deterministic outcomes for entitlement
   denial and empty-evidence abstention. When authorized evidence survives
   trimming, orchestration proceeds to synthesis.
2. Prompt isolation and assembly: evidence delimiter sanitization and the
   deterministic rendering of a governed template into model-bound and
   trace-safe messages.
3. Post-synthesis citation governance: deterministic verification of the
   citations claimed by the model against the authorized context.
"""

import re
from collections.abc import Sequence

from src.domain.enums import BehaviorEnum, LifecycleStatus
from src.domain.prompts import (
    EVIDENCE_PLACEHOLDER,
    QUERY_PLACEHOLDER,
    AssembledPrompt,
    GovernedPromptTemplate,
    PromptAssemblyMetadata,
)
from src.domain.queries import (
    Citation,
    GatewaySynthesisResult,
    GenerationResult,
    RetrievedChunk,
)

_ABSTAIN_ANSWER = (
    "I do not have sufficient information to answer this inquiry based on verified documentation."
)
_CLARIFY_ANSWER = (
    "Multiple conflicting active policies apply to this inquiry. "
    "Could you clarify which specific policy or scope you are asking about?"
)
CHUNK_TEXT_OMITTED = "[CHUNK_TEXT_OMITTED]"

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_CLOSE_EVIDENCE_TAG_RE = re.compile(r"</evidence>", re.IGNORECASE)
_OPEN_EVIDENCE_TAG_RE = re.compile(r"<evidence", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"\{\{(query|evidence)\}\}")

# ==========================================
# 1. PRE-SYNTHESIS EVIDENCE & BEHAVIOR
# ==========================================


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


# ==========================================
# 2. PROMPT ISOLATION & ASSEMBLY
# ==========================================


def sanitize_prompt_text(text: str) -> str:
    """Strip control characters and escape evidence delimiter tags.

    Args:
        text: Untrusted query or chunk text destined for a prompt.

    Returns:
        Text that can neither forge nor close an ``<evidence>`` block.
    """
    cleaned = _CONTROL_CHAR_RE.sub("", text)
    cleaned = _CLOSE_EVIDENCE_TAG_RE.sub("&lt;/evidence&gt;", cleaned)
    return _OPEN_EVIDENCE_TAG_RE.sub("&lt;evidence", cleaned)


def _render_template(template: str, query: str, evidence: str) -> str:
    """Substitute placeholders in a single pass so substituted text is never re-expanded."""
    return _PLACEHOLDER_RE.sub(
        lambda match: query if match.group(1) == "query" else evidence,
        template,
    )


class PromptBuilder:
    """Deterministic assembly of governed prompt templates."""

    @staticmethod
    def validate_template(user_template: str) -> bool:
        """Report whether a user template carries both required placeholders.

        Args:
            user_template: Candidate user message template.

        Returns:
            True when both the query and evidence placeholders are present.
        """
        return QUERY_PLACEHOLDER in user_template and EVIDENCE_PLACEHOLDER in user_template

    @staticmethod
    def assemble(
        template: GovernedPromptTemplate,
        query: str,
        context: Sequence[RetrievedChunk],
    ) -> AssembledPrompt:
        """Render a template into model-bound and trace-safe messages.

        Args:
            template: Resolved governed template.
            query: Untrusted caller query.
            context: Authorized evidence chunks.

        Returns:
            Assembled prompt whose ``user_message`` isolates sanitized evidence in
            delimiters and whose ``redacted_user_message`` omits every evidence body.
        """
        sanitized_query = sanitize_prompt_text(query)
        full_blocks: list[str] = []
        redacted_blocks: list[str] = []
        for chunk in context:
            header = f'<evidence doc_id="{chunk.doc_id}" chunk_id="{chunk.chunk_id}">'
            full_blocks.append(f"{header}\n{sanitize_prompt_text(chunk.text)}\n</evidence>")
            redacted_blocks.append(f"{header}\n{CHUNK_TEXT_OMITTED}\n</evidence>")

        return AssembledPrompt(
            metadata=PromptAssemblyMetadata(
                name=template.name,
                version=template.version,
                stage=template.stage,
                source=template.source,
                fallback_reason=template.fallback_reason,
                evidence_chunk_count=len(context),
            ),
            query=query,
            context=tuple(context),
            system_message=template.system_template,
            user_message=_render_template(
                template.user_template, sanitized_query, "\n\n".join(full_blocks)
            ),
            redacted_user_message=_render_template(
                template.user_template, sanitized_query, "\n\n".join(redacted_blocks)
            ),
        )


# ==========================================
# 3. POST-SYNTHESIS CITATION GOVERNANCE
# ==========================================


def verify_citations(
    cited_chunk_ids: Sequence[str],
    context: Sequence[RetrievedChunk],
) -> tuple[list[Citation], list[str]]:
    """Admit only citations that reference chunks in the authorized context.

    Args:
        cited_chunk_ids: Chunk ids claimed by the model, possibly hallucinated.
        context: Authorized evidence chunks the model was given.

    Returns:
        Tuple of verified unique citations in claim order and the unique claimed
        ids that were dropped because they are not in the authorized context.
    """
    authorized = {chunk.chunk_id: chunk.doc_id for chunk in context}
    citations: list[Citation] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for chunk_id in cited_chunk_ids:
        if chunk_id in seen:
            continue
        seen.add(chunk_id)
        if chunk_id in authorized:
            citations.append(Citation(doc_id=authorized[chunk_id], chunk_id=chunk_id))
        else:
            dropped.append(chunk_id)
    return citations, dropped


def finalize_grounded_synthesis(
    raw: GatewaySynthesisResult,
    context: Sequence[RetrievedChunk],
) -> tuple[GenerationResult, list[str]]:
    """Convert a raw gateway synthesis into the verified governed result.

    A grounded answer is only kept when at least one citation verifies and the
    answer text is non-blank; otherwise it degrades to an abstention. Abstain and
    clarify outcomes never carry citations.

    Args:
        raw: Unverified synthesis emitted by the model gateway.
        context: Authorized evidence chunks the model was given.

    Returns:
        Tuple of the verified result and the citation ids dropped during verification.
    """
    answer = raw.answer.strip()

    if raw.behavior == BehaviorEnum.ABSTAIN:
        return (
            GenerationResult(
                answer=answer or _ABSTAIN_ANSWER, behavior=BehaviorEnum.ABSTAIN, citations=[]
            ),
            [],
        )

    if raw.behavior == BehaviorEnum.CLARIFY:
        return (
            GenerationResult(
                answer=answer or _CLARIFY_ANSWER, behavior=BehaviorEnum.CLARIFY, citations=[]
            ),
            [],
        )

    citations, dropped = verify_citations(raw.cited_chunk_ids, context)
    if not citations or not answer:
        return (
            GenerationResult(answer=_ABSTAIN_ANSWER, behavior=BehaviorEnum.ABSTAIN, citations=[]),
            dropped,
        )

    return (
        GenerationResult(answer=answer, behavior=BehaviorEnum.GROUND_ANSWER, citations=citations),
        dropped,
    )
