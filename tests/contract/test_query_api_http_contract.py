"""HTTP contract tests for FastAPI /query and /healthz endpoints.

Verifies transport semantics, status codes, and governed response payloads
using TestClient plus deterministic in-memory orchestration doubles.
"""

from collections.abc import Iterator

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from src.api.dependencies import get_orchestrator
from src.api.main import app
from src.api.schemas import ErrorResponse, QueryResponse
from src.domain.enums import (
    BehaviorEnum,
    Classification,
    Department,
    IdPGroup,
    LifecycleStatus,
)
from src.domain.exceptions import GenerationProviderError, RetrievalProviderError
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
from src.orchestration.query_orchestrator import QueryOrchestrator

pytestmark = pytest.mark.contract


# ==========================================
# TEST FIXTURES & DOUBLES
# ==========================================


class MockTestTokenValidator(TokenValidatorPort):
    """Stub validator for HTTP contract tests."""

    def validate_token(self, token: str) -> CallerContext:
        clean = token.replace("Bearer ", "").strip()
        if clean == "valid-eng-token":
            return CallerContext(
                user_id="user-eng",
                groups={IdPGroup.ENGINEERING_CORE, IdPGroup.ALL_EMPLOYEES},
            )
        if clean == "valid-hr-token":
            return CallerContext(
                user_id="user-hr",
                groups={IdPGroup.PEOPLE_TEAM, IdPGroup.ALL_EMPLOYEES},
            )
        if clean == "valid-no-groups-token":
            return CallerContext(
                user_id="user-no-groups",
                groups=set(),
            )
        from src.domain.exceptions import AuthenticationError

        raise AuthenticationError("Invalid test bearer token")


class MockTestRetriever(RetrievalPort):
    """Stub retriever returning engineering evidence for engineering callers."""

    def retrieve(
        self,
        query: str,
        caller_groups: set[IdPGroup],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        _ = query
        if IdPGroup.ENGINEERING_CORE not in caller_groups:
            return []
        return [
            RetrievedChunk(
                chunk_id="DOC-ENG-001#c0",
                doc_id="DOC-ENG-001",
                text="Docker deployment standards and configurations.",
                score=0.91,
                allowed_groups=[IdPGroup.ENGINEERING_CORE],
                status=LifecycleStatus.CURRENT,
                department=Department.ENGINEERING,
                classification=Classification.INTERNAL,
            )
        ][:top_k]


class MockTestGenerator(GenerationPort):
    """Stub generator for contract assertions."""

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
                answer="No relevant documentation available.",
                behavior=BehaviorEnum.ABSTAIN,
                cited_chunk_ids=[],
                invocation=invocation,
            )
        return GatewaySynthesisResult(
            answer="Deployment is configured using standard compose files.",
            behavior=BehaviorEnum.GROUND_ANSWER,
            cited_chunk_ids=[prompt.context[0].chunk_id],
            invocation=invocation,
        )


@pytest.fixture
def test_client() -> Iterator[TestClient]:
    """Create TestClient with deterministic orchestration doubles."""
    orchestrator = QueryOrchestrator(
        token_validator=MockTestTokenValidator(),
        retriever=MockTestRetriever(),
        generator=MockTestGenerator(),
    )
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


# ==========================================
# QUERY HTTP CONTRACT TESTS
# ==========================================


def test_query_success_ground_answer(test_client: TestClient) -> None:
    """Verify 200 response contract for an authorized caller."""
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-eng-token"},
        json={"query": "How is the service rolled out?", "top_k": 3},
    )

    assert response.status_code == status.HTTP_200_OK
    payload = QueryResponse.model_validate(response.json())
    assert payload.behavior == BehaviorEnum.GROUND_ANSWER
    assert "Deployment" in payload.answer
    assert len(payload.citations) == 1
    assert payload.citations[0].doc_id == "DOC-ENG-001"
    assert len(payload.trace_id) == 32
    assert payload.latency_ms >= 0.0


