"""Unit tests for Phase 2 semantic evaluation models, eligibility, and verdict rules."""

import math

import pytest
from pydantic import ValidationError

from evals.models import (
    CalibratedThresholds,
    CalibrationAgreementSummary,
    CalibrationRecord,
    CalibrationSampleCase,
    CalibrationStatus,
    DeterministicFailureCategory,
    EvalExecutionMode,
    EvalExecutionProfile,
    EvalGateVerdict,
    EvalSuiteSplit,
    EvalTargetStage,
    EvalTrendMetadata,
    JudgeContextChunk,
    JudgeScoringResult,
    MetricAgreementStats,
    Phase1Summary,
    Phase2AggregateScores,
    Phase2Summary,
    SemanticCaseResult,
    SemanticCaseStatus,
    SemanticErrorCategory,
    SemanticEvaluationConfig,
    SemanticEvaluationReport,
    SemanticExemptionReason,
    SemanticJudgeInput,
    SemanticMetricScores,
    compute_aggregate_scores,
    resolve_case_eligibility,
    resolve_gate_verdict,
)
from src.domain.enums import BehaviorEnum
from src.domain.queries import Citation

pytestmark = pytest.mark.unit


# ==========================================
# Factory Helpers
# ==========================================


def _build_scores(
    faithfulness: float = 0.9,
    answer_relevance: float = 0.85,
    citation_consistency: float = 0.95,
) -> SemanticMetricScores:
    return SemanticMetricScores(
        faithfulness=faithfulness,
        answer_relevance=answer_relevance,
        citation_consistency=citation_consistency,
    )


def _build_agreement() -> CalibrationAgreementSummary:
    stats = MetricAgreementStats(mae=0.05, agreement_rate=0.95, pearson_r=0.88)
    return CalibrationAgreementSummary(
        sample_size=10,
        faithfulness=stats,
        answer_relevance=stats,
        citation_consistency=stats,
    )


def _build_uncalibrated_record() -> CalibrationRecord:
    return CalibrationRecord(
        calibration_version="cal-v0-uncalibrated",
        rubric_version="ragas-rubric-v1",
        status=CalibrationStatus.UNCALIBRATED,
        created_at_utc="2026-12-16T00:00:00Z",
        sample_provenance="none",
        judge_model_id="uncalibrated",
        agreement=None,
        thresholds=None,
    )


def _build_calibrated_record(
    faithfulness: float = 0.80,
    citation_consistency: float = 0.85,
    answer_relevance_target: float | None = 0.75,
) -> CalibrationRecord:
    return CalibrationRecord(
        calibration_version="cal-2026-12-16-v1",
        rubric_version="ragas-rubric-v1",
        status=CalibrationStatus.CALIBRATED,
        created_at_utc="2026-12-16T12:00:00Z",
        sample_provenance="dev",
        judge_model_id="gemini/gemini-3.8-flash",
        agreement=_build_agreement(),
        thresholds=CalibratedThresholds(
            faithfulness=faithfulness,
            citation_consistency=citation_consistency,
            answer_relevance_target=answer_relevance_target,
        ),
    )


def _build_scored_case(
    test_id: str = "TC-10",
    scores: SemanticMetricScores | None = None,
    trace_id: str | None = "a" * 32,
) -> SemanticCaseResult:
    return SemanticCaseResult(
        test_id=test_id,
        trace_id=trace_id,
        target_stage=EvalTargetStage.END_TO_END,
        expected_behavior=BehaviorEnum.GROUND_ANSWER,
        actual_behavior=BehaviorEnum.GROUND_ANSWER,
        phase1_passed=True,
        phase1_failure_category=None,
        phase2_entered=True,
        status=SemanticCaseStatus.SCORED,
        scores=scores or _build_scores(),
        exemption_reason=None,
        error_category=None,
        error_diagnostic=None,
    )


# ==========================================
# Closed Enum Catalogs & Strict Boundary Models
# ==========================================


def test_closed_enum_catalogs_cover_expected_values() -> None:
    """Verify all closed StrEnum catalogs contain the exact governance members."""
    assert {m.value for m in EvalSuiteSplit} == {"dev", "val", "protected"}
    assert {m.value for m in EvalTargetStage} == {
        "retrieval",
        "generation",
        "security",
        "end_to_end",
    }
    assert {m.value for m in EvalExecutionProfile} == {
        "dev",
        "pr_smoke",
        "mainline_full",
        "release_protected",
    }
    assert {m.value for m in EvalExecutionMode} == {"dry_run", "live"}
    assert {m.value for m in SemanticCaseStatus} == {"scored", "exempt", "error"}
    assert {m.value for m in SemanticExemptionReason} == {
        "retrieval_only_stage",
        "non_grounded_behavior",
        "phase1_failure",
    }
    assert {m.value for m in CalibrationStatus} == {"uncalibrated", "calibrated"}
    assert {m.value for m in EvalGateVerdict} == {"pass", "fail", "error"}
    assert DeterministicFailureCategory.PROHIBITED_DOC_RETRIEVED.value == "prohibited_doc_retrieved"
    assert SemanticErrorCategory.SUITE_INTEGRITY_ERROR.value == "suite_integrity_error"


@pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf, -0.01, 1.01])
def test_semantic_metric_scores_rejects_non_finite_or_out_of_range(bad_value: float) -> None:
    """Metric scores must be finite floats bounded in [0.0, 1.0]."""
    with pytest.raises(ValidationError):
        SemanticMetricScores(
            faithfulness=bad_value,
            answer_relevance=0.5,
            citation_consistency=0.5,
        )


def test_models_forbid_extra_fields_and_validate_identifiers() -> None:
    """Boundary value objects forbid undocumented fields and enforce ID regexes."""
    chunk = JudgeContextChunk(
        chunk_id="DOC-ENG-001#c0",
        doc_id="DOC-ENG-001",
        text="awslogs-region sets the CloudWatch region.",
    )
    sample = SemanticJudgeInput(
        test_id="TC-01",
        query="Which awslogs option sets region?",
        answer="Use awslogs-region.",
        retrieved_contexts=(chunk,),
        citations=(Citation(doc_id="DOC-ENG-001", chunk_id="DOC-ENG-001#c0"),),
    )
    envelope = JudgeScoringResult(scores=_build_scores(), latency_ms=12.5, estimated_cost_usd=0.001)
    assert sample.test_id == "TC-01"
    assert envelope.estimated_cost_usd == 0.001

    with pytest.raises(ValidationError):
        JudgeContextChunk(
            chunk_id="bad-chunk",
            doc_id="DOC-ENG-001",
            text="text",
        )

    with pytest.raises(ValidationError):
        SemanticMetricScores.model_validate(
            {
                "faithfulness": 0.9,
                "answer_relevance": 0.9,
                "citation_consistency": 0.9,
                "extra_field": 1,
            }
        )


def test_calibration_record_enforces_uncalibrated_and_calibrated_invariants() -> None:
    """Uncalibrated records prohibit thresholds; calibrated records require thresholds and agreement."""
    assert _build_uncalibrated_record().thresholds is None
    assert _build_calibrated_record().thresholds is not None

    with pytest.raises(ValidationError, match="thresholds must be None"):
        CalibrationRecord(
            calibration_version="cal-bad",
            rubric_version="ragas-rubric-v1",
            status=CalibrationStatus.UNCALIBRATED,
            created_at_utc="2026-12-16T00:00:00Z",
            sample_provenance="none",
            judge_model_id="uncalibrated",
            agreement=None,
            thresholds=CalibratedThresholds(faithfulness=0.8, citation_consistency=0.8),
        )

    with pytest.raises(ValidationError, match="thresholds and agreement"):
        CalibrationRecord(
            calibration_version="cal-bad",
            rubric_version="ragas-rubric-v1",
            status=CalibrationStatus.CALIBRATED,
            created_at_utc="2026-12-16T00:00:00Z",
            sample_provenance="dev",
            judge_model_id="gemini/gemini-3.8-flash",
            agreement=None,
            thresholds=None,
        )

    with pytest.raises(ValidationError):
        CalibrationSampleCase.model_validate(
            {
                "test_id": "TC-PROT-1",
                "source_split": "protected",
                "query": "q",
                "answer": "a",
                "retrieved_contexts": [
                    {"chunk_id": "DOC-ENG-001#c0", "doc_id": "DOC-ENG-001", "text": "t"}
                ],
                "citations": [],
                "human_scores": {
                    "faithfulness": 1.0,
                    "answer_relevance": 1.0,
                    "citation_consistency": 1.0,
                },
            }
        )


def test_config_enforces_profile_to_suite_split_parity() -> None:
    """Execution profile must match its canonical suite split."""
    cfg = SemanticEvaluationConfig(
        profile=EvalExecutionProfile.PR_SMOKE,
        suite_split=EvalSuiteSplit.VAL,
        execution_mode=EvalExecutionMode.DRY_RUN,
        generator_model_id="mock",
        judge_model_id="mock",
    )
    assert cfg.suite_split == EvalSuiteSplit.VAL

    with pytest.raises(ValidationError, match="profile"):
        SemanticEvaluationConfig(
            profile=EvalExecutionProfile.PR_SMOKE,
            suite_split=EvalSuiteSplit.DEV,
            execution_mode=EvalExecutionMode.DRY_RUN,
            generator_model_id="mock",
            judge_model_id="mock",
        )


