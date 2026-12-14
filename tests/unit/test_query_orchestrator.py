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
from src.domain.prompts import AssembledPrompt
from src.domain.queries import (
    CallerContext,
    GatewaySynthesisResult,
    ModelCompletionStatus,
    ModelInvocationMetadata,
    RetrievedChunk,
)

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
    """Stub generation returning controlled raw synthesis and behaviors."""

    def __init__(self, default_behavior: BehaviorEnum = BehaviorEnum.GROUND_ANSWER) -> None:
        self.default_behavior = default_behavior

    def generate(
        self,
        prompt: AssembledPrompt,
        user_id: str,
    ) -> GatewaySynthesisResult:
        _ = user_id
        invocation = ModelInvocationMetadata(
            provider="mock",
            model_id="mock",
            latency_ms=1.0,
            completion_status=ModelCompletionStatus.SUCCESS,
        )
        if not prompt.context:
            return GatewaySynthesisResult(
                answer="No relevant evidence found.",
                behavior=BehaviorEnum.ABSTAIN,
                cited_chunk_ids=[],
                invocation=invocation,
            )
        return GatewaySynthesisResult(
            answer="Grounded synthesis based on evidence.",
            behavior=self.default_behavior,
            cited_chunk_ids=[c.chunk_id for c in prompt.context],
            invocation=invocation,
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


# ==========================================
# SEMANTIC AI TRACE EMISSION
# ==========================================


def test_orchestrator_emits_semantic_trace_for_grounded_and_clarify_outcomes() -> None:
    """Orchestrator emits correlated SemanticQueryTrace with chunk-omitted user prompt."""
    from src.domain.ai_traces import SemanticQueryTrace
    from src.domain.ports.ai_observability import AIObservabilityPort
    from src.orchestration.query_orchestrator import QueryOrchestrator

    recorded: list[SemanticQueryTrace] = []

    class _Recorder(AIObservabilityPort):
        def record_query_trace(self, trace_payload: SemanticQueryTrace) -> None:
            recorded.append(trace_payload)

        def flush_and_shutdown(self) -> None:
            return None

    chunk = RetrievedChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text="Secret internal deployment details.",
        score=0.95,
        allowed_groups=[IdPGroup.ENGINEERING_CORE],
        status=LifecycleStatus.CURRENT,
        department=Department.ENGINEERING,
        classification=Classification.INTERNAL,
    )

    for expected_behavior in (BehaviorEnum.GROUND_ANSWER, BehaviorEnum.CLARIFY):
        recorded.clear()
        orchestrator = QueryOrchestrator(
            token_validator=StubTokenValidator(),
            retriever=StubRetrievalPort(chunks=[chunk]),
            generator=StubGenerationPort(default_behavior=expected_behavior),
            ai_observer=_Recorder(),
        )
        orchestrator.execute_with_context(
            query="How is deployment configured?",
            bearer_token="Bearer valid",
            trace_id="0123456789abcdef0123456789abcdef",
            request_id="req-999",
        )
        assert len(recorded) == 1
        trace_item = recorded[0]
        assert trace_item.trace_id == "0123456789abcdef0123456789abcdef"
        assert trace_item.request_id == "req-999"
        assert trace_item.behavior == expected_behavior
        assert trace_item.model_invocation.completion_status == ModelCompletionStatus.SUCCESS
        assert trace_item.assembled_user_prompt is not None
        assert "Secret internal deployment details" not in trace_item.assembled_user_prompt
        assert "[CHUNK_TEXT_OMITTED]" in trace_item.assembled_user_prompt


def test_orchestrator_emits_semantic_trace_for_deny_access_and_pre_synthesis_abstain() -> None:
    """Early deny_access and empty-retrieval abstain emit traces with SKIPPED model status."""
    from src.domain.ai_traces import SemanticQueryTrace
    from src.domain.ports.ai_observability import AIObservabilityPort
    from src.orchestration.query_orchestrator import QueryOrchestrator

    recorded: list[SemanticQueryTrace] = []

    class _Recorder(AIObservabilityPort):
        def record_query_trace(self, trace_payload: SemanticQueryTrace) -> None:
            recorded.append(trace_payload)

        def flush_and_shutdown(self) -> None:
            return None

    # 1. deny_access
    deny_orch = QueryOrchestrator(
        token_validator=StubTokenValidator(context=CallerContext(user_id="guest-1", groups=set())),
        retriever=StubRetrievalPort(),
        generator=StubGenerationPort(),
        ai_observer=_Recorder(),
    )
    deny_orch.execute_with_context(
        query="Restricted?",
        bearer_token="Bearer valid",
        trace_id="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        request_id="req-deny",
    )
    assert recorded[0].behavior == BehaviorEnum.DENY_ACCESS
    assert recorded[0].model_invocation.completion_status == ModelCompletionStatus.SKIPPED
    assert recorded[0].prompt_metadata is None

    # 2. pre-synthesis abstain
    abstain_orch = QueryOrchestrator(
        token_validator=StubTokenValidator(),
        retriever=StubRetrievalPort(chunks=[]),
        generator=StubGenerationPort(),
        ai_observer=_Recorder(),
    )
    abstain_orch.execute_with_context(
        query="Unknown?",
        bearer_token="Bearer valid",
        trace_id="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        request_id="req-abstain",
    )
    assert recorded[1].behavior == BehaviorEnum.ABSTAIN
    assert recorded[1].model_invocation.completion_status == ModelCompletionStatus.SKIPPED


