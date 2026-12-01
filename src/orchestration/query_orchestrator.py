"""Domain orchestrator coordinating authentication, retrieval, and generation.

Implements the central query application service that executes:
1. Token validation and caller context resolution (TokenValidatorPort).
2. Security-trimmed hybrid vector retrieval (RetrievalPort).
3. Evidence-grounded generation and behavior resolution (GenerationPort).
"""

from src.domain.enums import BehaviorEnum, LifecycleStatus
from src.domain.governance import resolve_behavior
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
    ) -> None:
        """Initialize the orchestrator with abstract domain ports.

        Args:
            token_validator: Behavioral port for JWT token validation.
            retriever: Behavioral port for security-trimmed hybrid retrieval.
            generator: Behavioral port for grounded generative synthesis.
        """
        self.token_validator = token_validator
        self.retriever = retriever
        self.generator = generator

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
        caller_context = self.token_validator.validate_token(bearer_token)
        caller_entitled = len(caller_context.groups) > 0

        # 2. Security-Trimmed Hybrid Retrieval
        evidence = self.retriever.retrieve(
            query=query,
            caller_groups=set(caller_context.groups),
            top_k=top_k,
        )

        # 3. Order current documents ahead of superseded/deprecated (FR-014)
        evidence = sorted(
            evidence,
            key=lambda c: (
                0 if c.status == LifecycleStatus.CURRENT else 1,
                -c.score,
            ),
        )

        # 4. Deterministic Behavior Resolution (FR-015)
        behavior = resolve_behavior(
            caller_entitled=caller_entitled,
            evidence=evidence,
        )

        if behavior == BehaviorEnum.DENY_ACCESS:
            return (
                GenerationResult(
                    answer="Access denied: you do not hold an applicable entitlement for this service.",
                    behavior=BehaviorEnum.DENY_ACCESS,
                    citations=[],
                ),
                caller_context,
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

        if behavior == BehaviorEnum.CLARIFY:
            return (
                GenerationResult(
                    answer="Multiple conflicting active policies exist for this topic. Which notification are you inquiring about?",
                    behavior=BehaviorEnum.CLARIFY,
                    citations=[],
                ),
                caller_context,
            )

        # 5. Evidence-Grounded Generative Answering (GROUND_ANSWER)
        generation_result = self.generator.generate(
            query=query,
            context=evidence,
            user_id=caller_context.user_id,
        )

        return generation_result, caller_context
