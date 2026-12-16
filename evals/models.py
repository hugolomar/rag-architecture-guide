"""Strict Pydantic v2 models, closed enums, and pure governance rules for Phase 2 evaluations.

This module defines the evaluation-subsystem data contracts, eligibility rules,
aggregate metric calculation, and deterministic 4-level verdict precedence without
importing concrete judge adapters or external evaluation SDKs.
"""

import math
from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from src.domain.documents import ChunkId, DocId
from src.domain.enums import BehaviorEnum
from src.domain.queries import Citation

TraceIdHex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class EvalSuiteSplit(StrEnum):
    """Governed benchmark dataset partition."""

    DEV = "dev"
    VAL = "val"
    PROTECTED = "protected"


class EvalTargetStage(StrEnum):
    """Target pipeline stage declared on each evaluation case."""

    RETRIEVAL = "retrieval"
    GENERATION = "generation"
    SECURITY = "security"
    END_TO_END = "end_to_end"


class EvalExecutionProfile(StrEnum):
    """Mutually exclusive quality-gate execution profiles."""

    DEV = "dev"
    PR_SMOKE = "pr_smoke"
    MAINLINE_FULL = "mainline_full"
    RELEASE_PROTECTED = "release_protected"


class EvalExecutionMode(StrEnum):
    """Execution mode separating offline dry-run from live provider evaluation."""

    DRY_RUN = "dry_run"
    LIVE = "live"


class DeterministicFailureCategory(StrEnum):
    """Closed, identifier-free taxonomy for deterministic Phase 1 failures."""

    PROHIBITED_DOC_RETRIEVED = "prohibited_doc_retrieved"
    MISSING_EXPECTED_DOC = "missing_expected_doc"
    LIFECYCLE_VIOLATION = "lifecycle_violation"
    RANKING_VIOLATION = "ranking_violation"
    TOP_K_CONTRACT_VIOLATION = "top_k_contract_violation"
    PROHIBITED_KEYWORD = "prohibited_keyword"
    BEHAVIOR_MISMATCH = "behavior_mismatch"
    MISSING_EXPECTED_KEYWORD = "missing_expected_keyword"
    EMPTY_REFUSAL = "empty_refusal"
    CLARIFY_CONTRACT_VIOLATION = "clarify_contract_violation"


class SemanticCaseStatus(StrEnum):
    """Per-case Phase 2 semantic evaluation status."""

    SCORED = "scored"
    EXEMPT = "exempt"
    ERROR = "error"


class SemanticExemptionReason(StrEnum):
    """Deterministic cause explaining why a case was exempt from semantic scoring."""

    RETRIEVAL_ONLY_STAGE = "retrieval_only_stage"
    NON_GROUNDED_BEHAVIOR = "non_grounded_behavior"
    PHASE1_FAILURE = "phase1_failure"


class SemanticErrorCategory(StrEnum):
    """Closed taxonomy for operational, configuration, and judge execution errors."""

    CONFIGURATION_ERROR = "configuration_error"
    SUITE_INTEGRITY_ERROR = "suite_integrity_error"
    PROTECTED_SUITE_MISSING = "protected_suite_missing"
    PROTECTED_CALIBRATION_PROHIBITED = "protected_calibration_prohibited"
    GENERATOR_ERROR = "generator_error"
    JUDGE_TIMEOUT = "judge_timeout"
    JUDGE_RATE_LIMIT = "judge_rate_limit"
    JUDGE_PROVIDER_ERROR = "judge_provider_error"
    MALFORMED_JUDGE_OUTPUT = "malformed_judge_output"
    BUDGET_EXCEEDED = "budget_exceeded"


class CalibrationStatus(StrEnum):
    """Lifecycle status of the active semantic rubric calibration record."""

    UNCALIBRATED = "uncalibrated"
    CALIBRATED = "calibrated"


class EvalGateVerdict(StrEnum):
    """Top-level evaluation gate verdict mapped to process exit codes."""

    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"


PROFILE_TO_SPLIT: dict[EvalExecutionProfile, EvalSuiteSplit] = {
    EvalExecutionProfile.DEV: EvalSuiteSplit.DEV,
    EvalExecutionProfile.PR_SMOKE: EvalSuiteSplit.VAL,
    EvalExecutionProfile.MAINLINE_FULL: EvalSuiteSplit.VAL,
    EvalExecutionProfile.RELEASE_PROTECTED: EvalSuiteSplit.PROTECTED,
}


