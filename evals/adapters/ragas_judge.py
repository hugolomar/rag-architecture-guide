"""RAGAS v0.4 semantic judge adapter implementing SemanticJudgePort.

Evaluates faithfulness, answer relevance (backed by local EmbedderPort dense
vectors via a BaseRagasEmbedding bridge), and citation consistency (1-5 rubric
normalized to [0.0, 1.0]) while routing judge completions through LiteLLM +
Instructor without mutating os.environ.
"""

import asyncio
import math
import time
from typing import Any

from evals.exceptions import SemanticJudgeOperationalError
from evals.models import (
    JudgeScoringResult,
    SemanticErrorCategory,
    SemanticJudgeInput,
    SemanticMetricScores,
)
from evals.ports import SemanticJudgePort
from src.adapters.ai_observability.redaction import AITraceRedactor
from src.domain.ports.embeddings import EmbedderPort

_CITATION_RUBRICS: dict[str, str] = {
    "score1_description": ("Citations are fabricated or contradict the claims in the response."),
    "score2_description": (
        "Most claims are unsupported by the specifically cited chunk IDs or misattributed."
    ),
    "score3_description": (
        "Core claims are partially backed by the cited chunks, but notable details lack support."
    ),
    "score4_description": (
        "Nearly all claims are factually backed by the cited chunk IDs with minor imprecision."
    ),
    "score5_description": (
        "Every claim in the response is accurately and directly supported by the cited chunk IDs."
    ),
}

_PROVIDER_MAP: dict[str, str] = {
    "gemini": "google",
    "google": "google",
    "openai": "openai",
    "anthropic": "anthropic",
    "groq": "groq",
    "mistral": "mistral",
    "cohere": "cohere",
}


def _extract_provider_name(model_id: str) -> str:
    """Derive a RAGAS provider label from a LiteLLM <provider>/<model> string."""
    prefix = model_id.split("/", maxsplit=1)[0].strip().lower() if "/" in model_id else ""
    return _PROVIDER_MAP.get(prefix, prefix or "openai")


def _unwrap_metric_value(raw: Any) -> Any:
    """Extract numeric value from a RAGAS MetricResult or pass through raw values."""
    return getattr(raw, "value", raw)


def _validate_finite_float(raw: Any, metric_name: str, *, clamp_unit: bool = False) -> float:
    """Validate a raw metric score as a finite float, rejecting NaN/Inf/None."""
    unwrapped = _unwrap_metric_value(raw)
    if unwrapped is None or isinstance(unwrapped, bool) or not isinstance(unwrapped, (int, float)):
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.MALFORMED_JUDGE_OUTPUT,
            f"Malformed judge output for {metric_name}: expected float, got {type(unwrapped).__name__}",
        )
    value = float(unwrapped)
    if not math.isfinite(value):
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.MALFORMED_JUDGE_OUTPUT,
            f"Malformed judge output for {metric_name}: non-finite value {value!r}",
        )
    if clamp_unit:
        return round(min(max(value, 0.0), 1.0), 4)
    if value < 0.0 or value > 1.0:
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.MALFORMED_JUDGE_OUTPUT,
            f"Malformed judge output for {metric_name}: out-of-range value {value}",
        )
    return round(value, 4)


def _normalize_rubric_score(raw: Any) -> float:
    """Normalize a 1-to-5 rubric score linearly into [0.0, 1.0]."""
    unwrapped = _unwrap_metric_value(raw)
    if unwrapped is None or isinstance(unwrapped, bool) or not isinstance(unwrapped, (int, float)):
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.MALFORMED_JUDGE_OUTPUT,
            f"Malformed judge output for citation_consistency: expected numeric 1..5, got {type(unwrapped).__name__}",
        )
    value = float(unwrapped)
    if not math.isfinite(value) or value < 1.0 or value > 5.0:
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.MALFORMED_JUDGE_OUTPUT,
            f"Malformed judge output for citation_consistency: invalid rubric value {value!r}",
        )
    return round((value - 1.0) / 4.0, 4)


