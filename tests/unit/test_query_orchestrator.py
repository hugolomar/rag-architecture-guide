"""Unit tests for the query orchestrator application service.

Verifies end-to-end orchestration across authentication, security-trimmed
retrieval, grounded generation, and behavior resolution using mock ports.
"""

import pytest

from src.domain.enums import (
    BehaviorEnum,
    Classification,
    Department,
    IdPGroup,
    LifecycleStatus,
)
from src.domain.exceptions import AuthenticationError
from src.domain.ports.generation import GenerationPort
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.retrieval import RetrievalPort
from src.domain.queries import CallerContext, Citation, GenerationResult, RetrievedChunk

pytestmark = pytest.mark.unit


# ==========================================
# TEST DOUBLES FOR PORTS
# ==========================================


class StubTokenValidator(TokenValidatorPort):
    """Stub validator returning preconfigured caller context or raising."""

    def __init__(self, context: CallerContext | None = None, should_fail: bool = False) -> None:
        self.context = context or CallerContext(
            user_id="user-123",
            groups={IdPGroup.ALL_EMPLOYEES, IdPGroup.ENGINEERING_CORE},
        )
        self.should_fail = should_fail

    def validate_token(self, token: str) -> CallerContext:
        if self.should_fail or not token:
            raise AuthenticationError("Invalid or missing token")
        return self.context


class StubRetrievalPort(RetrievalPort):
    """Stub retrieval returning controlled evidence chunks."""

    def __init__(self, chunks: list[RetrievedChunk] | None = None) -> None:
        self.chunks = chunks if chunks is not None else []
        self.last_caller_groups: set[IdPGroup] | None = None

    def retrieve(
        self,
        query: str,
        caller_groups: set[IdPGroup],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        self.last_caller_groups = caller_groups
        return self.chunks[:top_k]


class StubGenerationPort(GenerationPort):
    """Stub generation returning controlled answers and behaviors."""

    def __init__(self, default_behavior: BehaviorEnum = BehaviorEnum.GROUND_ANSWER) -> None:
        self.default_behavior = default_behavior

    def generate(
        self,
        query: str,
        context: list[RetrievedChunk],
        user_id: str,
    ) -> GenerationResult:
        if not context:
            return GenerationResult(
                answer="No relevant evidence found.",
                behavior=BehaviorEnum.ABSTAIN,
                citations=[],
            )
        return GenerationResult(
            answer="Grounded synthesis based on evidence.",
            behavior=self.default_behavior,
            citations=[Citation(doc_id=c.doc_id, chunk_id=c.chunk_id) for c in context],
        )


# ==========================================
# ORCHESTRATION HAPPY PATH & BEHAVIORS
# ==========================================


def test_orchestrator_ground_answer_flow() -> None:
    """Verify standard happy path flow returning ground_answer with citations."""
    from src.orchestration.query_orchestrator import QueryOrchestrator

    chunk = RetrievedChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text="Docker deployment policy details.",
        score=0.95,
        allowed_groups=[IdPGroup.ENGINEERING_CORE],
        status=LifecycleStatus.CURRENT,
        department=Department.ENGINEERING,
        classification=Classification.INTERNAL,
    )

    validator = StubTokenValidator()
    retriever = StubRetrievalPort(chunks=[chunk])
    generator = StubGenerationPort(default_behavior=BehaviorEnum.GROUND_ANSWER)

    orchestrator = QueryOrchestrator(
        token_validator=validator,
        retriever=retriever,
        generator=generator,
    )

    result = orchestrator.execute(
        query="What is the deployment policy?",
        bearer_token="Bearer valid.token.here",
        top_k=3,
    )

    assert result.behavior == BehaviorEnum.GROUND_ANSWER
    assert len(result.citations) == 1
    assert result.citations[0].doc_id == "DOC-ENG-001"
    assert retriever.last_caller_groups == {"all-employees", "engineering-core"}


def test_orchestrator_abstain_on_empty_retrieval() -> None:
    """Verify orchestrator abstains when no evidence is returned."""
    from src.orchestration.query_orchestrator import QueryOrchestrator

    validator = StubTokenValidator()
    retriever = StubRetrievalPort(chunks=[])
    generator = StubGenerationPort()

    orchestrator = QueryOrchestrator(
        token_validator=validator,
        retriever=retriever,
        generator=generator,
    )

    result = orchestrator.execute(
        query="Topic not in corpus",
        bearer_token="Bearer valid.token",
    )

    assert result.behavior == BehaviorEnum.ABSTAIN
    assert len(result.citations) == 0


def test_orchestrator_rejects_unauthenticated_requests() -> None:
    """Verify orchestrator raises AuthenticationError on invalid credentials."""
    from src.orchestration.query_orchestrator import QueryOrchestrator

    validator = StubTokenValidator(should_fail=True)
    retriever = StubRetrievalPort()
    generator = StubGenerationPort()

    orchestrator = QueryOrchestrator(
        token_validator=validator,
        retriever=retriever,
        generator=generator,
    )

    with pytest.raises(AuthenticationError, match="Invalid or missing token"):
        orchestrator.execute(query="Any query", bearer_token="")


