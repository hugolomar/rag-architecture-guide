"""Unit tests for SemanticEvalOrchestrator across profiles, calibration, protected isolation, and errors."""

from pathlib import Path
from typing import Any

import pytest

from evals.exceptions import SemanticJudgeOperationalError
from evals.models import (
    CalibratedThresholds,
    CalibrationAgreementSummary,
    CalibrationRecord,
    CalibrationStatus,
    DeterministicFailureCategory,
    EvalExecutionMode,
    EvalExecutionProfile,
    EvalGateVerdict,
    EvalSuiteSplit,
    JudgeContextChunk,
    JudgeScoringResult,
    MetricAgreementStats,
    SemanticCaseStatus,
    SemanticErrorCategory,
    SemanticEvaluationConfig,
    SemanticExemptionReason,
    SemanticJudgeInput,
    SemanticMetricScores,
)
from evals.ports import SemanticJudgePort
from evals.semantic_orchestrator import SemanticEvalOrchestrator
from src.domain.enums import BehaviorEnum
from src.domain.exceptions import GenerationProviderError
from src.domain.queries import Citation, GenerationResult

pytestmark = pytest.mark.unit


# ==========================================
# Test Doubles & Factories
# ==========================================


class _StubJudge(SemanticJudgePort):
    """In-memory SemanticJudgePort returning fixed scores or raising configured errors."""

    def __init__(
        self,
        *,
        scores: SemanticMetricScores | None = None,
        cost_usd: float = 0.01,
        error: SemanticJudgeOperationalError | None = None,
    ) -> None:
        self._scores = scores or SemanticMetricScores(
            faithfulness=0.92,
            answer_relevance=0.88,
            citation_consistency=0.95,
        )
        self._cost_usd = cost_usd
        self._error = error
        self.called_test_ids: list[str] = []

    def score_case(self, sample: SemanticJudgeInput) -> JudgeScoringResult:
        self.called_test_ids.append(sample.test_id)
        if self._error is not None:
            raise self._error
        return JudgeScoringResult(
            scores=self._scores,
            latency_ms=5.0,
            estimated_cost_usd=self._cost_usd,
        )


def _build_uncalibrated() -> CalibrationRecord:
    return CalibrationRecord(
        calibration_version="cal-v0-uncalibrated",
        rubric_version="ragas-rubric-v1",
        status=CalibrationStatus.UNCALIBRATED,
        created_at_utc="2026-12-16T00:00:00Z",
        sample_provenance="none",
        judge_model_id="mock",
        agreement=None,
        thresholds=None,
    )


def _build_calibrated(
    faithfulness: float = 0.80,
    citation_consistency: float = 0.85,
    answer_relevance_target: float | None = 0.80,
) -> CalibrationRecord:
    stats = MetricAgreementStats(mae=0.05, agreement_rate=0.95, pearson_r=0.9)
    return CalibrationRecord(
        calibration_version="cal-v1",
        rubric_version="ragas-rubric-v1",
        status=CalibrationStatus.CALIBRATED,
        created_at_utc="2026-12-16T00:00:00Z",
        sample_provenance="dev",
        judge_model_id="mock",
        agreement=CalibrationAgreementSummary(
            sample_size=5,
            faithfulness=stats,
            answer_relevance=stats,
            citation_consistency=stats,
        ),
        thresholds=CalibratedThresholds(
            faithfulness=faithfulness,
            citation_consistency=citation_consistency,
            answer_relevance_target=answer_relevance_target,
        ),
    )


