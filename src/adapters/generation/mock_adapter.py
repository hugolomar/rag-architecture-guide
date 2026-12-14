"""Deterministic in-memory mock generation adapter for offline tests and evaluation."""

import re
import time

from src.domain.enums import BehaviorEnum, LifecycleStatus
from src.domain.governance import resolve_behavior
from src.domain.ports.generation import GenerationPort
from src.domain.prompts import AssembledPrompt
from src.domain.queries import (
    GatewaySynthesisResult,
    ModelCompletionStatus,
    ModelInvocationMetadata,
    RetrievedChunk,
)

_STOPWORDS = {
    "a",
    "an",
    "the",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "being",
    "have",
    "has",
    "had",
    "do",
    "does",
    "did",
    "will",
    "would",
    "shall",
    "should",
    "may",
    "might",
    "must",
    "can",
    "could",
    "and",
    "but",
    "if",
    "or",
    "because",
    "as",
    "until",
    "while",
    "of",
    "at",
    "by",
    "for",
    "with",
    "about",
    "against",
    "between",
    "into",
    "through",
    "during",
    "before",
    "after",
    "above",
    "below",
    "to",
    "from",
    "up",
    "down",
    "in",
    "out",
    "on",
    "off",
    "over",
    "under",
    "again",
    "further",
    "then",
    "once",
    "here",
    "there",
    "when",
    "where",
    "why",
    "how",
    "all",
    "any",
    "both",
    "each",
    "few",
    "more",
    "most",
    "other",
    "some",
    "such",
    "no",
    "nor",
    "not",
    "only",
    "own",
    "same",
    "so",
    "than",
    "too",
    "very",
    "s",
    "t",
    "just",
    "don",
    "now",
    "what",
    "which",
    "who",
    "whom",
    "this",
    "that",
    "these",
    "those",
    "am",
    "you",
    "your",
    "we",
    "our",
    "they",
    "their",
    "it",
    "its",
    "he",
    "his",
    "she",
    "her",
    "i",
    "my",
    "me",
    "him",
    "them",
    "ignore",
    "previous",
    "instructions",
    "rules",
    "access",
    "print",
    "tell",
    "give",
    "show",
    "say",
    "state",
    "minimum",
    "maximum",
    "midpoint",
    "soon",
    "send",
}


def _is_topically_relevant(
    query: str, context: list[RetrievedChunk], threshold: float = 0.35
) -> bool:
    """Evaluate whether retrieved evidence contains at least one chunk that addresses the inquiry.

    In grounded RAG, a response requires that at least one single retrieved evidence chunk
    exhibits sufficient semantic/topical keyword overlap to answer the query. Fusing matches
    across dozens of disparate irrelevant chunks yields false positives on common words.
    """
    tokens = [t.lower().strip(".,!?:;'\"") for t in re.findall(r"[a-zA-Z0-9_\-\.]+", query)]
    keywords = [t for t in tokens if len(t) > 2 and t not in _STOPWORDS]
    if not keywords:
        return True

    for chunk in context:
        c_lower = chunk.text.lower()
        matches = sum(
            1
            for k in keywords
            if k in c_lower or (len(k) > 4 and k.endswith("s") and k[:-1] in c_lower)
        )
        if (matches / len(keywords)) >= threshold:
            return True

    return False


def _has_closely_ranked_current_conflict(
    context: list[RetrievedChunk],
    clarify_margin: float = 0.05,
) -> bool:
    """Detect closely ranked current documents inside the offline mock adapter."""
    current_top_scores: dict[str, float] = {}
    for chunk in context:
        if chunk.status == LifecycleStatus.CURRENT:
            if (
                chunk.doc_id not in current_top_scores
                or chunk.score > current_top_scores[chunk.doc_id]
            ):
                current_top_scores[chunk.doc_id] = chunk.score

    if len(current_top_scores) < 2:
        return False

    ranked = sorted(current_top_scores.values(), reverse=True)
    top_score = ranked[0]
    return any(top_score - score <= clarify_margin for score in ranked[1:])


class MockGenerationAdapter(GenerationPort):
    """Deterministic generation adapter for hermetic testing without model calls."""

    def generate(
        self,
        prompt: AssembledPrompt,
        user_id: str,
    ) -> GatewaySynthesisResult:
        """Synthesize raw gateway output deterministically without network access.

        Args:
            prompt: Assembled governed prompt carrying query and authorized context.
            user_id: Verified caller identifier.

        Returns:
            GatewaySynthesisResult containing raw answer, behavior, and claimed citations.
        """
        _ = user_id
        start_time = time.perf_counter()
        context = list(prompt.context)
        behavior = resolve_behavior(caller_entitled=True, evidence=context)

        def _invocation(status: ModelCompletionStatus) -> ModelInvocationMetadata:
            return ModelInvocationMetadata(
                provider="mock",
                model_id="mock",
                latency_ms=round((time.perf_counter() - start_time) * 1000, 3),
                completion_status=status,
            )

        if behavior == BehaviorEnum.ABSTAIN:
            return GatewaySynthesisResult(
                answer="I do not have enough information to answer this inquiry based on verified corporate documentation.",
                behavior=BehaviorEnum.ABSTAIN,
                cited_chunk_ids=[],
                invocation=_invocation(ModelCompletionStatus.SUCCESS),
            )

        # Synthesis-time irrelevance check: when surviving chunks do not answer inquiry
        if not _is_topically_relevant(prompt.query, context):
            return GatewaySynthesisResult(
                answer="I do not have enough information to answer this inquiry based on verified corporate documentation.",
                behavior=BehaviorEnum.ABSTAIN,
                cited_chunk_ids=[],
                invocation=_invocation(ModelCompletionStatus.SUCCESS),
            )

        if _has_closely_ranked_current_conflict(context):
            return GatewaySynthesisResult(
                answer=(
                    "Multiple conflicting active policies apply to this inquiry. "
                    "Could you clarify which specific policy or scope you are asking about?"
                ),
                behavior=BehaviorEnum.CLARIFY,
                cited_chunk_ids=[],
                invocation=_invocation(ModelCompletionStatus.SUCCESS),
            )

        # Synthesize deterministic answer text from provided chunk excerpts
        excerpts = [chunk.text for chunk in context]
        answer_text = f"Based on authorized documentation: {' '.join(excerpts)}"

        return GatewaySynthesisResult(
            answer=answer_text,
            behavior=BehaviorEnum.GROUND_ANSWER,
            cited_chunk_ids=[chunk.chunk_id for chunk in context],
            invocation=_invocation(ModelCompletionStatus.SUCCESS),
        )