def test_orchestrator_delegates_tied_current_docs_to_generator_instead_of_domain_clarify() -> None:
    """Verify tied scores across distinct current documents do not short-circuit in domain."""
    from src.orchestration.query_orchestrator import QueryOrchestrator

    chunks = [
        RetrievedChunk(
            chunk_id="DOC-ENG-012#c0",
            doc_id="DOC-ENG-012",
            text="Resource constraints guidance.",
            score=0.5,
            allowed_groups=[IdPGroup.ENGINEERING_CORE],
            status=LifecycleStatus.CURRENT,
            department=Department.ENGINEERING,
            classification=Classification.INTERNAL,
        ),
        RetrievedChunk(
            chunk_id="DOC-ENG-010#c0",
            doc_id="DOC-ENG-010",
            text="OverlayFS driver guidance.",
            score=0.5,
            allowed_groups=[IdPGroup.ENGINEERING_CORE],
            status=LifecycleStatus.CURRENT,
            department=Department.ENGINEERING,
            classification=Classification.INTERNAL,
        ),
    ]

    orchestrator = QueryOrchestrator(
        token_validator=StubTokenValidator(),
        retriever=StubRetrievalPort(chunks=chunks),
        generator=StubGenerationPort(default_behavior=BehaviorEnum.ABSTAIN),
    )

    result = orchestrator.execute(
        query="How do we configure Ceph storage?",
        bearer_token="Bearer valid.token",
        top_k=3,
    )

    assert result.behavior == BehaviorEnum.ABSTAIN


def test_orchestrator_denies_access_without_calling_retriever() -> None:
    """Verify orchestrator short-circuits to deny_access without invoking retrieval."""
    from src.orchestration.query_orchestrator import QueryOrchestrator

    validator = StubTokenValidator(
        context=CallerContext(user_id="user-no-groups", groups=set()),
    )
    retriever = StubRetrievalPort()
    generator = StubGenerationPort()

    orchestrator = QueryOrchestrator(
        token_validator=validator,
        retriever=retriever,
        generator=generator,
    )

    result = orchestrator.execute(
        query="What is the deployment policy?",
        bearer_token="Bearer valid.token.no-groups",
        top_k=3,
    )

    assert result.behavior == BehaviorEnum.DENY_ACCESS
    assert result.citations == []
    assert retriever.last_caller_groups is None


# ==========================================
# ORCHESTRATOR STAGE SPANS & DATA HYGIENE
# ==========================================


def test_orchestrator_emits_metadata_only_stage_child_spans() -> None:
    """Verify orchestrator emits correlated child spans without query text, tokens, or chunk bodies."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from src.orchestration.query_orchestrator import QueryOrchestrator

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test-orchestrator")

    secret_query = "Confidential user question about executive bonus 2026"
    secret_chunk_text = "Restricted body text that must never enter spans."
    chunk = RetrievedChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text=secret_chunk_text,
        score=0.95,
        allowed_groups=[IdPGroup.ENGINEERING_CORE],
        status=LifecycleStatus.CURRENT,
        department=Department.ENGINEERING,
        classification=Classification.INTERNAL,
    )

    orchestrator = QueryOrchestrator(
        token_validator=StubTokenValidator(),
        retriever=StubRetrievalPort(chunks=[chunk]),
        generator=StubGenerationPort(default_behavior=BehaviorEnum.GROUND_ANSWER),
        tracer=tracer,
    )

    with tracer.start_as_current_span("api.query", record_exception=False) as root_span:
        orchestrator.execute(
            query=secret_query,
            bearer_token="Bearer super-secret-jwt-token-xyz",
            top_k=3,
        )
        root_trace_id = root_span.get_span_context().trace_id

    finished = exporter.get_finished_spans()
    span_by_name = {s.name: s for s in finished}
    assert {
        "api.query",
        "query.identity_validation",
        "query.retrieval",
        "query.generation",
    }.issubset(span_by_name.keys())

    for stage_name in ("query.identity_validation", "query.retrieval", "query.generation"):
        child = span_by_name[stage_name]
        assert child.context is not None
        assert child.context.trace_id == root_trace_id
        serialized_attrs = str(dict(child.attributes or {}))
        assert secret_query not in serialized_attrs
        assert secret_chunk_text not in serialized_attrs
        assert "super-secret-jwt-token-xyz" not in serialized_attrs

    assert (span_by_name["query.retrieval"].attributes or {})["doc_ids"] == ("DOC-ENG-001",)
    assert (span_by_name["query.generation"].attributes or {})["behavior"] == "ground_answer"
    provider.shutdown()


def test_orchestrator_marks_failing_child_span_error_without_leaking_secrets() -> None:
    """Verify failing child span sets ERROR status without recording raw exception secrets."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.trace import StatusCode

    from src.domain.exceptions import RetrievalProviderError
    from src.orchestration.query_orchestrator import QueryOrchestrator

    class FailingRetriever(RetrievalPort):
        def retrieve(
            self,
            query: str,
            caller_groups: set[IdPGroup],
            top_k: int = 3,
        ) -> list[RetrievedChunk]:
            _ = (query, caller_groups, top_k)
            raise RetrievalProviderError("Qdrant down with api_key=secret-qdrant-999")

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test-orchestrator-err")

    orchestrator = QueryOrchestrator(
        token_validator=StubTokenValidator(),
        retriever=FailingRetriever(),
        generator=StubGenerationPort(),
        tracer=tracer,
    )

    with tracer.start_as_current_span("api.query", record_exception=False):
        with pytest.raises(RetrievalProviderError, match="Qdrant down"):
            orchestrator.execute(
                query="Any query",
                bearer_token="Bearer valid.token",
            )

    span_by_name = {s.name: s for s in exporter.get_finished_spans()}
    ret_span = span_by_name["query.retrieval"]
    assert ret_span.status.status_code == StatusCode.ERROR
    assert ret_span.events == ()
    provider.shutdown()