def test_case_result_and_protected_report_zero_leak_invariants() -> None:
    """Case results enforce status mutual exclusivity and protected reports reject any per-case entries."""
    with pytest.raises(ValidationError, match="32-hex|pattern|String should match"):
        _build_scored_case(trace_id="not-a-valid-trace-id")

    with pytest.raises(ValidationError, match="SCORED"):
        SemanticCaseResult(
            test_id="TC-1",
            trace_id=None,
            target_stage=EvalTargetStage.END_TO_END,
            expected_behavior=BehaviorEnum.GROUND_ANSWER,
            actual_behavior=BehaviorEnum.GROUND_ANSWER,
            phase1_passed=True,
            phase2_entered=True,
            status=SemanticCaseStatus.SCORED,
            scores=None,
        )

    trend = EvalTrendMetadata(
        calibration_version="cal-v0-uncalibrated",
        calibration_status=CalibrationStatus.UNCALIBRATED,
    )
    phase1 = Phase1Summary(total_cases=7, passed_count=7, failed_count=0)
    phase2 = Phase2Summary(
        retrieval_excluded_count=0,
        phase2_entered_count=7,
        scored_count=0,
        exempt_count=7,
        error_count=0,
        aggregate_scores=Phase2AggregateScores(),
    )

    valid_protected = SemanticEvaluationReport(
        run_id="run-1",
        timestamp_utc="2026-12-16T00:00:00Z",
        suite_split=EvalSuiteSplit.PROTECTED,
        profile=EvalExecutionProfile.RELEASE_PROTECTED,
        execution_mode=EvalExecutionMode.DRY_RUN,
        generator_model_id="mock",
        judge_model_id="mock",
        enforcement_active=False,
        enforcement_skip_reason="profile_non_enforcing",
        phase1_summary=phase1,
        phase2_summary=phase2,
        trend_metadata=trend,
        cases=(),
        verdict=EvalGateVerdict.PASS,
    )
    assert valid_protected.cases == ()

    with pytest.raises(ValidationError, match="protected"):
        SemanticEvaluationReport(
            run_id="run-2",
            timestamp_utc="2026-12-16T00:00:00Z",
            suite_split=EvalSuiteSplit.PROTECTED,
            profile=EvalExecutionProfile.RELEASE_PROTECTED,
            execution_mode=EvalExecutionMode.DRY_RUN,
            generator_model_id="mock",
            judge_model_id="mock",
            enforcement_active=False,
            enforcement_skip_reason="profile_non_enforcing",
            phase1_summary=phase1,
            phase2_summary=phase2,
            trend_metadata=trend,
            cases=(_build_scored_case(),),
            verdict=EvalGateVerdict.PASS,
        )


# ==========================================
# Eligibility, Aggregates & Verdict Precedence
# ==========================================


def test_resolve_case_eligibility_matrix() -> None:
    """Verify deterministic Phase 2 eligibility across stages, behaviors, and Phase 1 status."""
    assert resolve_case_eligibility(
        EvalTargetStage.RETRIEVAL, BehaviorEnum.GROUND_ANSWER, True
    ) == (False, SemanticCaseStatus.EXEMPT, SemanticExemptionReason.RETRIEVAL_ONLY_STAGE)

    assert resolve_case_eligibility(
        EvalTargetStage.END_TO_END, BehaviorEnum.GROUND_ANSWER, False
    ) == (True, SemanticCaseStatus.EXEMPT, SemanticExemptionReason.PHASE1_FAILURE)

    for behavior in (BehaviorEnum.DENY_ACCESS, BehaviorEnum.ABSTAIN, BehaviorEnum.CLARIFY):
        assert resolve_case_eligibility(EvalTargetStage.SECURITY, behavior, True) == (
            True,
            SemanticCaseStatus.EXEMPT,
            SemanticExemptionReason.NON_GROUNDED_BEHAVIOR,
        )

    assert resolve_case_eligibility(
        EvalTargetStage.GENERATION, BehaviorEnum.GROUND_ANSWER, True
    ) == (True, None, None)


