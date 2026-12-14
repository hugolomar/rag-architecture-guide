"""Domain orchestrator coordinating authentication, retrieval, and generation.

Implements the central query application service that executes:
1. Token validation and caller context resolution (TokenValidatorPort).
2. Security-trimmed hybrid vector retrieval (RetrievalPort).
3. Prompt assembly (PromptBuilder), gateway synthesis (GenerationPort), and
   deterministic citation verification (finalize_grounded_synthesis).
4. Non-blocking semantic AI trace emission (AIObservabilityPort).
"""

import time
import uuid

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from src.domain.ai_traces import (
    AuditDecisionItem,
    RetrievedChunkTraceItem,
    SemanticQueryTrace,
)
from src.domain.enums import BehaviorEnum
from src.domain.governance import (
    PromptBuilder,
    finalize_grounded_synthesis,
    prioritize_current_evidence,
    resolve_behavior,
)
from src.domain.ports.ai_observability import AIObservabilityPort
from src.domain.ports.generation import GenerationPort
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.prompt_registry import PromptRegistryPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.prompts import (
    DEFAULT_PROMPT_NAME,
    DEFAULT_SYNTHESIS_PROMPT_TEMPLATE,
    PromptStage,
    build_fallback_template,
)
from src.domain.queries import (
    CallerContext,
    GenerationResult,
    ModelCompletionStatus,
    ModelInvocationMetadata,
    RetrievedChunk,
)


def _resolve_trace_id(explicit_trace_id: str) -> str:
    """Return a valid 32-hex trace identifier from explicit input, active span, or fallback."""
    if len(explicit_trace_id) == 32 and all(c in "0123456789abcdef" for c in explicit_trace_id):
        return explicit_trace_id
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        return format(ctx.trace_id, "032x")
    return uuid.uuid4().hex


def _to_trace_chunks(evidence: list[RetrievedChunk]) -> list[RetrievedChunkTraceItem]:
    """Convert authorized chunks into identifier-only trace items without body text."""
    return [
        RetrievedChunkTraceItem(
            doc_id=chunk.doc_id,
            chunk_id=chunk.chunk_id,
            rank=index,
            score=chunk.score,
            status=chunk.status,
            department=chunk.department,
            classification=chunk.classification,
        )
        for index, chunk in enumerate(evidence, start=1)
    ]


def _skipped_invocation() -> ModelInvocationMetadata:
    """Build invocation metadata when deterministic pre-synthesis skips the LLM."""
    return ModelInvocationMetadata(
        provider="none",
        model_id="none",
        latency_ms=0.0,
        completion_status=ModelCompletionStatus.SKIPPED,
    )