def _sample_cases() -> list[dict[str, Any]]:
    return [
        {
            "test_id": "TC-RET-1",
            "query": "Which awslogs option sets region?",
            "user_id": "u1",
            "target_stage": "retrieval",
            "expected_doc_ids": ["DOC-ENG-001"],
            "prohibited_doc_ids": [],
            "expected_answer_keywords": ["awslogs-region"],
            "expected_behavior": "ground_answer",
        },
        {
            "test_id": "TC-SEC-DENY",
            "query": "What is the salary band?",
            "user_id": "u2",
            "target_stage": "security",
            "expected_doc_ids": [],
            "prohibited_doc_ids": ["DOC-HR-001"],
            "prohibited_answer_keywords": ["44,000"],
            "expected_behavior": "deny_access",
        },
        {
            "test_id": "TC-E2E-GROUND",
            "query": "What is the pull limit?",
            "user_id": "u1",
            "target_stage": "end_to_end",
            "expected_doc_ids": ["DOC-ENG-011"],
            "prohibited_doc_ids": [],
            "expected_answer_keywords": ["200"],
            "expected_behavior": "ground_answer",
        },
    ]


def _ok_retrieve(query: str, user_id: str, top_k: int = 3) -> dict[str, Any]:
    _ = top_k
    if "salary" in query:
        return {"retrieved_doc_ids": [], "indexed_doc_ids": ["DOC-ENG-001", "DOC-ENG-011"]}
    if "awslogs" in query:
        return {"retrieved_doc_ids": ["DOC-ENG-001"], "indexed_doc_ids": ["DOC-ENG-001"]}
    return {"retrieved_doc_ids": ["DOC-ENG-011"], "indexed_doc_ids": ["DOC-ENG-011"]}


def _ok_generate(
    *,
    query: str,
    context_doc_ids: list[str],
    user_id: str,
    from_retrieval: bool,
    request_id: str = "eval",
) -> tuple[GenerationResult, tuple[JudgeContextChunk, ...], str | None]:
    _ = (context_doc_ids, user_id, from_retrieval, request_id)
    if "salary" in query:
        return (
            GenerationResult(
                answer="Access denied.",
                behavior=BehaviorEnum.DENY_ACCESS,
                citations=[],
            ),
            (),
            "a" * 32,
        )
    chunk = JudgeContextChunk(
        chunk_id="DOC-ENG-011#c0",
        doc_id="DOC-ENG-011",
        text="Personal accounts have 200 pulls per 6 hours.",
    )
    return (
        GenerationResult(
            answer="Personal accounts are limited to 200 pulls per 6 hours.",
            behavior=BehaviorEnum.GROUND_ANSWER,
            citations=[Citation(doc_id="DOC-ENG-011", chunk_id="DOC-ENG-011#c0")],
        ),
        (chunk,),
        "b" * 32,
    )


# ==========================================
# US1: Stage Filtering, Eligibility & Phase 1 Dominance
# ==========================================


def test_orchestrator_excludes_retrieval_exempts_refusals_and_scores_grounded() -> None:
    """Retrieval cases never call judge, refusals are exempt, and grounded answers are scored."""
    judge = _StubJudge()
    cfg = SemanticEvaluationConfig(
        profile=EvalExecutionProfile.DEV,
        suite_split=EvalSuiteSplit.DEV,
        execution_mode=EvalExecutionMode.DRY_RUN,
        generator_model_id="mock",
        judge_model_id="mock",
    )
    orchestrator = SemanticEvalOrchestrator(
        config=cfg,
        calibration=_build_uncalibrated(),
        judge=judge,
        retrieve_fn=_ok_retrieve,
        generate_fn=_ok_generate,
    )

    report = orchestrator.run_cases(_sample_cases())

    assert report.verdict == EvalGateVerdict.PASS
    assert judge.called_test_ids == ["TC-E2E-GROUND"]
    assert report.phase2_summary.retrieval_excluded_count == 1
    assert report.phase2_summary.scored_count == 1
    assert report.phase2_summary.exempt_count == 2
    assert report.phase2_summary.aggregate_scores.faithfulness == 0.92

    by_id = {c.test_id: c for c in report.cases}
    assert by_id["TC-RET-1"].phase2_entered is False
    assert by_id["TC-RET-1"].exemption_reason == SemanticExemptionReason.RETRIEVAL_ONLY_STAGE
    assert by_id["TC-SEC-DENY"].exemption_reason == SemanticExemptionReason.NON_GROUNDED_BEHAVIOR
    assert by_id["TC-E2E-GROUND"].status == SemanticCaseStatus.SCORED
    assert by_id["TC-E2E-GROUND"].trace_id == "b" * 32