class JudgeContextChunk(BaseModel):
    """Authorized context chunk passed to the semantic judge for attribution checks."""

    chunk_id: ChunkId = Field(..., description="Unique chunk identifier")
    doc_id: DocId = Field(..., description="Parent document identifier")
    text: str = Field(..., min_length=1, description="Chunk body text")

    model_config = ConfigDict(extra="forbid", frozen=True)


class SemanticJudgeInput(BaseModel):
    """Immutable input payload crossing the SemanticJudgePort boundary."""

    test_id: str = Field(..., min_length=1, description="Evaluation case identifier")
    query: str = Field(..., min_length=1, description="Caller query string")
    answer: str = Field(..., min_length=1, description="Generated answer text")
    retrieved_contexts: tuple[JudgeContextChunk, ...] = Field(
        ..., description="Authorized evidence chunks provided to synthesis"
    )
    citations: tuple[Citation, ...] = Field(
        default=(), description="Verified citations attached to the generated answer"
    )

    model_config = ConfigDict(extra="forbid", frozen=True)


class SemanticMetricScores(BaseModel):
    """Normalized [0.0, 1.0] semantic quality scores for one grounded answer."""

    faithfulness: float = Field(..., ge=0.0, le=1.0)
    answer_relevance: float = Field(..., ge=0.0, le=1.0)
    citation_consistency: float = Field(..., ge=0.0, le=1.0)

    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("faithfulness", "answer_relevance", "citation_consistency")
    @classmethod
    def _must_be_finite(cls, value: float) -> float:
        """Reject NaN and infinite floating-point values."""
        if not math.isfinite(value):
            raise ValueError("Semantic metric score must be a finite float in [0.0, 1.0]")
        return value


class JudgeScoringResult(BaseModel):
    """Return envelope emitted by SemanticJudgePort.score_case."""

    scores: SemanticMetricScores
    latency_ms: float = Field(default=0.0, ge=0.0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)

    model_config = ConfigDict(extra="forbid", frozen=True)


class CalibratedThresholds(BaseModel):
    """Approved semantic thresholds derived from human-reviewed calibration."""

    faithfulness: float = Field(..., ge=0.0, le=1.0)
    citation_consistency: float = Field(..., ge=0.0, le=1.0)
    answer_relevance_target: float | None = Field(default=None, ge=0.0, le=1.0)

    model_config = ConfigDict(extra="forbid", frozen=True)


class MetricAgreementStats(BaseModel):
    """Human-versus-judge agreement statistics for a single semantic metric."""

    mae: float = Field(..., ge=0.0, le=1.0)
    agreement_rate: float = Field(..., ge=0.0, le=1.0)
    pearson_r: float | None = Field(default=None, ge=-1.0, le=1.0)

    model_config = ConfigDict(extra="forbid", frozen=True)


class CalibrationAgreementSummary(BaseModel):
    """Aggregate alignment statistics across all three semantic dimensions."""

    sample_size: int = Field(..., ge=1)
    faithfulness: MetricAgreementStats
    answer_relevance: MetricAgreementStats
    citation_consistency: MetricAgreementStats

    model_config = ConfigDict(extra="forbid", frozen=True)


class CalibrationSampleCase(BaseModel):
    """Single human-reviewed non-protected case consumed by rubric calibration."""

    test_id: str = Field(..., min_length=1)
    source_split: Literal["dev", "calibration"]
    query: str = Field(..., min_length=1)
    answer: str = Field(..., min_length=1)
    retrieved_contexts: tuple[JudgeContextChunk, ...] = Field(..., min_length=1)
    citations: tuple[Citation, ...] = Field(default=())
    human_scores: SemanticMetricScores

    model_config = ConfigDict(extra="forbid", frozen=True)


class CalibrationRecord(BaseModel):
    """Versioned rubric calibration artifact governing mainline threshold enforcement."""

    calibration_version: str = Field(..., min_length=1)
    rubric_version: str = Field(..., min_length=1)
    status: CalibrationStatus
    created_at_utc: str = Field(..., min_length=1)
    sample_provenance: Literal["none", "dev", "calibration"]
    judge_model_id: str = Field(..., min_length=1)
    agreement: CalibrationAgreementSummary | None = None
    thresholds: CalibratedThresholds | None = None

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def _validate_calibration_state(self) -> Self:
        """Enforce threshold absence when uncalibrated and full provenance when calibrated."""
        if self.status == CalibrationStatus.UNCALIBRATED:
            if self.thresholds is not None:
                raise ValueError("thresholds must be None while calibration status is uncalibrated")
        else:
            if self.thresholds is None or self.agreement is None:
                raise ValueError(
                    "calibrated records require both thresholds and agreement statistics"
                )
            if self.sample_provenance == "none":
                raise ValueError(
                    "calibrated records must declare non-empty sample_provenance (dev or calibration)"
                )
        return self


