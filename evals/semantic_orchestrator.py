"""Pure Phase 1 + Phase 2 semantic evaluation orchestrator.

Coordinates deterministic harness checks, governed behavior eligibility,
SemanticJudgePort scoring, budget/timeout guardrails, credential scrubbing,
zero-leak protected reporting, and structured JSON artifact emission without
importing concrete judge adapters or judge SDKs.
"""

import json
import subprocess
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from evals.exceptions import SemanticJudgeOperationalError
from evals.harness import (
    PHASE1_STAGES,
    PHASE2_STAGES,
    evaluate_deterministic_case,
    load_dev_suite,
    load_protected_suite,
    load_val_suite,
)
from evals.models import (
    CalibrationRecord,
    DeterministicFailureCategory,
    EvalGateVerdict,
    EvalSuiteSplit,
    EvalTargetStage,
    EvalTrendMetadata,
    JudgeContextChunk,
    Phase1Summary,
    Phase2Summary,
    SemanticCaseResult,
    SemanticCaseStatus,
    SemanticErrorCategory,
    SemanticEvaluationConfig,
    SemanticEvaluationReport,
    SemanticJudgeInput,
    compute_aggregate_scores,
    resolve_case_eligibility,
    resolve_gate_verdict,
)
from evals.ports import SemanticJudgePort
from src.adapters.ai_observability.redaction import AITraceRedactor
from src.domain.enums import BehaviorEnum
from src.domain.exceptions import GenerationProviderError
from src.domain.queries import GenerationResult


class _GenerateWithContextFn(Protocol):
    """Callable signature matching EvalPipelineRuntime.generate_with_context."""

    def __call__(
        self,
        *,
        query: str,
        context_doc_ids: list[str],
        user_id: str,
        from_retrieval: bool,
        request_id: str = "eval",
    ) -> tuple[GenerationResult, tuple[JudgeContextChunk, ...], str | None]: ...


def load_calibration_record(path: Path) -> CalibrationRecord:
    """Load and strictly validate a versioned CalibrationRecord from JSON.

    Args:
        path: Path to the calibration JSON artifact.

    Returns:
        Validated CalibrationRecord instance.

    Raises:
        SemanticJudgeOperationalError: When the file is missing or invalid JSON/schema.
    """
    if not path.is_file():
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.CONFIGURATION_ERROR,
            f"Calibration record not found at {path}",
        )
    try:
        return CalibrationRecord.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.CONFIGURATION_ERROR,
            f"Invalid calibration record at {path}: {exc}",
        ) from exc


