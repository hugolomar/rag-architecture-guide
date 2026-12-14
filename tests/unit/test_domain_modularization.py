"""Unit tests for domain modularization and bounded context separation.

Verifies that domain entities are partitioned cleanly across documents.py and
queries.py, with public re-exports in __init__.py and backward compatibility via
models.py.
"""

from enum import StrEnum

import pytest
from pydantic import ValidationError

pytestmark = pytest.mark.unit


# ==========================================
# RE-EXPORT FACADE & BACKWARD COMPATIBILITY
# ==========================================


def test_domain_facade_reexports_document_entities() -> None:
    """Verify that domain facade re-exports document lifecycle entities."""
    from src.domain import (
        CanonicalDocument,
        GovernedChunk,
        ManifestRecord,
        VectorizedChunk,
    )

    assert ManifestRecord is not None
    assert CanonicalDocument is not None
    assert GovernedChunk is not None
    assert VectorizedChunk is not None


def test_domain_models_module_backward_compatibility() -> None:
    """Verify that legacy models.py preserves aliases for backward compatibility."""
    from src.domain.models import (
        CanonicalDocument,
        GovernedChunk,
        ManifestRecord,
        VectorizedChunk,
    )

    assert ManifestRecord is not None
    assert CanonicalDocument is not None
    assert GovernedChunk is not None
    assert VectorizedChunk is not None


# ==========================================
# BEHAVIOR ENUM & QUERY ENTITIES
# ==========================================


def test_behavior_enum_values() -> None:
    """Verify BehaviorEnum contains exactly the four closed governed behaviors."""
    from src.domain.enums import BehaviorEnum

    assert issubclass(BehaviorEnum, StrEnum)
    expected = {"ground_answer", "deny_access", "abstain", "clarify"}
    actual = {b.value for b in BehaviorEnum}
    assert actual == expected


def test_citation_model_validation() -> None:
    """Verify Citation attributes and immutability."""
    from src.domain.queries import Citation

    citation = Citation(doc_id="DOC-ENG-001", chunk_id="DOC-ENG-001#c0")
    assert citation.doc_id == "DOC-ENG-001"
    assert citation.chunk_id == "DOC-ENG-001#c0"

    with pytest.raises(ValidationError, match="extra"):
        Citation.model_validate(
            {"doc_id": "DOC-ENG-001", "chunk_id": "DOC-ENG-001#c0", "extra_field": "bad"}
        )


def test_caller_context_validation() -> None:
    """Verify CallerContext attributes and group membership."""
    from src.domain.enums import IdPGroup
    from src.domain.queries import CallerContext

    ctx = CallerContext(
        user_id="user-123",
        groups={IdPGroup.ENGINEERING_CORE, IdPGroup.ALL_EMPLOYEES},
    )
    assert ctx.user_id == "user-123"
    assert IdPGroup.ENGINEERING_CORE in ctx.groups

    with pytest.raises(ValidationError, match="extra"):
        CallerContext.model_validate({"user_id": "u1", "groups": ["g1"], "forged": True})


def test_retrieved_chunk_validation() -> None:
    """Verify RetrievedChunk attributes and score bounds."""
    from src.domain.enums import Classification, Department, IdPGroup, LifecycleStatus
    from src.domain.queries import RetrievedChunk

    chunk = RetrievedChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text="Sample policy excerpt.",
        score=0.88,
        allowed_groups=[IdPGroup.ENGINEERING_CORE],
        status=LifecycleStatus.CURRENT,
        department=Department.ENGINEERING,
        classification=Classification.INTERNAL,
    )
    assert chunk.score == 0.88
    assert chunk.doc_id == "DOC-ENG-001"

    with pytest.raises(ValidationError, match="extra"):
        RetrievedChunk.model_validate(
            {
                "chunk_id": "DOC-ENG-001#c0",
                "doc_id": "DOC-ENG-001",
                "text": "t",
                "score": 0.5,
                "allowed_groups": [IdPGroup.ENGINEERING_CORE],
                "status": "current",
                "department": "Engineering",
                "classification": "internal",
                "extra": 1,
            }
        )


