"""Deterministic in-memory mock generation adapter for offline tests and evaluation."""

import re

from src.domain.enums import BehaviorEnum, LifecycleStatus
from src.domain.governance import resolve_behavior
from src.domain.ports.generation import GenerationPort
from src.domain.queries import Citation, GenerationResult, RetrievedChunk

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
        query: str,
        context: list[RetrievedChunk],
        user_id: str,
    ) -> GenerationResult:
        """Synthesize answer text from context chunks without network access.

        Args:
            query: Natural language user query.
            context: List of retrieved evidence chunks.
            user_id: Caller identifier.

        Returns:
            GenerationResult containing synthesized answer and citations.
        """
        behavior = resolve_behavior(caller_entitled=True, evidence=context)

        if behavior == BehaviorEnum.ABSTAIN:
            return GenerationResult(
                answer="I do not have enough information to answer this inquiry based on verified corporate documentation.",
                behavior=BehaviorEnum.ABSTAIN,
                citations=[],
            )

        # Synthesis-time irrelevance check: when surviving chunks do not answer inquiry
        if not _is_topically_relevant(query, context):
            return GenerationResult(
                answer="I do not have enough information to answer this inquiry based on verified corporate documentation.",
                behavior=BehaviorEnum.ABSTAIN,
                citations=[],
            )

        if _has_closely_ranked_current_conflict(context):
            return GenerationResult(
                answer=(
                    "Multiple conflicting active policies apply to this inquiry. "
                    "Could you clarify which specific policy or scope you are asking about?"
                ),
                behavior=BehaviorEnum.CLARIFY,
                citations=[],
            )

        # Synthesize deterministic answer text from provided chunk excerpts
        excerpts = [chunk.text for chunk in context]
        answer_text = f"Based on authorized documentation: {' '.join(excerpts)}"

        citations = [Citation(doc_id=chunk.doc_id, chunk_id=chunk.chunk_id) for chunk in context]

        return GenerationResult(
            answer=answer_text,
            behavior=BehaviorEnum.GROUND_ANSWER,
            citations=citations,
        )