def test_query_abstain_returns_200_with_empty_citations(test_client: TestClient) -> None:
    """Verify empty authorized evidence maps to HTTP 200 abstain with no citations."""
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-hr-token"},
        json={"query": "How is the service rolled out?", "top_k": 3},
    )

    assert response.status_code == status.HTTP_200_OK
    payload = QueryResponse.model_validate(response.json())
    assert payload.behavior == BehaviorEnum.ABSTAIN
    assert payload.citations == []
    assert payload.answer
    assert len(payload.trace_id) == 32
    assert payload.latency_ms >= 0.0


def test_query_deny_access_returns_200_with_empty_citations(test_client: TestClient) -> None:
    """Verify unentitled caller maps to governed HTTP 200 deny_access, not 403."""
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-no-groups-token"},
        json={"query": "How is the service rolled out?", "top_k": 3},
    )

    assert response.status_code == status.HTTP_200_OK
    payload = QueryResponse.model_validate(response.json())
    assert payload.behavior == BehaviorEnum.DENY_ACCESS
    assert payload.citations == []
    assert payload.answer
    assert len(payload.trace_id) == 32
    assert payload.latency_ms >= 0.0


def test_query_clarify_returns_200_with_empty_citations(test_client: TestClient) -> None:
    """Verify synthesis clarify outcome maps to governed HTTP 200 with no citations."""

    class ClarifyingGenerator(GenerationPort):
        def generate(
            self,
            prompt: AssembledPrompt,
            user_id: str,
        ) -> GatewaySynthesisResult:
            _ = (prompt, user_id)
            return GatewaySynthesisResult(
                answer="Could you clarify which deployment environment you mean?",
                behavior=BehaviorEnum.CLARIFY,
                cited_chunk_ids=[],
                invocation=ModelInvocationMetadata(
                    provider="mock",
                    model_id="mock",
                    latency_ms=1.0,
                    completion_status=ModelCompletionStatus.SUCCESS,
                ),
            )

    clarifying_orchestrator = QueryOrchestrator(
        token_validator=MockTestTokenValidator(),
        retriever=MockTestRetriever(),
        generator=ClarifyingGenerator(),
    )
    app.dependency_overrides[get_orchestrator] = lambda: clarifying_orchestrator
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-eng-token"},
        json={"query": "How is the service rolled out?", "top_k": 3},
    )

    assert response.status_code == status.HTTP_200_OK
    payload = QueryResponse.model_validate(response.json())
    assert payload.behavior == BehaviorEnum.CLARIFY
    assert payload.citations == []
    assert "clarify" in payload.answer.lower()
    assert len(payload.trace_id) == 32
    assert payload.latency_ms >= 0.0


def test_query_unauthorized_missing_token(test_client: TestClient) -> None:
    """Verify 401 Unauthorized when Authorization header is absent."""
    response = test_client.post("/query", json={"query": "Any question text here?"})
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    err = ErrorResponse.model_validate(response.json())
    assert "Missing or invalid authorization token" in err.detail
    assert err.error_code == "authentication_error"


def test_query_unauthorized_invalid_token(test_client: TestClient) -> None:
    """Verify 401 Unauthorized when token validation fails."""
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer bad-token-xyz"},
        json={"query": "Valid question text here?"},
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    err = ErrorResponse.model_validate(response.json())
    assert "Missing or invalid authorization token" in err.detail
    assert err.error_code == "authentication_error"


def test_query_validation_error_too_short(test_client: TestClient) -> None:
    """Verify 422 contract payload when query is shorter than min length."""
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-eng-token"},
        json={"query": "hi"},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert isinstance(response.json().get("detail"), list)


def test_query_validation_error_top_k_out_of_bounds(test_client: TestClient) -> None:
    """Verify 422 contract payload when top_k exceeds the accepted bound."""
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-eng-token"},
        json={"query": "Valid query text", "top_k": 15},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert isinstance(response.json().get("detail"), list)