def test_generation_result_validation() -> None:
    """Verify GenerationResult captures answer, behavior, and citations."""
    from src.domain.enums import BehaviorEnum
    from src.domain.queries import Citation, GenerationResult

    res = GenerationResult(
        answer="Grounded response text.",
        behavior=BehaviorEnum.GROUND_ANSWER,
        citations=[Citation(doc_id="DOC-ENG-001", chunk_id="DOC-ENG-001#c0")],
    )
    assert res.behavior == BehaviorEnum.GROUND_ANSWER
    assert len(res.citations) == 1


# ==========================================
# ABSTRACT DOMAIN PORTS
# ==========================================


def test_abstract_domain_ports_instantiation_prohibited() -> None:
    """Verify that abstract ports fail loud if instantiated directly."""
    from src.domain.ports.generation import GenerationPort
    from src.domain.ports.identity import TokenValidatorPort
    from src.domain.ports.retrieval import RetrievalPort

    with pytest.raises(TypeError, match="Can't instantiate abstract class"):
        TokenValidatorPort()  # type: ignore[abstract]

    with pytest.raises(TypeError, match="Can't instantiate abstract class"):
        RetrievalPort()  # type: ignore[abstract]

    with pytest.raises(TypeError, match="Can't instantiate abstract class"):
        GenerationPort()  # type: ignore[abstract]


# ==========================================
# GATEWAY SYNTHESIS & INVOCATION MODELS
# ==========================================


def _build_invocation_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "provider": "gemini",
        "model_id": "gemini/gemini-3.8-flash",
        "latency_ms": 12.5,
        "input_tokens": 100,
        "output_tokens": 20,
        "total_tokens": 120,
        "completion_status": "success",
    }
    payload.update(overrides)
    return payload


def test_model_completion_status_is_closed_catalog() -> None:
    """ModelCompletionStatus exposes exactly the four invocation outcomes."""
    from src.domain.queries import ModelCompletionStatus

    assert issubclass(ModelCompletionStatus, StrEnum)
    assert {s.value for s in ModelCompletionStatus} == {
        "success",
        "skipped",
        "timeout",
        "provider_error",
    }


def test_model_invocation_metadata_accepts_missing_token_counts() -> None:
    """Token counts are optional when the provider does not report usage."""
    from src.domain.queries import ModelInvocationMetadata

    meta = ModelInvocationMetadata.model_validate(
        _build_invocation_payload(input_tokens=None, output_tokens=None, total_tokens=None)
    )
    assert meta.total_tokens is None


@pytest.mark.parametrize(
    ("field", "value"),
    [("latency_ms", -0.1), ("input_tokens", -1), ("output_tokens", -1), ("total_tokens", -1)],
)
def test_model_invocation_metadata_rejects_negative_values(field: str, value: float) -> None:
    """Latency and token counts cannot be negative."""
    from src.domain.queries import ModelInvocationMetadata

    with pytest.raises(ValidationError, match="greater than or equal to 0"):
        ModelInvocationMetadata.model_validate(_build_invocation_payload(**{field: value}))


def test_gateway_synthesis_result_rejects_deny_access() -> None:
    """The model gateway can never emit deny_access."""
    from src.domain.queries import GatewaySynthesisResult

    with pytest.raises(ValidationError, match="behavior"):
        GatewaySynthesisResult.model_validate(
            {
                "behavior": "deny_access",
                "answer": "no",
                "cited_chunk_ids": [],
                "invocation": _build_invocation_payload(),
            }
        )


def test_gateway_synthesis_result_forbids_extra_fields() -> None:
    """Undeclared gateway fields fail loudly."""
    from src.domain.queries import GatewaySynthesisResult

    with pytest.raises(ValidationError, match="Extra inputs"):
        GatewaySynthesisResult.model_validate(
            {
                "behavior": "ground_answer",
                "answer": "yes",
                "cited_chunk_ids": [],
                "invocation": _build_invocation_payload(),
                "diagnostics": {},
            }
        )