def _git_metadata() -> tuple[str | None, str | None]:
    """Return optional (commit_sha, branch_name) for trend metadata."""
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        branch = subprocess.check_output(
            ["git", "branch", "--show-current"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return sha or None, branch or None
    except Exception:
        return None, None


def _write_report(report: SemanticEvaluationReport, output_path: Path | None) -> None:
    """Atomically write the JSON report artifact when output_path is supplied."""
    if output_path is None:
        return
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")


class SemanticEvalOrchestrator:
    """Coordinates deterministic Phase 1 checks and Phase 2 semantic scoring."""

    def __init__(
        self,
        *,
        config: SemanticEvaluationConfig,
        calibration: CalibrationRecord,
        judge: SemanticJudgePort,
        retrieve_fn: Callable[[str, str, int], dict[str, Any]],
        generate_fn: _GenerateWithContextFn,
        prompt_name: str = "rag-synthesis",
        prompt_version: int | None = None,
        prompt_stage: str = "production",
    ) -> None:
        """Initialize the semantic evaluation orchestrator.

        Args:
            config: Validated run configuration.
            calibration: Active calibration governance record.
            judge: Provider-agnostic SemanticJudgePort implementation.
            retrieve_fn: Deterministic retrieval callable.
            generate_fn: Synthesis callable returning GenerationResult, context chunks, and trace_id.
            prompt_name: Active prompt name for trend metadata.
            prompt_version: Optional active prompt version for trend metadata.
            prompt_stage: Active prompt environment stage.
        """
        self.config = config
        self.calibration = calibration
        self.judge = judge
        self._retrieve_fn = retrieve_fn
        self._generate_fn = generate_fn
        self._prompt_name = prompt_name
        self._prompt_version = prompt_version
        self._prompt_stage = prompt_stage
        self._redactor = AITraceRedactor()

    def _build_trend_metadata(self) -> EvalTrendMetadata:
        commit_sha, branch = _git_metadata()
        return EvalTrendMetadata(
            git_commit_sha=commit_sha,
            git_branch=branch,
            prompt_name=self._prompt_name,
            prompt_version=self._prompt_version,
            prompt_stage=self._prompt_stage,
            calibration_version=self.calibration.calibration_version,
            calibration_status=self.calibration.status,
        )

    def _build_report(
        self,
        *,
        run_id: str,
        case_results: list[SemanticCaseResult],
        total_cases: int,
        phase1_passed_count: int,
        phase1_failed_count: int,
        failure_categories: list[DeterministicFailureCategory],
        estimated_cost_usd: float,
        operational_error: SemanticErrorCategory | None = None,
        operational_diagnostic: str | None = None,
        skipped: bool = False,
        skip_reason: str | None = None,
    ) -> SemanticEvaluationReport:
        retrieval_excluded = sum(1 for r in case_results if not r.phase2_entered)
        phase2_entered = sum(1 for r in case_results if r.phase2_entered)
        scored_count = sum(1 for r in case_results if r.status == SemanticCaseStatus.SCORED)
        exempt_count = sum(1 for r in case_results if r.status == SemanticCaseStatus.EXEMPT)
        error_count = sum(1 for r in case_results if r.status == SemanticCaseStatus.ERROR)
        aggregate_scores = compute_aggregate_scores(case_results)

        if skipped:
            verdict = EvalGateVerdict.PASS
            enforcement_active = False
            enforcement_skip_reason: str | None = skip_reason
            breached: tuple[Any, ...] = ()
            alerts: tuple[str, ...] = ()
        else:
            verdict, enforcement_active, enforcement_skip_reason, breached, alerts = (
                resolve_gate_verdict(
                    profile=self.config.profile,
                    calibration=self.calibration,
                    phase1_failed_count=phase1_failed_count,
                    phase2_error_count=error_count,
                    operational_error=operational_error,
                    aggregate_scores=aggregate_scores,
                )
            )

        emitted_cases = (
            () if self.config.suite_split == EvalSuiteSplit.PROTECTED else tuple(case_results)
        )
        scrubbed_diag = (
            self._redactor.scrub_text(operational_diagnostic)
            if operational_diagnostic is not None
            else None
        )

        return SemanticEvaluationReport(
            run_id=run_id,
            timestamp_utc=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            suite_split=self.config.suite_split,
            profile=self.config.profile,
            execution_mode=self.config.execution_mode,
            skipped=skipped,
            skip_reason=skip_reason,
            generator_model_id=self.config.generator_model_id,
            judge_model_id=self.config.judge_model_id,
            enforcement_active=enforcement_active,
            enforcement_skip_reason=enforcement_skip_reason,
            phase1_summary=Phase1Summary(
                total_cases=total_cases,
                passed_count=phase1_passed_count,
                failed_count=phase1_failed_count,
                failure_categories=tuple(sorted(set(failure_categories), key=lambda c: c.value)),
            ),
            phase2_summary=Phase2Summary(
                retrieval_excluded_count=retrieval_excluded,
                phase2_entered_count=phase2_entered,
                scored_count=scored_count,
                exempt_count=exempt_count,
                error_count=error_count,
                aggregate_scores=aggregate_scores,
                breached_metrics=breached,
                informational_alerts=alerts,
                estimated_cost_usd=round(estimated_cost_usd, 6),
            ),
            trend_metadata=self._build_trend_metadata(),
            cases=emitted_cases,
            verdict=verdict,
            operational_error_category=operational_error,
            operational_error_diagnostic=scrubbed_diag,
        )

    def run_suite(self, *, output_path: Path | None = None) -> SemanticEvaluationReport:
        """Load the suite corresponding to ``config.suite_split`` and execute evaluation.

        Handles clean local skip for absent non-required protected suites, hard error
        when ``protected_required=True``, and suite integrity errors on count/schema drift.

        Args:
            output_path: Optional path to write the JSON evaluation report.

        Returns:
            Validated SemanticEvaluationReport.
        """
        run_id = f"eval-{uuid.uuid4().hex[:12]}"
        try:
            if self.config.suite_split == EvalSuiteSplit.DEV:
                cases = load_dev_suite()
            elif self.config.suite_split == EvalSuiteSplit.VAL:
                cases = load_val_suite()
            else:
                cases = load_protected_suite()
                if not cases:
                    if self.config.protected_required:
                        report = self._build_report(
                            run_id=run_id,
                            case_results=[],
                            total_cases=0,
                            phase1_passed_count=0,
                            phase1_failed_count=0,
                            failure_categories=[],
                            estimated_cost_usd=0.0,
                            operational_error=SemanticErrorCategory.PROTECTED_SUITE_MISSING,
                            operational_diagnostic=(
                                "Protected suite is required (RAG_PROTECTED_REQUIRED=1) "
                                "but the suite file was not found"
                            ),
                        )
                        _write_report(report, output_path)
                        return report
                    report = self._build_report(
                        run_id=run_id,
                        case_results=[],
                        total_cases=0,
                        phase1_passed_count=0,
                        phase1_failed_count=0,
                        failure_categories=[],
                        estimated_cost_usd=0.0,
                        skipped=True,
                        skip_reason="protected_suite_absent_locally",
                    )
                    _write_report(report, output_path)
                    return report
        except (AssertionError, ValueError, json.JSONDecodeError, OSError) as exc:
            report = self._build_report(
                run_id=run_id,
                case_results=[],
                total_cases=0,
                phase1_passed_count=0,
                phase1_failed_count=0,
                failure_categories=[],
                estimated_cost_usd=0.0,
                operational_error=SemanticErrorCategory.SUITE_INTEGRITY_ERROR,
                operational_diagnostic=f"Suite integrity error: {exc}",
            )
            _write_report(report, output_path)
            return report

        return self.run_cases(cases, output_path=output_path, run_id=run_id)

    def run_cases(
        self,
        cases: list[dict[str, Any]],
        *,
        output_path: Path | None = None,
        run_id: str | None = None,
    ) -> SemanticEvaluationReport:
        """Execute deterministic Phase 1 and semantic Phase 2 over a list of cases.

        Args:
            cases: List of raw evaluation case dictionaries.
            output_path: Optional path to flush the JSON report artifact.
            run_id: Optional explicit run identifier.

        Returns:
            Validated SemanticEvaluationReport.
        """
        resolved_run_id = run_id or f"eval-{uuid.uuid4().hex[:12]}"
        case_results: list[SemanticCaseResult] = []
        failure_categories: list[DeterministicFailureCategory] = []
        phase1_passed_count = 0
        phase1_failed_count = 0
        scored_count = 0
        cumulative_cost = 0.0
        operational_error: SemanticErrorCategory | None = None
        operational_diagnostic: str | None = None

        for case in cases:
            test_id = str(case["test_id"])
            stage = EvalTargetStage(case["target_stage"])
            expected_behavior = BehaviorEnum(case["expected_behavior"])

            retrieval_result: dict[str, Any] | None = None
            if stage.value in PHASE1_STAGES:
                retrieval_result = self._retrieve_fn(case["query"], case["user_id"], 3)

            gen_result_obj: GenerationResult | None = None
            judge_contexts: tuple[JudgeContextChunk, ...] = ()
            trace_id: str | None = None
            gen_dict: dict[str, Any] | None = None

            if stage.value in PHASE2_STAGES:
                if stage == EvalTargetStage.GENERATION:
                    context_doc_ids = list(case.get("expected_doc_ids", []))
                    from_retrieval = False
                else:
                    context_doc_ids = (
                        list(retrieval_result["retrieved_doc_ids"])
                        if retrieval_result is not None
                        else []
                    )
                    from_retrieval = True

                try:
                    gen_result_obj, judge_contexts, trace_id = self._generate_fn(
                        query=case["query"],
                        context_doc_ids=context_doc_ids,
                        user_id=case["user_id"],
                        from_retrieval=from_retrieval,
                        request_id=f"{resolved_run_id}-{test_id}",
                    )
                    gen_dict = {
                        "answer": gen_result_obj.answer,
                        "behavior": gen_result_obj.behavior.value,
                    }
                except (TimeoutError, GenerationProviderError) as exc:
                    diag = self._redactor.scrub_text(f"Generator error: {exc}")
                    case_results.append(
                        SemanticCaseResult(
                            test_id=test_id,
                            trace_id=None,
                            target_stage=stage,
                            expected_behavior=expected_behavior,
                            actual_behavior=None,
                            phase1_passed=False,
                            phase1_failure_category=None,
                            phase2_entered=True,
                            status=SemanticCaseStatus.ERROR,
                            error_category=SemanticErrorCategory.GENERATOR_ERROR,
                            error_diagnostic=diag,
                        )
                    )
                    operational_error = SemanticErrorCategory.GENERATOR_ERROR
                    operational_diagnostic = diag
                    continue

            p1_ok, p1_cat = evaluate_deterministic_case(case, retrieval_result, gen_dict)
            if p1_ok:
                phase1_passed_count += 1
            else:
                phase1_failed_count += 1
                if p1_cat is not None:
                    failure_categories.append(p1_cat)

            phase2_entered, exempt_status, exempt_reason = resolve_case_eligibility(
                stage, expected_behavior, p1_ok
            )
            actual_behavior = gen_result_obj.behavior if gen_result_obj is not None else None

            if exempt_status is not None and exempt_reason is not None:
                case_results.append(
                    SemanticCaseResult(
                        test_id=test_id,
                        trace_id=trace_id,
                        target_stage=stage,
                        expected_behavior=expected_behavior,
                        actual_behavior=actual_behavior,
                        phase1_passed=p1_ok,
                        phase1_failure_category=p1_cat,
                        phase2_entered=phase2_entered,
                        status=exempt_status,
                        exemption_reason=exempt_reason,
                    )
                )
                continue

            if scored_count >= self.config.max_scored_cases:
                diag = f"Budget exceeded: max_scored_cases ({self.config.max_scored_cases}) reached"
                operational_error = SemanticErrorCategory.BUDGET_EXCEEDED
                operational_diagnostic = diag
                case_results.append(
                    SemanticCaseResult(
                        test_id=test_id,
                        trace_id=trace_id,
                        target_stage=stage,
                        expected_behavior=expected_behavior,
                        actual_behavior=actual_behavior,
                        phase1_passed=p1_ok,
                        phase1_failure_category=p1_cat,
                        phase2_entered=True,
                        status=SemanticCaseStatus.ERROR,
                        error_category=SemanticErrorCategory.BUDGET_EXCEEDED,
                        error_diagnostic=diag,
                    )
                )
                break

            assert gen_result_obj is not None
            judge_input = SemanticJudgeInput(
                test_id=test_id,
                query=case["query"],
                answer=gen_result_obj.answer,
                retrieved_contexts=judge_contexts,
                citations=tuple(gen_result_obj.citations),
            )
            try:
                scoring = self.judge.score_case(judge_input)
            except SemanticJudgeOperationalError as exc:
                diag = self._redactor.scrub_text(exc.diagnostic)
                case_results.append(
                    SemanticCaseResult(
                        test_id=test_id,
                        trace_id=trace_id,
                        target_stage=stage,
                        expected_behavior=expected_behavior,
                        actual_behavior=actual_behavior,
                        phase1_passed=p1_ok,
                        phase1_failure_category=p1_cat,
                        phase2_entered=True,
                        status=SemanticCaseStatus.ERROR,
                        error_category=exc.category,
                        error_diagnostic=diag,
                    )
                )
                operational_error = exc.category
                operational_diagnostic = diag
                continue

            scored_count += 1
            cumulative_cost += scoring.estimated_cost_usd
            case_results.append(
                SemanticCaseResult(
                    test_id=test_id,
                    trace_id=trace_id,
                    target_stage=stage,
                    expected_behavior=expected_behavior,
                    actual_behavior=actual_behavior,
                    phase1_passed=p1_ok,
                    phase1_failure_category=p1_cat,
                    phase2_entered=True,
                    status=SemanticCaseStatus.SCORED,
                    scores=scoring.scores,
                )
            )
            if cumulative_cost > self.config.max_cost_usd:
                operational_error = SemanticErrorCategory.BUDGET_EXCEEDED
                operational_diagnostic = (
                    f"Budget exceeded: estimated cost ${cumulative_cost:.4f} > "
                    f"max_cost_usd ${self.config.max_cost_usd:.4f}"
                )
                break

        report = self._build_report(
            run_id=resolved_run_id,
            case_results=case_results,
            total_cases=len(cases),
            phase1_passed_count=phase1_passed_count,
            phase1_failed_count=phase1_failed_count,
            failure_categories=failure_categories,
            estimated_cost_usd=cumulative_cost,
            operational_error=operational_error,
            operational_diagnostic=operational_diagnostic,
        )
        _write_report(report, output_path)
        return report