def test_query_retrieval_failure_returns_502(test_client: TestClient) -> None:
    """Verify retrieval provider failures map to governed HTTP 502."""

    class FailingRetriever(RetrievalPort):
        def retrieve(
            self,
            query: str,
            caller_groups: set[IdPGroup],
            top_k: int = 3,
        ) -> list[RetrievedChunk]:
            _ = (query, caller_groups, top_k)
            raise RetrievalProviderError("Qdrant connection dropped")

    failing_orchestrator = QueryOrchestrator(
        token_validator=MockTestTokenValidator(),
        retriever=FailingRetriever(),
        generator=MockTestGenerator(),
    )
    app.dependency_overrides[get_orchestrator] = lambda: failing_orchestrator
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-eng-token"},
        json={"query": "How is deployment configured?", "top_k": 3},
    )
    assert response.status_code == status.HTTP_502_BAD_GATEWAY
    err = ErrorResponse.model_validate(response.json())
    assert "Upstream provider failure" in err.detail
    assert err.error_code == "upstream_provider_error"


def test_query_generation_failure_returns_502(test_client: TestClient) -> None:
    """Verify generation provider failures map to governed HTTP 502."""

    class FailingGenerator(GenerationPort):
        def generate(
            self,
            prompt: AssembledPrompt,
            user_id: str,
        ) -> GatewaySynthesisResult:
            _ = (prompt, user_id)
            raise GenerationProviderError("LiteLLM 503 Service Unavailable")

    failing_orchestrator = QueryOrchestrator(
        token_validator=MockTestTokenValidator(),
        retriever=MockTestRetriever(),
        generator=FailingGenerator(),
    )
    app.dependency_overrides[get_orchestrator] = lambda: failing_orchestrator
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-eng-token"},
        json={"query": "How is deployment configured?", "top_k": 3},
    )
    assert response.status_code == status.HTTP_502_BAD_GATEWAY
    err = ErrorResponse.model_validate(response.json())
    assert "Upstream provider failure" in err.detail
    assert err.error_code == "upstream_provider_error"


def test_query_timeout_budget_exceeded_returns_504(test_client: TestClient) -> None:
    """Verify 504 contract payload when execution exceeds timeout budget."""

    class TimingOutGenerator(GenerationPort):
        def generate(
            self,
            prompt: AssembledPrompt,
            user_id: str,
        ) -> GatewaySynthesisResult:
            _ = (prompt, user_id)
            raise TimeoutError("Execution budget 2000ms exceeded")

    timeout_orchestrator = QueryOrchestrator(
        token_validator=MockTestTokenValidator(),
        retriever=MockTestRetriever(),
        generator=TimingOutGenerator(),
    )
    app.dependency_overrides[get_orchestrator] = lambda: timeout_orchestrator
    response = test_client.post(
        "/query",
        headers={"Authorization": "Bearer valid-eng-token"},
        json={"query": "How is deployment configured?", "top_k": 3},
    )
    assert response.status_code == status.HTTP_504_GATEWAY_TIMEOUT
    err = ErrorResponse.model_validate(response.json())
    assert "timeout budget exceeded" in err.detail
    assert err.error_code == "timeout_exceeded"


def test_query_unhandled_exception_returns_governed_500_error_response() -> None:
    """Verify unexpected internal exceptions return governed 500 ErrorResponse JSON."""

    class ExplodingRetriever(RetrievalPort):
        def retrieve(
            self,
            query: str,
            caller_groups: set[IdPGroup],
            top_k: int = 3,
        ) -> list[RetrievedChunk]:
            _ = (query, caller_groups, top_k)
            raise RuntimeError("sensitive internal traceback detail")

    exploding_orchestrator = QueryOrchestrator(
        token_validator=MockTestTokenValidator(),
        retriever=ExplodingRetriever(),
        generator=MockTestGenerator(),
    )
    app.dependency_overrides[get_orchestrator] = lambda: exploding_orchestrator
    try:
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/query",
            headers={"Authorization": "Bearer valid-eng-token"},
            json={"query": "How is deployment configured?", "top_k": 3},
        )
        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        err = ErrorResponse.model_validate(response.json())
        assert err.error_code == "internal_error"
        assert "sensitive internal traceback detail" not in err.detail
    finally:
        app.dependency_overrides.clear()


def test_healthz_endpoint(test_client: TestClient) -> None:
    """Verify GET /healthz liveness contract."""
    response = test_client.get("/healthz")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"status": "ok"}