def test_generation_result_shape_is_unchanged() -> None:
    """GenerationResult still exposes only answer, behavior, and citations."""
    from src.domain.queries import GenerationResult

    assert set(GenerationResult.model_fields) == {"answer", "behavior", "citations"}


# ==========================================
# SEMANTIC AI TRACE MODELS
# ==========================================


def _build_chunk_trace_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "doc_id": "DOC-ENG-001",
        "chunk_id": "DOC-ENG-001#c0",
        "rank": 1,
        "score": 0.9,
        "status": "current",
        "department": "Engineering",
        "classification": "internal",
    }
    payload.update(overrides)
    return payload


def test_retrieved_chunk_trace_item_has_no_text_field() -> None:
    """Trace chunk items are identifier-only and reject any body text."""
    from src.domain.ai_traces import RetrievedChunkTraceItem

    assert "text" not in RetrievedChunkTraceItem.model_fields
    with pytest.raises(ValidationError, match="Extra inputs"):
        RetrievedChunkTraceItem.model_validate(_build_chunk_trace_payload(text="body"))


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("rank", 0, "greater than or equal to 1"),
        ("doc_id", "bad-id", "pattern"),
        ("chunk_id", "DOC-ENG-001", "pattern"),
    ],
)
def test_retrieved_chunk_trace_item_rejects_invalid_values(
    field: str, value: object, match: str
) -> None:
    """Rank and canonical identifiers are validated."""
    from src.domain.ai_traces import RetrievedChunkTraceItem

    with pytest.raises(ValidationError, match=match):
        RetrievedChunkTraceItem.model_validate(_build_chunk_trace_payload(**{field: value}))


def test_audit_decision_item_allows_missing_doc_id() -> None:
    """Audit decisions may be stage-level and carry no document id."""
    from src.domain.ai_traces import AuditDecisionItem

    item = AuditDecisionItem(stage="query.identity_validation", reason="no_entitled_groups")
    assert item.doc_id is None


def test_query_rewrite_artifact_requires_non_empty_fields() -> None:
    """Rewrite artifacts reject blank values."""
    from src.domain.ai_traces import QueryRewriteArtifact

    with pytest.raises(ValidationError, match="at least 1 character"):
        QueryRewriteArtifact(original_query="", rewritten_query="x", strategy="s")


def _build_trace_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "trace_id": "0123456789abcdef0123456789abcdef",
        "request_id": "req-1",
        "user_id": "user-1",
        "query_text": "What is awslogs?",
        "retrieved_chunks": [_build_chunk_trace_payload()],
        "audit_events": [],
        "model_invocation": _build_invocation_payload(),
        "response_answer": "An answer",
        "cited_chunk_ids": ["DOC-ENG-001#c0"],
        "behavior": "ground_answer",
        "total_latency_ms": 20.0,
    }
    payload.update(overrides)
    return payload


def test_semantic_query_trace_accepts_minimal_payload() -> None:
    """A trace needs no rewrite artifact, prompt metadata, or prompts."""
    from src.domain.ai_traces import SemanticQueryTrace

    trace = SemanticQueryTrace.model_validate(_build_trace_payload())
    assert trace.rewrite_artifact is None
    assert trace.prompt_metadata is None
    assert trace.assembled_user_prompt is None


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("trace_id", "XYZ", "pattern"),
        ("total_latency_ms", -1.0, "greater than or equal to 0"),
        ("behavior", "unknown", "behavior"),
    ],
)
def test_semantic_query_trace_rejects_invalid_values(field: str, value: object, match: str) -> None:
    """Trace correlation ids, latency, and behavior are validated."""
    from src.domain.ai_traces import SemanticQueryTrace

    with pytest.raises(ValidationError, match=match):
        SemanticQueryTrace.model_validate(_build_trace_payload(**{field: value}))


def test_semantic_query_trace_is_frozen() -> None:
    """Trace payloads are immutable once built."""
    from src.domain.ai_traces import SemanticQueryTrace

    trace = SemanticQueryTrace.model_validate(_build_trace_payload())
    with pytest.raises(ValidationError, match="frozen"):
        trace.user_id = "other"  # type: ignore[misc]  # frozen model