@pytest.mark.parametrize(
    ("exc_cls", "expected_status"),
    [
        (TimeoutError, ModelCompletionStatus.TIMEOUT),
        ("GenerationProviderError", ModelCompletionStatus.PROVIDER_ERROR),
    ],
)
def test_orchestrator_emits_trace_on_generation_failure_and_reraises(
    exc_cls: object,
    expected_status: ModelCompletionStatus,
) -> None:
    """Generation TimeoutError and GenerationProviderError still record semantic trace before re-raising."""
    from src.domain.ai_traces import SemanticQueryTrace
    from src.domain.exceptions import GenerationProviderError
    from src.domain.ports.ai_observability import AIObservabilityPort
    from src.orchestration.query_orchestrator import QueryOrchestrator

    target_exc = GenerationProviderError if exc_cls == "GenerationProviderError" else TimeoutError
    recorded: list[SemanticQueryTrace] = []

    class _Recorder(AIObservabilityPort):
        def record_query_trace(self, trace_payload: SemanticQueryTrace) -> None:
            recorded.append(trace_payload)

        def flush_and_shutdown(self) -> None:
            return None

    class _FailingGen(GenerationPort):
        def generate(self, prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult:
            _ = (prompt, user_id)
            raise target_exc("gateway failure")

    chunk = RetrievedChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text="Body",
        score=0.9,
        allowed_groups=[IdPGroup.ENGINEERING_CORE],
        status=LifecycleStatus.CURRENT,
        department=Department.ENGINEERING,
        classification=Classification.INTERNAL,
    )
    orch = QueryOrchestrator(
        token_validator=StubTokenValidator(),
        retriever=StubRetrievalPort(chunks=[chunk]),
        generator=_FailingGen(),
        ai_observer=_Recorder(),
    )
    with pytest.raises(target_exc, match="gateway failure"):
        orch.execute_with_context(
            query="Question?",
            bearer_token="Bearer valid",
            trace_id="cccccccccccccccccccccccccccccccc",
            request_id="req-err",
        )
    assert len(recorded) == 1
    assert recorded[0].model_invocation.completion_status == expected_status


def test_orchestrator_resolves_governed_prompt_and_emits_clean_prompt_span() -> None:
    """Orchestrator calls PromptRegistryPort and emits query.prompt_resolution without text leaks."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from src.domain.ports.prompt_registry import PromptRegistryPort
    from src.domain.prompts import GovernedPromptTemplate, PromptSource, PromptStage
    from src.orchestration.query_orchestrator import QueryOrchestrator

    class _StubPromptRegistry(PromptRegistryPort):
        def __init__(self) -> None:
            self.calls: list[tuple[str, PromptStage]] = []

        def resolve_prompt(self, name: str, stage: PromptStage) -> GovernedPromptTemplate:
            self.calls.append((name, stage))
            return GovernedPromptTemplate(
                name=name,
                version=5,
                stage=stage,
                source=PromptSource.REMOTE,
                system_template="Remote system v5",
                user_template="Q: {{query}}\nE: {{evidence}}",
            )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test-prompt-span")

    registry = _StubPromptRegistry()
    chunk = RetrievedChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text="Internal chunk body.",
        score=0.95,
        allowed_groups=[IdPGroup.ENGINEERING_CORE],
        status=LifecycleStatus.CURRENT,
        department=Department.ENGINEERING,
        classification=Classification.INTERNAL,
    )
    orch = QueryOrchestrator(
        token_validator=StubTokenValidator(),
        retriever=StubRetrievalPort(chunks=[chunk]),
        generator=StubGenerationPort(),
        tracer=tracer,
        prompt_registry=registry,
        prompt_name="rag-synthesis",
        prompt_stage=PromptStage.STAGING,
    )

    orch.execute(query="Unique query phrase", bearer_token="Bearer valid")

    assert registry.calls == [("rag-synthesis", PromptStage.STAGING)]
    spans = {s.name: s for s in exporter.get_finished_spans()}
    prompt_span = spans["query.prompt_resolution"]
    attrs = dict(prompt_span.attributes or {})
    assert attrs["prompt.name"] == "rag-synthesis"
    assert attrs["prompt.stage"] == "staging"
    assert attrs["prompt.source"] == "remote"
    assert attrs["prompt.version"] == 5
    assert "Unique query phrase" not in str(attrs)
    assert "Remote system v5" not in str(attrs)
    provider.shutdown()