class RagasSemanticJudgeAdapter(SemanticJudgePort):
    """Concrete RAGAS v0.4 adapter for Phase 2 semantic quality scoring."""

    def __init__(
        self,
        *,
        judge_model_id: str,
        embedder: EmbedderPort,
        api_key: str | None = None,
        timeout_seconds: float = 30.0,
        answer_relevancy_strictness: int = 3,
        temperature: float = 0.0,
        faithfulness_metric: Any | None = None,
        relevancy_metric: Any | None = None,
        citation_metric: Any | None = None,
    ) -> None:
        """Initialize the RAGAS judge adapter with explicit credentials and local embeddings.

        Args:
            judge_model_id: LiteLLM-compatible judge model identifier.
            embedder: Local EmbedderPort bridged into RAGAS embeddings for answer relevance.
            api_key: Optional explicit provider API key (never written to os.environ).
            timeout_seconds: Per-case timeout budget in seconds.
            answer_relevancy_strictness: Reverse-question count (1 for smoke, 3 for full).
            temperature: Judge sampling temperature (default 0.0).
            faithfulness_metric: Optional injected metric instance for testing.
            relevancy_metric: Optional injected metric instance for testing.
            citation_metric: Optional injected metric instance for testing.
        """
        self.judge_model_id = judge_model_id
        self._embedder = embedder
        self._api_key = api_key.strip() if api_key and api_key.strip() else None
        self.timeout_seconds = timeout_seconds
        self.answer_relevancy_strictness = answer_relevancy_strictness
        self.temperature = temperature
        self._faithfulness_metric = faithfulness_metric
        self._relevancy_metric = relevancy_metric
        self._citation_metric = citation_metric
        self._redactor = AITraceRedactor()

    def _ensure_metrics(self) -> tuple[Any, Any, Any]:
        """Lazily initialize RAGAS v0.4 collection metrics backed by LiteLLM and local EmbedderPort."""
        if (
            self._faithfulness_metric is not None
            and self._relevancy_metric is not None
            and self._citation_metric is not None
        ):
            return self._faithfulness_metric, self._relevancy_metric, self._citation_metric

        try:
            import instructor
            import litellm
            from ragas.embeddings.base import BaseRagasEmbedding
            from ragas.llms import llm_factory
            from ragas.metrics.collections import (
                AnswerRelevancy,
                DomainSpecificRubrics,
                Faithfulness,
            )
        except ImportError as exc:
            raise SemanticJudgeOperationalError(
                SemanticErrorCategory.CONFIGURATION_ERROR,
                "ragas dev dependency group is required for live RagasSemanticJudgeAdapter execution",
            ) from exc

        embedder = self._embedder

        class _FastEmbedRagasEmbedding(BaseRagasEmbedding):
            """Bridges local EmbedderPort dense vectors into RAGAS BaseRagasEmbedding."""

            def embed_text(self, text: str, **kwargs: Any) -> list[float]:
                _ = kwargs
                return embedder.embed_dense([text])[0]

            async def aembed_text(self, text: str, **kwargs: Any) -> list[float]:
                _ = kwargs
                return embedder.embed_dense([text])[0]

        client = instructor.from_litellm(litellm.acompletion)
        llm_kwargs: dict[str, Any] = {
            "provider": _extract_provider_name(self.judge_model_id),
            "client": client,
            "adapter": "litellm",
            "temperature": self.temperature,
            "drop_params": True,
            "timeout": self.timeout_seconds,
        }
        if self._api_key is not None:
            llm_kwargs["api_key"] = self._api_key

        evaluator_llm = llm_factory(self.judge_model_id, **llm_kwargs)
        ragas_embeddings = _FastEmbedRagasEmbedding()

        if self._faithfulness_metric is None:
            self._faithfulness_metric = Faithfulness(llm=evaluator_llm)
        if self._relevancy_metric is None:
            self._relevancy_metric = AnswerRelevancy(
                llm=evaluator_llm,
                embeddings=ragas_embeddings,
                strictness=self.answer_relevancy_strictness,
            )
        if self._citation_metric is None:
            self._citation_metric = DomainSpecificRubrics(
                llm=evaluator_llm,
                rubrics=_CITATION_RUBRICS,
                name="citation_consistency",
            )
        return self._faithfulness_metric, self._relevancy_metric, self._citation_metric

    def _translate_exception(self, exc: Exception) -> SemanticJudgeOperationalError:
        """Translate raw RAGAS/LiteLLM/transport exceptions into scrubbed operational errors."""
        if isinstance(exc, SemanticJudgeOperationalError):
            return exc
        msg = self._redactor.scrub_text(str(exc))
        lowered = msg.lower()
        if isinstance(exc, TimeoutError) or "timeout" in lowered or "timed out" in lowered:
            return SemanticJudgeOperationalError(
                SemanticErrorCategory.JUDGE_TIMEOUT,
                f"Semantic judge timed out after {self.timeout_seconds}s: {msg}",
            )
        if "429" in lowered or "rate limit" in lowered or "ratelimit" in lowered:
            return SemanticJudgeOperationalError(
                SemanticErrorCategory.JUDGE_RATE_LIMIT,
                f"Semantic judge rate limit exceeded: {msg}",
            )
        return SemanticJudgeOperationalError(
            SemanticErrorCategory.JUDGE_PROVIDER_ERROR,
            f"Semantic judge provider error: {msg}",
        )

    async def _score_async(self, sample: SemanticJudgeInput) -> SemanticMetricScores:
        faith_metric, rel_metric, cit_metric = self._ensure_metrics()
        context_texts = [c.text for c in sample.retrieved_contexts]

        raw_faith = await asyncio.wait_for(
            faith_metric.ascore(
                user_input=sample.query,
                response=sample.answer,
                retrieved_contexts=context_texts,
            ),
            timeout=self.timeout_seconds,
        )
        faithfulness = _validate_finite_float(raw_faith, "faithfulness")

        raw_rel = await asyncio.wait_for(
            rel_metric.ascore(
                user_input=sample.query,
                response=sample.answer,
            ),
            timeout=self.timeout_seconds,
        )
        answer_relevance = _validate_finite_float(raw_rel, "answer_relevance", clamp_unit=True)

        context_ids = {c.chunk_id for c in sample.retrieved_contexts}
        if not sample.citations or any(c.chunk_id not in context_ids for c in sample.citations):
            citation_consistency = 0.0
        else:
            cited_ids = [c.chunk_id for c in sample.citations]
            labeled_contexts = [f"[{c.chunk_id}] {c.text}" for c in sample.retrieved_contexts]
            annotated_response = f"{sample.answer}\n\nCited chunk_ids: {', '.join(cited_ids)}"
            raw_cit = await asyncio.wait_for(
                cit_metric.ascore(
                    user_input=sample.query,
                    response=annotated_response,
                    retrieved_contexts=labeled_contexts,
                ),
                timeout=self.timeout_seconds,
            )
            citation_consistency = _normalize_rubric_score(raw_cit)

        return SemanticMetricScores(
            faithfulness=faithfulness,
            answer_relevance=answer_relevance,
            citation_consistency=citation_consistency,
        )

    def score_case(self, sample: SemanticJudgeInput) -> JudgeScoringResult:
        """Score a grounded RAG answer using RAGAS v0.4 metrics.

        Args:
            sample: Validated query, answer, retrieved contexts, and citations.

        Returns:
            JudgeScoringResult with normalized [0.0, 1.0] metric scores and latency.

        Raises:
            SemanticJudgeOperationalError: On timeout, rate limit, provider error, or
                malformed/non-finite judge output.
        """
        start = time.perf_counter()
        try:
            scores = asyncio.run(self._score_async(sample))
        except Exception as exc:
            raise self._translate_exception(exc) from exc
        latency_ms = round((time.perf_counter() - start) * 1000, 3)
        return JudgeScoringResult(scores=scores, latency_ms=latency_ms, estimated_cost_usd=0.0)