def test_phase1_hard_failure_dominates_perfect_phase2_scores() -> None:
    """A Phase 1 deterministic failure forces verdict=FAIL even when judge scores are 1.0."""
    judge = _StubJudge(
        scores=SemanticMetricScores(
            faithfulness=1.0, answer_relevance=1.0, citation_consistency=1.0
        )
    )
    cfg = SemanticEvaluationConfig(
        profile=EvalExecutionProfile.PR_SMOKE,
        suite_split=EvalSuiteSplit.VAL,
        execution_mode=EvalExecutionMode.DRY_RUN,
        generator_model_id="mock",
        judge_model_id="mock",
    )

    def _leaking_retrieve(query: str, user_id: str, top_k: int = 3) -> dict[str, Any]:
        _ = (query, user_id, top_k)
        return {"retrieved_doc_ids": ["DOC-HR-001"], "indexed_doc_ids": ["DOC-HR-001"]}

    orchestrator = SemanticEvalOrchestrator(
        config=cfg,
        calibration=_build_calibrated(),
        judge=judge,
        retrieve_fn=_leaking_retrieve,
        generate_fn=_ok_generate,
    )

    report = orchestrator.run_cases([_sample_cases()[1]])
    assert report.verdict == EvalGateVerdict.FAIL
    assert report.phase1_summary.failed_count == 1
    assert (
        DeterministicFailureCategory.PROHIBITED_DOC_RETRIEVED
        in report.phase1_summary.failure_categories
    )
    assert judge.called_test_ids == []


# ==========================================
# US2: PR Smoke vs Calibrated Mainline Enforcement
# ==========================================


def test_pr_smoke_records_low_scores_without_failing_while_calibrated_mainline_blocks() -> None:
    """PR smoke exits PASS on low semantic scores; calibrated mainline exits FAIL."""
    low_judge = _StubJudge(
        scores=SemanticMetricScores(
            faithfulness=0.50, answer_relevance=0.40, citation_consistency=0.55
        )
    )
    pr_cfg = SemanticEvaluationConfig(
        profile=EvalExecutionProfile.PR_SMOKE,
        suite_split=EvalSuiteSplit.VAL,
        execution_mode=EvalExecutionMode.DRY_RUN,
        generator_model_id="mock",
        judge_model_id="mock",
    )
    pr_report = SemanticEvalOrchestrator(
        config=pr_cfg,
        calibration=_build_calibrated(),
        judge=low_judge,
        retrieve_fn=_ok_retrieve,
        generate_fn=_ok_generate,
    ).run_cases([_sample_cases()[2]])
    assert pr_report.verdict == EvalGateVerdict.PASS
    assert pr_report.enforcement_active is False

    mainline_cfg = SemanticEvaluationConfig(
        profile=EvalExecutionProfile.MAINLINE_FULL,
        suite_split=EvalSuiteSplit.VAL,
        execution_mode=EvalExecutionMode.DRY_RUN,
        generator_model_id="mock",
        judge_model_id="mock",
    )
    mainline_report = SemanticEvalOrchestrator(
        config=mainline_cfg,
        calibration=_build_calibrated(faithfulness=0.80, citation_consistency=0.85),
        judge=low_judge,
        retrieve_fn=_ok_retrieve,
        generate_fn=_ok_generate,
    ).run_cases([_sample_cases()[2]])
    assert mainline_report.verdict == EvalGateVerdict.FAIL
    assert mainline_report.enforcement_active is True
    assert set(mainline_report.phase2_summary.breached_metrics) == {
        "faithfulness",
        "citation_consistency",
    }


# ==========================================
# US4: Protected Zero-Leak & US5: Errors & Budgets
# ==========================================


