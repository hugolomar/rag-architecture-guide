"""Domain entities for queries, identity context, and evidence synthesis.

Defines Pydantic v2 models representing the query runtime lifecycle, verified
caller context, candidate evidence chunks, and synthesis results.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.domain.documents import ChunkId, DocId
from src.domain.enums import BehaviorEnum, Classification, Department, IdPGroup, LifecycleStatus


class Citation(BaseModel):
    """Attribution link to an authorized source chunk."""

    doc_id: DocId = Field(..., description="Document identifier, e.g. DOC-ENG-001")
    chunk_id: ChunkId = Field(..., description="Chunk identifier, e.g. DOC-ENG-001#c0")

    model_config = ConfigDict(extra="forbid", frozen=True)


class CallerContext(BaseModel):
    """Verified identity context resolved from authoritative token claims."""

    user_id: str = Field(..., description="Opaque subject identifier from token sub claim")
    groups: set[IdPGroup] = Field(
        ..., description="Authoritative group memberships from token groups claim"
    )

    model_config = ConfigDict(extra="forbid", frozen=True)


class RetrievedChunk(BaseModel):
    """Internal domain representation of an authorized candidate chunk.

    Every chunk carries the full governance boundary of its parent document,
    inseparably inherited at ingest time and verified at retrieval time.
    """

    chunk_id: ChunkId = Field(..., description="Unique chunk identifier")
    doc_id: DocId = Field(..., description="Parent document identifier")
    text: str = Field(..., description="Text content of the chunk")
    score: float = Field(
        ..., description="Hybrid fusion relevance score, not a calibrated probability"
    )
    allowed_groups: list[IdPGroup] = Field(
        ..., min_length=1, description="Document access groups inherited from manifest"
    )
    status: LifecycleStatus = Field(..., description="Inherited lifecycle status")
    department: Department = Field(..., description="Inherited owning department")
    classification: Classification = Field(..., description="Inherited classification")

    model_config = ConfigDict(extra="forbid", frozen=True)


class GenerationResult(BaseModel):
    """Result emitted by the generation adapter."""

    answer: str = Field(..., description="Synthesized answer text or governed refusal message")
    behavior: BehaviorEnum = Field(..., description="Resolved pipeline behavior")
    citations: list[Citation] = Field(default_factory=list, description="Source citations")

    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelCompletionStatus(StrEnum):
    """Closed catalog of model-gateway invocation outcomes.

    - success: the gateway returned a structured synthesis payload.
    - skipped: deterministic pre-synthesis resolution ended the query, so the
      gateway was never called.
    - timeout: the gateway exceeded its time budget.
    - provider_error: the gateway failed or returned an invalid payload.
    """

    SUCCESS = "success"
    SKIPPED = "skipped"
    TIMEOUT = "timeout"
    PROVIDER_ERROR = "provider_error"


class ModelInvocationMetadata(BaseModel):
    """Telemetry describing one model-gateway invocation."""

    provider: str = Field(..., min_length=1, description="Provider prefix, e.g. gemini or mock")
    model_id: str = Field(..., min_length=1, description="Full model identifier")
    latency_ms: float = Field(..., ge=0.0, description="Gateway call latency in milliseconds")
    input_tokens: int | None = Field(default=None, ge=0, description="Prompt tokens when reported")
    output_tokens: int | None = Field(
        default=None, ge=0, description="Completion tokens when reported"
    )
    total_tokens: int | None = Field(default=None, ge=0, description="Total tokens when reported")
    completion_status: ModelCompletionStatus = Field(..., description="Invocation outcome")

    model_config = ConfigDict(extra="forbid", frozen=True)


class GatewaySynthesisResult(BaseModel):
    """Raw, unverified synthesis returned by a model-gateway adapter.

    Citations are still model-claimed identifiers here. Deterministic verification
    against the authorized context happens after the gateway call, and
    ``deny_access`` can never originate from the generative model.
    """

    behavior: Literal[BehaviorEnum.GROUND_ANSWER, BehaviorEnum.ABSTAIN, BehaviorEnum.CLARIFY] = (
        Field(..., description="Synthesis behavior emitted by the model gateway")
    )
    answer: str = Field(..., description="Raw synthesized answer text")
    cited_chunk_ids: list[str] = Field(
        default_factory=list, description="Unverified chunk ids claimed by the model"
    )
    invocation: ModelInvocationMetadata = Field(..., description="Gateway invocation telemetry")

    model_config = ConfigDict(extra="forbid", frozen=True)
