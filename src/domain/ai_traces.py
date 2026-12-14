"""Semantic AI trace models recorded once per governed query execution.

Trace payloads carry identifiers, ranking metadata, prompt provenance, model
invocation metrics, and the final governed outcome. They structurally exclude
retrieved chunk body text.
"""

from pydantic import BaseModel, ConfigDict, Field

from src.domain.documents import ChunkId, DocId
from src.domain.enums import BehaviorEnum, Classification, Department, LifecycleStatus
from src.domain.prompts import PromptAssemblyMetadata
from src.domain.queries import ModelInvocationMetadata

TRACE_ID_PATTERN = r"^[0-9a-f]{32}$"


class QueryRewriteArtifact(BaseModel):
    """Record of a query rewrite stage, populated only when rewriting is active."""

    original_query: str = Field(..., min_length=1, description="Query before rewriting")
    rewritten_query: str = Field(..., min_length=1, description="Query after rewriting")
    strategy: str = Field(..., min_length=1, description="Identifier of the rewrite strategy")

    model_config = ConfigDict(extra="forbid", frozen=True)


class RetrievedChunkTraceItem(BaseModel):
    """Identifier-only retrieval record. It deliberately has no text field."""

    doc_id: DocId = Field(..., description="Parent document identifier")
    chunk_id: ChunkId = Field(..., description="Chunk identifier")
    rank: int = Field(..., ge=1, description="1-based rank after lifecycle prioritization")
    score: float = Field(..., description="Hybrid relevance score")
    status: LifecycleStatus = Field(..., description="Inherited lifecycle status")
    department: Department = Field(..., description="Inherited owning department")
    classification: Classification = Field(..., description="Inherited classification")

    model_config = ConfigDict(extra="forbid", frozen=True)


class AuditDecisionItem(BaseModel):
    """Non-sensitive governance decision recorded during query execution."""

    stage: str = Field(..., min_length=1, description="Pipeline stage that made the decision")
    reason: str = Field(..., min_length=1, description="Machine-readable decision reason")
    doc_id: DocId | None = Field(default=None, description="Document the decision applies to")

    model_config = ConfigDict(extra="forbid", frozen=True)


class SemanticQueryTrace(BaseModel):
    """Complete semantic record of one governed query execution."""

    trace_id: str = Field(..., pattern=TRACE_ID_PATTERN, description="32-hex trace identifier")
    request_id: str = Field(..., min_length=1, description="HTTP request correlation id")
    user_id: str = Field(..., min_length=1, description="Opaque caller subject identifier")
    query_text: str = Field(..., description="Caller query text")
    rewrite_artifact: QueryRewriteArtifact | None = Field(
        default=None, description="Rewrite record when query rewriting is active"
    )
    retrieved_chunks: list[RetrievedChunkTraceItem] = Field(
        default_factory=list, description="Authorized chunk identifiers and ranking"
    )
    audit_events: list[AuditDecisionItem] = Field(
        default_factory=list, description="Governance decisions made during execution"
    )
    prompt_metadata: PromptAssemblyMetadata | None = Field(
        default=None, description="Prompt provenance when a prompt was assembled"
    )
    assembled_system_prompt: str | None = Field(
        default=None, description="System message sent to the model gateway"
    )
    assembled_user_prompt: str | None = Field(
        default=None, description="User message with evidence bodies omitted"
    )
    model_invocation: ModelInvocationMetadata = Field(..., description="Gateway invocation metrics")
    response_answer: str = Field(..., description="Final governed answer or refusal")
    cited_chunk_ids: list[ChunkId] = Field(
        default_factory=list, description="Verified citation chunk ids"
    )
    behavior: BehaviorEnum = Field(..., description="Resolved governed behavior")
    total_latency_ms: float = Field(..., ge=0.0, description="End-to-end duration in milliseconds")

    model_config = ConfigDict(extra="forbid", frozen=True)