class SemanticEvaluationConfig(BaseModel):
    """Validated runtime configuration for one semantic evaluation run."""

    profile: EvalExecutionProfile
    suite_split: EvalSuiteSplit
    execution_mode: EvalExecutionMode
    generator_model_id: str = Field(..., min_length=1)
    judge_model_id: str = Field(..., min_length=1)
    judge_timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)
    answer_relevancy_strictness: int = Field(default=3, ge=1, le=5)
    max_scored_cases: int = Field(default=50, ge=1, le=500)
    max_cost_usd: float = Field(default=1.0, gt=0.0, le=50.0)
    protected_required: bool = False
    calibration_path: str = Field(default="evals/calibration/active_calibration.json", min_length=1)

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def _validate_profile_split(self) -> Self:
        """Ensure execution profile matches its canonical suite split."""
        expected_split = PROFILE_TO_SPLIT[self.profile]
        if self.suite_split != expected_split:
            raise ValueError(
                f"profile '{self.profile.value}' requires suite_split '{expected_split.value}', "
                f"got '{self.suite_split.value}'"
            )
        return self


class Phase1Summary(BaseModel):
    """Aggregate deterministic Phase 1 outcome summary."""

    total_cases: int = Field(..., ge=0)
    passed_count: int = Field(..., ge=0)
    failed_count: int = Field(..., ge=0)
    failure_categories: tuple[DeterministicFailureCategory, ...] = ()

    model_config = ConfigDict(extra="forbid", frozen=True)


class Phase2AggregateScores(BaseModel):
    """Aggregate Phase 2 scores computed strictly over SCORED cases."""

    faithfulness: float | None = Field(default=None, ge=0.0, le=1.0)
    answer_relevance: float | None = Field(default=None, ge=0.0, le=1.0)
    citation_consistency: float | None = Field(default=None, ge=0.0, le=1.0)

    model_config = ConfigDict(extra="forbid", frozen=True)


class Phase2Summary(BaseModel):
    """Aggregate Phase 2 semantic scoring counts, averages, and enforcement outcomes."""

    retrieval_excluded_count: int = Field(..., ge=0)
    phase2_entered_count: int = Field(..., ge=0)
    scored_count: int = Field(..., ge=0)
    exempt_count: int = Field(..., ge=0)
    error_count: int = Field(..., ge=0)
    aggregate_scores: Phase2AggregateScores
    breached_metrics: tuple[Literal["faithfulness", "citation_consistency"], ...] = ()
    informational_alerts: tuple[str, ...] = ()
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def _validate_aggregate_presence(self) -> Self:
        """Require null aggregates when zero cases were scored and non-null floats otherwise."""
        values = (
            self.aggregate_scores.faithfulness,
            self.aggregate_scores.answer_relevance,
            self.aggregate_scores.citation_consistency,
        )
        if self.scored_count == 0:
            if any(v is not None for v in values):
                raise ValueError("aggregate_scores must be all None when scored_count is 0")
        elif any(v is None for v in values):
            raise ValueError("aggregate_scores must be populated when scored_count > 0")
        return self


class EvalTrendMetadata(BaseModel):
    """Longitudinal provenance metadata attached to every evaluation report."""

    schema_version: Literal["1.0"] = "1.0"
    git_commit_sha: str | None = None
    git_branch: str | None = None
    prompt_name: str = "rag-synthesis"
    prompt_version: int | None = None
    prompt_stage: str = "production"
    calibration_version: str = Field(..., min_length=1)
    calibration_status: CalibrationStatus

    model_config = ConfigDict(extra="forbid", frozen=True)