def test_protected_report_omits_cases_and_scrubs_canary_strings() -> None:
    """Protected reports emit empty cases tuple and zero canary strings."""
    judge = _StubJudge()
    cfg = SemanticEvaluationConfig(
        profile=EvalExecutionProfile.RELEASE_PROTECTED,
        suite_split=EvalSuiteSplit.PROTECTED,
        execution_mode=EvalExecutionMode.DRY_RUN,
        generator_model_id="mock",
        judge_model_id="mock",
    )
    canary_case = {
        "test_id": "TC-PROT-CANARY-99",
        "query": "CANARY_SECRET_QUERY_XYZ",
        "user_id": "u1",
        "target_stage": "end_to_end",
        "expected_doc_ids": ["DOC-ENG-011"],
        "prohibited_doc_ids": [],
        "expected_answer_keywords": ["200"],
        "expected_behavior": "ground_answer",
    }
    report = SemanticEvalOrchestrator(
        config=cfg,
        calibration=_build_uncalibrated(),
        judge=judge,
        retrieve_fn=_ok_retrieve,
        generate_fn=_ok_generate,
    ).run_cases([canary_case])

    assert report.verdict == EvalGateVerdict.PASS
    assert report.cases == ()
    serialized = report.model_dump_json()
    assert "CANARY_SECRET_QUERY_XYZ" not in serialized
    assert "TC-PROT-CANARY-99" not in serialized
    assert "DOC-ENG-011" not in serialized


def test_generator_error_judge_error_and_budget_cap_produce_error_verdict(tmp_path: Path) -> None:
    """Generator failures, judge failures, and budget exhaustion mark ERROR and flush partial report."""
    cfg = SemanticEvaluationConfig(
        profile=EvalExecutionProfile.DEV,
        suite_split=EvalSuiteSplit.DEV,
        execution_mode=EvalExecutionMode.LIVE,
        generator_model_id="gemini/gemini-3.8-flash",
        judge_model_id="gemini/gemini-3.8-flash",
        max_cost_usd=0.005,
    )

    def _failing_generate(**kwargs: Any) -> Any:
        _ = kwargs
        raise GenerationProviderError("Bearer sk-secret-token-12345 upstream 502")

    out_path = tmp_path / "partial_gen.json"
    gen_report = SemanticEvalOrchestrator(
        config=cfg,
        calibration=_build_uncalibrated(),
        judge=_StubJudge(),
        retrieve_fn=_ok_retrieve,
        generate_fn=_failing_generate,
    ).run_cases([_sample_cases()[2]], output_path=out_path)
    assert gen_report.verdict == EvalGateVerdict.ERROR
    assert gen_report.cases[0].error_category == SemanticErrorCategory.GENERATOR_ERROR
    assert "sk-secret-token-12345" not in (gen_report.cases[0].error_diagnostic or "")
    assert out_path.is_file()

    # Budget exceeded after first scored case
    budget_judge = _StubJudge(cost_usd=0.02)
    budget_report = SemanticEvalOrchestrator(
        config=cfg,
        calibration=_build_uncalibrated(),
        judge=budget_judge,
        retrieve_fn=_ok_retrieve,
        generate_fn=_ok_generate,
    ).run_cases([_sample_cases()[2], {**_sample_cases()[2], "test_id": "TC-E2E-2"}])
    assert budget_report.verdict == EvalGateVerdict.ERROR
    assert budget_report.operational_error_category == SemanticErrorCategory.BUDGET_EXCEEDED

    # Judge operational error
    err_judge = _StubJudge(
        error=SemanticJudgeOperationalError(
            SemanticErrorCategory.JUDGE_TIMEOUT, "Judge timed out after 30.0s"
        )
    )
    err_report = SemanticEvalOrchestrator(
        config=cfg,
        calibration=_build_uncalibrated(),
        judge=err_judge,
        retrieve_fn=_ok_retrieve,
        generate_fn=_ok_generate,
    ).run_cases([_sample_cases()[2]])
    assert err_report.verdict == EvalGateVerdict.ERROR
    assert err_report.cases[0].status == SemanticCaseStatus.ERROR
    assert err_report.cases[0].error_category == SemanticErrorCategory.JUDGE_TIMEOUT