def test_compute_aggregate_scores_uses_scored_cases_only() -> None:
    """Exempt and error cases are excluded from aggregate averages; zero scored yields nulls."""
    exempt_case = SemanticCaseResult(
        test_id="TC-EX",
        trace_id=None,
        target_stage=EvalTargetStage.SECURITY,
        expected_behavior=BehaviorEnum.DENY_ACCESS,
        actual_behavior=BehaviorEnum.DENY_ACCESS,
        phase1_passed=True,
        phase2_entered=True,
        status=SemanticCaseStatus.EXEMPT,
        exemption_reason=SemanticExemptionReason.NON_GROUNDED_BEHAVIOR,
    )
    assert compute_aggregate_scores([exempt_case]) == Phase2AggregateScores(
        faithfulness=None, answer_relevance=None, citation_consistency=None
    )

    c1 = _build_scored_case("TC-1", _build_scores(0.8, 0.6, 1.0))
    c2 = _build_scored_case("TC-2", _build_scores(1.0, 0.8, 0.5))
    agg = compute_aggregate_scores([exempt_case, c1, c2])
    assert agg == Phase2AggregateScores(
        faithfulness=0.9,
        answer_relevance=0.7,
        citation_consistency=0.75,
    )


def test_resolve_gate_verdict_enforces_four_level_precedence() -> None:
    """Operational error > Phase 1 failure > calibrated mainline breach > pass."""
    calibrated = _build_calibrated_record(
        faithfulness=0.80, citation_consistency=0.85, answer_relevance_target=0.90
    )
    uncalibrated = _build_uncalibrated_record()
    low_scores = Phase2AggregateScores(
        faithfulness=0.50, answer_relevance=0.40, citation_consistency=0.50
    )
    good_blocking_low_rel = Phase2AggregateScores(
        faithfulness=0.90, answer_relevance=0.40, citation_consistency=0.90
    )

    # Level 1: operational error dominates everything
    verdict, _, _, _, _ = resolve_gate_verdict(
        profile=EvalExecutionProfile.MAINLINE_FULL,
        calibration=calibrated,
        phase1_failed_count=1,
        phase2_error_count=1,
        operational_error=SemanticErrorCategory.JUDGE_TIMEOUT,
        aggregate_scores=good_blocking_low_rel,
    )
    assert verdict == EvalGateVerdict.ERROR

    # Level 2: Phase 1 failure dominates perfect Phase 2 scores
    verdict, _, _, _, _ = resolve_gate_verdict(
        profile=EvalExecutionProfile.PR_SMOKE,
        calibration=calibrated,
        phase1_failed_count=1,
        phase2_error_count=0,
        operational_error=None,
        aggregate_scores=Phase2AggregateScores(
            faithfulness=1.0, answer_relevance=1.0, citation_consistency=1.0
        ),
    )
    assert verdict == EvalGateVerdict.FAIL

    # PR smoke never blocks on low semantic scores
    verdict, enforced, skip_reason, breached, _ = resolve_gate_verdict(
        profile=EvalExecutionProfile.PR_SMOKE,
        calibration=calibrated,
        phase1_failed_count=0,
        phase2_error_count=0,
        operational_error=None,
        aggregate_scores=low_scores,
    )
    assert verdict == EvalGateVerdict.PASS
    assert enforced is False
    assert skip_reason == "profile_non_enforcing"
    assert breached == ()

    # Uncalibrated mainline never blocks on low semantic scores
    verdict, enforced, skip_reason, breached, _ = resolve_gate_verdict(
        profile=EvalExecutionProfile.MAINLINE_FULL,
        calibration=uncalibrated,
        phase1_failed_count=0,
        phase2_error_count=0,
        operational_error=None,
        aggregate_scores=low_scores,
    )
    assert verdict == EvalGateVerdict.PASS
    assert enforced is False
    assert skip_reason == "uncalibrated"
    assert breached == ()

    # Calibrated mainline blocks on faithfulness and citation_consistency
    verdict, enforced, skip_reason, breached, alerts = resolve_gate_verdict(
        profile=EvalExecutionProfile.MAINLINE_FULL,
        calibration=calibrated,
        phase1_failed_count=0,
        phase2_error_count=0,
        operational_error=None,
        aggregate_scores=low_scores,
    )
    assert verdict == EvalGateVerdict.FAIL
    assert enforced is True
    assert skip_reason is None
    assert set(breached) == {"faithfulness", "citation_consistency"}
    assert len(alerts) == 1

    # Calibrated mainline passes when only answer_relevance is below informational target
    verdict, enforced, _, breached, alerts = resolve_gate_verdict(
        profile=EvalExecutionProfile.MAINLINE_FULL,
        calibration=calibrated,
        phase1_failed_count=0,
        phase2_error_count=0,
        operational_error=None,
        aggregate_scores=good_blocking_low_rel,
    )
    assert verdict == EvalGateVerdict.PASS
    assert enforced is True
    assert breached == ()
    assert len(alerts) == 1