class SemanticCaseResult(BaseModel):
    """Per-case Phase 1 and Phase 2 result record for non-protected suites."""

    test_id: str = Field(..., min_length=1)
    trace_id: TraceIdHex | None = None
    target_stage: EvalTargetStage
    expected_behavior: BehaviorEnum
    actual_behavior: BehaviorEnum | None = None
    phase1_passed: bool
    phase1_failure_category: DeterministicFailureCategory | None = None
    phase2_entered: bool
    status: SemanticCaseStatus
    scores: SemanticMetricScores | None = None
    exemption_reason: SemanticExemptionReason | None = None
    error_category: SemanticErrorCategory | None = None
    error_diagnostic: str | None = None

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def _validate_status_exclusivity(self) -> Self:
        """Enforce strict mutual exclusivity between SCORED, EXEMPT, and ERROR fields."""
        if self.target_stage == EvalTargetStage.RETRIEVAL:
            if (
                self.phase2_entered
                or self.status != SemanticCaseStatus.EXEMPT
                or self.exemption_reason != SemanticExemptionReason.RETRIEVAL_ONLY_STAGE
            ):
                raise ValueError(
                    "retrieval-stage cases must have phase2_entered=False and "
                    "exemption_reason=retrieval_only_stage"
                )

        if self.status == SemanticCaseStatus.SCORED:
            if (
                not self.phase2_entered
                or self.scores is None
                or self.exemption_reason is not None
                or self.error_category is not None
                or self.error_diagnostic is not None
            ):
                raise ValueError("SCORED cases require scores and no exemption or error fields")
        elif self.status == SemanticCaseStatus.EXEMPT:
            if (
                self.scores is not None
                or self.exemption_reason is None
                or self.error_category is not None
                or self.error_diagnostic is not None
            ):
                raise ValueError("EXEMPT cases require exemption_reason and no scores or errors")
        else:
            if (
                self.scores is not None
                or self.exemption_reason is not None
                or self.error_category is None
                or not self.error_diagnostic
            ):
                raise ValueError(
                    "ERROR cases require error_category and error_diagnostic with no scores"
                )
        return self


class SemanticEvaluationReport(BaseModel):
    """Top-level reproducible evaluation artifact."""

    run_id: str = Field(..., min_length=1)
    timestamp_utc: str = Field(..., min_length=1)
    suite_split: EvalSuiteSplit
    profile: EvalExecutionProfile
    execution_mode: EvalExecutionMode
    skipped: bool = False
    skip_reason: str | None = None
    generator_model_id: str = Field(..., min_length=1)
    judge_model_id: str = Field(..., min_length=1)
    enforcement_active: bool
    enforcement_skip_reason: str | None = None
    phase1_summary: Phase1Summary
    phase2_summary: Phase2Summary
    trend_metadata: EvalTrendMetadata
    cases: tuple[SemanticCaseResult, ...] = ()
    verdict: EvalGateVerdict
    operational_error_category: SemanticErrorCategory | None = None
    operational_error_diagnostic: str | None = None

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="after")
    def _validate_protected_zero_leak(self) -> Self:
        """Prohibit per-case entries on protected hold-out reports by construction."""
        if self.suite_split == EvalSuiteSplit.PROTECTED and len(self.cases) > 0:
            raise ValueError("protected suite reports must not contain per-case entries")
        return self


def resolve_case_eligibility(
    target_stage: EvalTargetStage,
    expected_behavior: BehaviorEnum,
    phase1_passed: bool,
) -> tuple[bool, SemanticCaseStatus | None, SemanticExemptionReason | None]:
    """Resolve whether a case enters Phase 2 and whether it is exempt from semantic scoring.

    Args:
        target_stage: Case target pipeline stage.
        expected_behavior: Governed expected behavior for the case.
        phase1_passed: Whether deterministic Phase 1 assertions succeeded.

    Returns:
        Tuple of ``(phase2_entered, exempt_status, exemption_reason)``. When the case
        is eligible for semantic judge scoring, returns ``(True, None, None)``.
    """
    if target_stage == EvalTargetStage.RETRIEVAL:
        return False, SemanticCaseStatus.EXEMPT, SemanticExemptionReason.RETRIEVAL_ONLY_STAGE
    if not phase1_passed:
        return True, SemanticCaseStatus.EXEMPT, SemanticExemptionReason.PHASE1_FAILURE
    if expected_behavior != BehaviorEnum.GROUND_ANSWER:
        return True, SemanticCaseStatus.EXEMPT, SemanticExemptionReason.NON_GROUNDED_BEHAVIOR
    return True, None, None


