"""Domain orchestrator coordinating authentication, retrieval, and generation.

Implements the central query application service that executes:
1. Token validation and caller context resolution (TokenValidatorPort).
2. Security-trimmed hybrid vector retrieval (RetrievalPort).
3. Evidence-grounded generation and behavior resolution (GenerationPort).
"""

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from src.domain.enums import BehaviorEnum
from src.domain.governance import prioritize_current_evidence, resolve_behavior
from src.domain.ports.generation import GenerationPort
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.queries import CallerContext, GenerationResult


class QueryOrchestrator:
    """Coordinates authentication, retrieval, and generation for user queries."""

    def __init__(
        self,
        token_validator: TokenValidatorPort,
        retriever: RetrievalPort,
        generator: GenerationPort,
        tracer: trace.Tracer | None = None,
    ) -> None:
        """Initialize the orchestrator with abstract domain ports.

        Args:
            token_validator: Behavioral port for JWT token validation.
            retriever: Behavioral port for security-trimmed hybrid retrieval.
            generator: Behavioral port for grounded generative synthesis.
            tracer: Optional OpenTelemetry tracer for emitting stage child spans.
        """
        self.token_validator = token_validator
        self.retriever = retriever
        self.generator = generator
        self._tracer: trace.Tracer = tracer or trace.get_tracer("rag-query-api")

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
    ) -> tuple[GenerationResult, CallerContext]:
        """Execute the governed query pipeline and return both result and verified context.

        Args:
            query: Natural language inquiry.
            bearer_token: Encoded authorization bearer token.
            top_k: Maximum candidate chunks to retrieve.

        Returns:
            Tuple of (GenerationResult, CallerContext) for audit correlation.

        Raises:
            AuthenticationError: When bearer token validation fails.
        """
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
            return (
                GenerationResult(
                    answer="Access denied: you do not hold an applicable entitlement for this service.",
                    behavior=pre_behavior,
                    citations=[],
                ),
                caller_context,
            )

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

        # 4. Deterministic Pre-Synthesis Behavior Resolution
        behavior = resolve_behavior(
            caller_entitled=caller_entitled,
            evidence=evidence,
        )

        if behavior == BehaviorEnum.ABSTAIN:
            return (
                GenerationResult(
                    answer="I do not have enough information to answer this inquiry based on verified documentation.",
                    behavior=BehaviorEnum.ABSTAIN,
                    citations=[],
                ),
                caller_context,
            )

        # 5. Evidence-Grounded Synthesis (ground_answer, synthesis abstain, or clarify)
        with self._tracer.start_as_current_span(
            "query.generation",
            record_exception=False,
        ) as gen_span:
            try:
                generation_result = self.generator.generate(
                    query=query,
                    context=evidence,
                    user_id=caller_context.user_id,
                )
            except Exception:
                gen_span.set_status(Status(StatusCode.ERROR))
                raise
            gen_span.set_attribute("behavior", generation_result.behavior.value)
            gen_span.set_attribute("citation_count", len(generation_result.citations))

        return generation_result, caller_context