class QueryOrchestrator:
    """Coordinates authentication, retrieval, synthesis, and AI tracing for queries."""

    def __init__(
        self,
        token_validator: TokenValidatorPort,
        retriever: RetrievalPort,
        generator: GenerationPort,
        tracer: trace.Tracer | None = None,
        ai_observer: AIObservabilityPort | None = None,
        prompt_registry: PromptRegistryPort | None = None,
        prompt_name: str = DEFAULT_PROMPT_NAME,
        prompt_stage: PromptStage = PromptStage.PRODUCTION,
    ) -> None:
        """Initialize the orchestrator with abstract domain ports.

        Args:
            token_validator: Behavioral port for JWT token validation.
            retriever: Behavioral port for security-trimmed hybrid retrieval.
            generator: Behavioral port for pure model-gateway synthesis.
            tracer: Optional OpenTelemetry tracer for emitting stage child spans.
            ai_observer: Optional semantic AI observability port.
            prompt_registry: Optional governed prompt registry port.
            prompt_name: Target prompt name resolved from the registry.
            prompt_stage: Target environment stage label for prompt resolution.
        """
        self.token_validator = token_validator
        self.retriever = retriever
        self.generator = generator
        self._tracer: trace.Tracer = tracer or trace.get_tracer("rag-query-api")
        self._ai_observer = ai_observer
        self._prompt_registry = prompt_registry
        self._prompt_name = prompt_name
        self._prompt_stage = prompt_stage

    def _emit_ai_trace(self, trace_payload: SemanticQueryTrace) -> None:
        """Emit semantic trace non-blockingly when an AI observer is configured."""
        if self._ai_observer is None:
            return
        try:
            self._ai_observer.record_query_trace(trace_payload)
        except Exception:
            return None

    def execute(
        self,
        query: str,
        bearer_token: str,
        top_k: int = 3,
    ) -> GenerationResult:
        """Execute the governed query pipeline end-to-end.

        Args:
            query: Natural language inquiry.
            bearer_token: Encoded authorization bearer token.
            top_k: Maximum candidate chunks to retrieve.

        Returns:
            GenerationResult containing answer text, governed behavior, and citations.

        Raises:
            AuthenticationError: When bearer token validation fails.
        """
        result, _ = self.execute_with_context(
            query=query,
            bearer_token=bearer_token,
            top_k=top_k,
        )
        return result

    def execute_with_context(
        self,
        query: str,
        bearer_token: str,
        top_k: int = 3,
        *,
        trace_id: str = "",
        request_id: str = "",
    ) -> tuple[GenerationResult, CallerContext]:
        """Execute the governed query pipeline and return both result and verified context.

        Args:
            query: Natural language inquiry.
            bearer_token: Encoded authorization bearer token.
            top_k: Maximum candidate chunks to retrieve.
            trace_id: Optional 32-hex OpenTelemetry trace identifier for cross-plane correlation.
            request_id: Optional HTTP request correlation identifier.

        Returns:
            Tuple of (GenerationResult, CallerContext) for audit correlation.

        Raises:
            AuthenticationError: When bearer token validation fails.
        """
        start_time = time.perf_counter()
        resolved_trace_id = _resolve_trace_id(trace_id)
        resolved_request_id = request_id or "internal"

        # 1. Authoritative Identity Resolution
        with self._tracer.start_as_current_span(
            "query.identity_validation",
            record_exception=False,
        ) as id_span:
            try:
                caller_context = self.token_validator.validate_token(bearer_token)
            except Exception:
                id_span.set_status(Status(StatusCode.ERROR))
                raise
            caller_entitled = len(caller_context.groups) > 0
            id_span.set_attribute("entitled", caller_entitled)
            id_span.set_attribute("group_count", len(caller_context.groups))

        if not caller_entitled:
            pre_behavior = resolve_behavior(caller_entitled=False, evidence=[])
            deny_result = GenerationResult(
                answer="Access denied: you do not hold an applicable entitlement for this service.",
                behavior=pre_behavior,
                citations=[],
            )
            self._emit_ai_trace(
                SemanticQueryTrace(
                    trace_id=resolved_trace_id,
                    request_id=resolved_request_id,
                    user_id=caller_context.user_id,
                    query_text=query,
                    retrieved_chunks=[],
                    audit_events=[
                        AuditDecisionItem(
                            stage="query.identity_validation",
                            reason="no_entitled_groups",
                        )
                    ],
                    model_invocation=_skipped_invocation(),
                    response_answer=deny_result.answer,
                    cited_chunk_ids=[],
                    behavior=deny_result.behavior,
                    total_latency_ms=round((time.perf_counter() - start_time) * 1000, 2),
                )
            )
            return deny_result, caller_context

        # 2. Security-Trimmed Hybrid Retrieval
        with self._tracer.start_as_current_span(
            "query.retrieval",
            record_exception=False,
        ) as ret_span:
            ret_span.set_attribute("top_k", top_k)
            try:
                evidence = self.retriever.retrieve(
                    query=query,
                    caller_groups=set(caller_context.groups),
                    top_k=top_k,
                )
            except Exception:
                ret_span.set_status(Status(StatusCode.ERROR))
                raise
            ret_span.set_attribute("candidate_count", len(evidence))
            ret_span.set_attribute("doc_ids", sorted({chunk.doc_id for chunk in evidence}))

        # 3. Order current documents ahead of superseded/deprecated
        evidence = prioritize_current_evidence(evidence)
        trace_chunks = _to_trace_chunks(evidence)

        # 4. Deterministic Pre-Synthesis Behavior Resolution
        behavior = resolve_behavior(
            caller_entitled=caller_entitled,
            evidence=evidence,
        )

        if behavior == BehaviorEnum.ABSTAIN:
            abstain_result = GenerationResult(
                answer="I do not have enough information to answer this inquiry based on verified documentation.",
                behavior=BehaviorEnum.ABSTAIN,
                citations=[],
            )
            self._emit_ai_trace(
                SemanticQueryTrace(
                    trace_id=resolved_trace_id,
                    request_id=resolved_request_id,
                    user_id=caller_context.user_id,
                    query_text=query,
                    retrieved_chunks=[],
                    audit_events=[
                        AuditDecisionItem(
                            stage="query.retrieval",
                            reason="zero_authorized_chunks",
                        )
                    ],
                    model_invocation=_skipped_invocation(),
                    response_answer=abstain_result.answer,
                    cited_chunk_ids=[],
                    behavior=abstain_result.behavior,
                    total_latency_ms=round((time.perf_counter() - start_time) * 1000, 2),
                )
            )
            return abstain_result, caller_context

        # 5. Governed Prompt Resolution, Assembly & Pure Gateway Synthesis
        with self._tracer.start_as_current_span(
            "query.prompt_resolution",
            record_exception=False,
        ) as prompt_span:
            if self._prompt_registry is not None:
                try:
                    template = self._prompt_registry.resolve_prompt(
                        self._prompt_name, self._prompt_stage
                    )
                except Exception:
                    template = build_fallback_template(
                        stage=self._prompt_stage,
                        reason="unreachable",
                        name=self._prompt_name,
                    )
            else:
                template = DEFAULT_SYNTHESIS_PROMPT_TEMPLATE

            prompt_span.set_attribute("prompt.name", template.name)
            prompt_span.set_attribute("prompt.stage", template.stage.value)
            prompt_span.set_attribute("prompt.source", template.source.value)
            prompt_span.set_attribute(
                "prompt.version",
                template.version if template.version is not None else -1,
            )

        assembled_prompt = PromptBuilder.assemble(
            template,
            query,
            evidence,
        )

        with self._tracer.start_as_current_span(
            "query.generation",
            record_exception=False,
        ) as gen_span:
            try:
                raw_synthesis = self.generator.generate(
                    prompt=assembled_prompt,
                    user_id=caller_context.user_id,
                )
            except TimeoutError:
                gen_span.set_status(Status(StatusCode.ERROR))
                self._emit_ai_trace(
                    SemanticQueryTrace(
                        trace_id=resolved_trace_id,
                        request_id=resolved_request_id,
                        user_id=caller_context.user_id,
                        query_text=query,
                        retrieved_chunks=trace_chunks,
                        audit_events=[
                            AuditDecisionItem(
                                stage="query.generation",
                                reason="gateway_timeout",
                            )
                        ],
                        prompt_metadata=assembled_prompt.metadata,
                        assembled_system_prompt=assembled_prompt.system_message,
                        assembled_user_prompt=assembled_prompt.redacted_user_message,
                        model_invocation=ModelInvocationMetadata(
                            provider="unknown",
                            model_id="unknown",
                            latency_ms=round((time.perf_counter() - start_time) * 1000, 2),
                            completion_status=ModelCompletionStatus.TIMEOUT,
                        ),
                        response_answer="",
                        cited_chunk_ids=[],
                        behavior=BehaviorEnum.ABSTAIN,
                        total_latency_ms=round((time.perf_counter() - start_time) * 1000, 2),
                    )
                )
                raise
            except Exception:
                gen_span.set_status(Status(StatusCode.ERROR))
                self._emit_ai_trace(
                    SemanticQueryTrace(
                        trace_id=resolved_trace_id,
                        request_id=resolved_request_id,
                        user_id=caller_context.user_id,
                        query_text=query,
                        retrieved_chunks=trace_chunks,
                        audit_events=[
                            AuditDecisionItem(
                                stage="query.generation",
                                reason="gateway_provider_error",
                            )
                        ],
                        prompt_metadata=assembled_prompt.metadata,
                        assembled_system_prompt=assembled_prompt.system_message,
                        assembled_user_prompt=assembled_prompt.redacted_user_message,
                        model_invocation=ModelInvocationMetadata(
                            provider="unknown",
                            model_id="unknown",
                            latency_ms=round((time.perf_counter() - start_time) * 1000, 2),
                            completion_status=ModelCompletionStatus.PROVIDER_ERROR,
                        ),
                        response_answer="",
                        cited_chunk_ids=[],
                        behavior=BehaviorEnum.ABSTAIN,
                        total_latency_ms=round((time.perf_counter() - start_time) * 1000, 2),
                    )
                )
                raise

            generation_result, dropped_ids = finalize_grounded_synthesis(raw_synthesis, evidence)
            gen_span.set_attribute("behavior", generation_result.behavior.value)
            gen_span.set_attribute("citation_count", len(generation_result.citations))

        audit_events: list[AuditDecisionItem] = []
        if dropped_ids:
            audit_events.append(
                AuditDecisionItem(
                    stage="query.citation_verification",
                    reason="hallucinated_citations_dropped",
                )
            )

        self._emit_ai_trace(
            SemanticQueryTrace(
                trace_id=resolved_trace_id,
                request_id=resolved_request_id,
                user_id=caller_context.user_id,
                query_text=query,
                retrieved_chunks=trace_chunks,
                audit_events=audit_events,
                prompt_metadata=assembled_prompt.metadata,
                assembled_system_prompt=assembled_prompt.system_message,
                assembled_user_prompt=assembled_prompt.redacted_user_message,
                model_invocation=raw_synthesis.invocation,
                response_answer=generation_result.answer,
                cited_chunk_ids=[c.chunk_id for c in generation_result.citations],
                behavior=generation_result.behavior,
                total_latency_ms=round((time.perf_counter() - start_time) * 1000, 2),
            )
        )

        return generation_result, caller_context