def compute_aggregate_scores(
    case_results: Sequence[SemanticCaseResult],
) -> Phase2AggregateScores:
    """Compute arithmetic mean scores strictly across SCORED cases.

    Args:
        case_results: Sequence of per-case evaluation results.

    Returns:
        Phase2AggregateScores with rounded means, or all-None when zero cases were scored.
    """
    scored = [
        item.scores
        for item in case_results
        if item.status == SemanticCaseStatus.SCORED and item.scores is not None
    ]
    if not scored:
        return Phase2AggregateScores(
            faithfulness=None,
            answer_relevance=None,
            citation_consistency=None,
        )
    count = len(scored)
    return Phase2AggregateScores(
        faithfulness=round(sum(s.faithfulness for s in scored) / count, 4),
        answer_relevance=round(sum(s.answer_relevance for s in scored) / count, 4),
        citation_consistency=round(sum(s.citation_consistency for s in scored) / count, 4),
    )


def resolve_gate_verdict(
    *,
    profile: EvalExecutionProfile,
    calibration: CalibrationRecord,
    phase1_failed_count: int,
    phase2_error_count: int,
    operational_error: SemanticErrorCategory | None,
    aggregate_scores: Phase2AggregateScores,
) -> tuple[
    EvalGateVerdict,
    bool,
    str | None,
    tuple[Literal["faithfulness", "citation_consistency"], ...],
    tuple[str, ...],
]:
    """Resolve the overall evaluation gate verdict using 4-level precedence.

    Precedence (highest to lowest):
    1. Operational or judge/generator error -> ``ERROR``.
    2. Any deterministic Phase 1 hard failure -> ``FAIL``.
    3. Calibrated ``mainline_full`` threshold breach on ``faithfulness`` or
       ``citation_consistency`` -> ``FAIL``.
    4. Otherwise -> ``PASS`` (``answer_relevance`` remains informational).

    Args:
        profile: Active execution profile.
        calibration: Loaded calibration record.
        phase1_failed_count: Number of cases failing deterministic Phase 1 rules.
        phase2_error_count: Number of cases with operational Phase 2 errors.
        operational_error: Top-level operational error category, if any.
        aggregate_scores: Aggregate scores across ``SCORED`` cases.

    Returns:
        Tuple of ``(verdict, enforcement_active, enforcement_skip_reason, breached_metrics,
        informational_alerts)``.
    """
    enforcing_profile = profile == EvalExecutionProfile.MAINLINE_FULL
    enforcement_active = (
        enforcing_profile
        and calibration.status == CalibrationStatus.CALIBRATED
        and calibration.thresholds is not None
    )
    enforcement_skip_reason: str | None = None
    if not enforcing_profile:
        enforcement_skip_reason = "profile_non_enforcing"
    elif not enforcement_active:
        enforcement_skip_reason = "uncalibrated"

    breached: list[Literal["faithfulness", "citation_consistency"]] = []
    alerts: list[str] = []

    if enforcement_active and calibration.thresholds is not None:
        thresholds = calibration.thresholds
        if (
            aggregate_scores.faithfulness is not None
            and aggregate_scores.faithfulness < thresholds.faithfulness
        ):
            breached.append("faithfulness")
        if (
            aggregate_scores.citation_consistency is not None
            and aggregate_scores.citation_consistency < thresholds.citation_consistency
        ):
            breached.append("citation_consistency")
        if (
            thresholds.answer_relevance_target is not None
            and aggregate_scores.answer_relevance is not None
            and aggregate_scores.answer_relevance < thresholds.answer_relevance_target
        ):
            alerts.append(
                f"answer_relevance={aggregate_scores.answer_relevance:.4f} below informational "
                f"target {thresholds.answer_relevance_target:.4f}"
            )

    if operational_error is not None or phase2_error_count > 0:
        return (
            EvalGateVerdict.ERROR,
            enforcement_active,
            enforcement_skip_reason,
            tuple(breached),
            tuple(alerts),
        )
    if phase1_failed_count > 0:
        return (
            EvalGateVerdict.FAIL,
            enforcement_active,
            enforcement_skip_reason,
            tuple(breached),
            tuple(alerts),
        )
    if breached:
        return (
            EvalGateVerdict.FAIL,
            enforcement_active,
            enforcement_skip_reason,
            tuple(breached),
            tuple(alerts),
        )
    return (
        EvalGateVerdict.PASS,
        enforcement_active,
        enforcement_skip_reason,
        (),
        tuple(alerts),
    )
