"""Composition root CLI for Phase 2 semantic evaluation and rubric calibration.

Provides ``python -m evals.cli run`` and ``python -m evals.cli calibrate`` with
deterministic process exit codes:
- ``0``: Gate passed (or clean local skip of absent non-required protected suite).
- ``1``: Gate failed (Phase 1 hard failure or calibrated mainline threshold breach).
- ``2``: Operational, configuration, calibration, budget, or judge error.
"""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from evals.adapters.mock_judge import MockSemanticJudgeAdapter
from evals.adapters.ragas_judge import RagasSemanticJudgeAdapter
from evals.calibration import load_calibration_sample, run_calibration
from evals.exceptions import SemanticJudgeOperationalError
from evals.harness import load_protected_suite
from evals.models import (
    PROFILE_TO_SPLIT,
    EvalExecutionMode,
    EvalExecutionProfile,
    EvalGateVerdict,
    EvalSuiteSplit,
    SemanticErrorCategory,
    SemanticEvaluationConfig,
    SemanticEvaluationReport,
)
from evals.pipeline import EvalPipelineRuntime
from evals.ports import SemanticJudgePort
from evals.semantic_orchestrator import SemanticEvalOrchestrator, load_calibration_record
from src.adapters.ai_observability.redaction import AITraceRedactor
from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter
from src.adapters.generation.mock_adapter import MockGenerationAdapter
from src.domain.ports.generation import GenerationPort

_PROVIDER_KEY_ENV: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "google": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "cohere": "COHERE_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "groq": "GROQ_API_KEY",
}
_LOCAL_PROVIDERS: set[str] = {"ollama", "ollama_chat", "vllm", "lm_studio"}


def resolve_provider_api_key(model_id: str, explicit_env_var: str) -> tuple[str | None, str | None]:
    """Resolve an API key from an explicit role env var or standard LiteLLM provider prefix.

    Args:
        model_id: LiteLLM ``<provider>/<model>`` identifier.
        explicit_env_var: Role-specific env var name (e.g. ``EVAL_JUDGE_API_KEY``).

    Returns:
        Tuple of ``(resolved_api_key, required_env_var_name_if_missing)``.
    """
    explicit = os.getenv(explicit_env_var, "").strip()
    if explicit:
        return explicit, None

    prefix = model_id.split("/", maxsplit=1)[0].strip().lower() if "/" in model_id else ""
    if prefix in _LOCAL_PROVIDERS:
        return None, None

    provider_var = _PROVIDER_KEY_ENV.get(prefix)
    if provider_var is not None:
        val = os.getenv(provider_var, "").strip()
        if val:
            return val, None
        return None, f"{explicit_env_var} or {provider_var}"

    return None, explicit_env_var


def _verdict_to_exit_code(verdict: EvalGateVerdict) -> int:
    if verdict == EvalGateVerdict.PASS:
        return 0
    if verdict == EvalGateVerdict.FAIL:
        return 1
    return 2


def _print_summary(report: SemanticEvaluationReport) -> None:
    """Write a concise, zero-leak summary line to stdout."""
    agg = report.phase2_summary.aggregate_scores
    parts = [
        f"run_id={report.run_id}",
        f"profile={report.profile.value}",
        f"mode={report.execution_mode.value}",
        f"verdict={report.verdict.value}",
        f"skipped={report.skipped}",
        f"phase1={report.phase1_summary.passed_count}/{report.phase1_summary.total_cases}",
        f"scored={report.phase2_summary.scored_count}",
        f"exempt={report.phase2_summary.exempt_count}",
        f"errors={report.phase2_summary.error_count}",
        f"faithfulness={agg.faithfulness}",
        f"answer_relevance={agg.answer_relevance}",
        f"citation_consistency={agg.citation_consistency}",
    ]
    sys.stdout.write(" ".join(parts) + "\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evals.cli",
        description="Phase 2 semantic evaluation and rubric calibration CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Run Phase 1 + Phase 2 semantic evaluation.")
    run_p.add_argument(
        "--profile",
        required=True,
        choices=[p.value for p in EvalExecutionProfile],
        help="Execution profile (dev, pr_smoke, mainline_full, release_protected).",
    )
    run_p.add_argument(
        "--mode",
        choices=[m.value for m in EvalExecutionMode],
        default=None,
        help="Execution mode (dry_run or live; defaults to EVAL_EXECUTION_MODE or dry_run).",
    )
    run_p.add_argument("--output", type=Path, default=None, help="Output JSON report path.")
    run_p.add_argument(
        "--calibration-path",
        type=Path,
        default=None,
        help="Path to active CalibrationRecord JSON.",
    )
    run_p.add_argument("--judge-timeout-seconds", type=float, default=None)
    run_p.add_argument("--max-scored-cases", type=int, default=None)
    run_p.add_argument("--max-cost-usd", type=float, default=None)

    cal_p = sub.add_parser("calibrate", help="Run human-vs-judge rubric calibration.")
    cal_p.add_argument("--sample", type=Path, required=True, help="Reviewed sample JSON path.")
    cal_p.add_argument(
        "--mode",
        choices=[m.value for m in EvalExecutionMode],
        default=None,
        help="Execution mode (dry_run or live).",
    )
    cal_p.add_argument(
        "--output",
        type=Path,
        default=Path("evals/calibration/active_calibration.json"),
        help="Output CalibrationRecord JSON path.",
    )
    cal_p.add_argument("--rubric-version", default="ragas-rubric-v1")
    cal_p.add_argument("--faithfulness-threshold", type=float, default=None)
    cal_p.add_argument("--citation-threshold", type=float, default=None)
    cal_p.add_argument("--answer-relevance-target", type=float, default=None)
    cal_p.add_argument("--promote", action="store_true", help="Promote record to calibrated.")
    return parser


def _handle_run(args: argparse.Namespace, runtime: EvalPipelineRuntime | None) -> int:
    redactor = AITraceRedactor()
    profile = EvalExecutionProfile(args.profile)
    suite_split = PROFILE_TO_SPLIT[profile]
    mode_raw = args.mode or os.getenv("EVAL_EXECUTION_MODE", "dry_run")
    mode = EvalExecutionMode(mode_raw)

    gen_model = (
        "mock"
        if mode == EvalExecutionMode.DRY_RUN
        else (
            os.getenv("EVAL_GENERATOR_MODEL", "").strip()
            or os.getenv("LLM_MODEL_NAME", "").strip()
            or "gemini/gemini-3.8-flash"
        )
    )
    judge_model = (
        "mock"
        if mode == EvalExecutionMode.DRY_RUN
        else (
            os.getenv("EVAL_JUDGE_MODEL", "").strip()
            or os.getenv("LLM_MODEL_NAME", "").strip()
            or "gemini/gemini-3.8-flash"
        )
    )

    env_timeout = float(os.getenv("EVAL_JUDGE_TIMEOUT_SECONDS", "30.0"))
    if args.judge_timeout_seconds is not None:
        timeout_s = args.judge_timeout_seconds
    elif profile == EvalExecutionProfile.PR_SMOKE:
        timeout_s = min(env_timeout, 15.0)
    else:
        timeout_s = env_timeout

    strictness = 1 if profile == EvalExecutionProfile.PR_SMOKE else 3
    max_cases = (
        args.max_scored_cases
        if args.max_scored_cases is not None
        else int(os.getenv("EVAL_MAX_SCORED_CASES", "50"))
    )
    max_cost = (
        args.max_cost_usd
        if args.max_cost_usd is not None
        else float(os.getenv("EVAL_MAX_COST_USD", "1.0"))
    )
    cal_path = args.calibration_path or Path(
        os.getenv("EVAL_CALIBRATION_PATH", "evals/calibration/active_calibration.json")
    )
    protected_required = os.getenv("RAG_PROTECTED_REQUIRED", "0") == "1"

    try:
        config = SemanticEvaluationConfig(
            profile=profile,
            suite_split=suite_split,
            execution_mode=mode,
            generator_model_id=gen_model,
            judge_model_id=judge_model,
            judge_timeout_seconds=timeout_s,
            answer_relevancy_strictness=strictness,
            max_scored_cases=max_cases,
            max_cost_usd=max_cost,
            protected_required=protected_required,
            calibration_path=str(cal_path),
        )
        calibration = load_calibration_record(cal_path)
    except Exception as exc:
        sys.stderr.write(f"Configuration error: {redactor.scrub_text(str(exc))}\n")
        return 2

    gen_api_key: str | None = None
    judge_api_key: str | None = None
    if mode == EvalExecutionMode.LIVE:
        gen_api_key, gen_missing = resolve_provider_api_key(gen_model, "EVAL_GENERATOR_API_KEY")
        if gen_missing is not None:
            sys.stderr.write(
                f"Configuration error ({SemanticErrorCategory.CONFIGURATION_ERROR.value}): "
                f"missing required API key for generator model '{gen_model}' ({gen_missing})\n"
            )
            return 2
        judge_api_key, judge_missing = resolve_provider_api_key(judge_model, "EVAL_JUDGE_API_KEY")
        if judge_missing is not None:
            sys.stderr.write(
                f"Configuration error ({SemanticErrorCategory.CONFIGURATION_ERROR.value}): "
                f"missing required API key for judge model '{judge_model}' ({judge_missing})\n"
            )
            return 2

    generator: GenerationPort = (
        MockGenerationAdapter()
        if mode == EvalExecutionMode.DRY_RUN
        else LiteLLMGenerationAdapter(
            model_name=gen_model,
            timeout=timeout_s,
            api_key=gen_api_key,
        )
    )
    active_runtime = runtime or EvalPipelineRuntime(
        generator=generator,
        emit_trace_ids=(mode == EvalExecutionMode.LIVE),
    )
    judge: SemanticJudgePort = (
        MockSemanticJudgeAdapter()
        if mode == EvalExecutionMode.DRY_RUN
        else RagasSemanticJudgeAdapter(
            judge_model_id=judge_model,
            embedder=active_runtime.embedder,
            api_key=judge_api_key,
            timeout_seconds=timeout_s,
            answer_relevancy_strictness=strictness,
        )
    )

    orchestrator = SemanticEvalOrchestrator(
        config=config,
        calibration=calibration,
        judge=judge,
        retrieve_fn=active_runtime.retrieve,
        generate_fn=active_runtime.generate_with_context,
    )
    try:
        report = orchestrator.run_suite(output_path=args.output)
    finally:
        if active_runtime.ai_observer is not None:
            active_runtime.ai_observer.flush_and_shutdown()

    _print_summary(report)
    if report.verdict == EvalGateVerdict.ERROR and report.operational_error_diagnostic:
        if suite_split != EvalSuiteSplit.PROTECTED:
            sys.stderr.write(f"Error: {report.operational_error_diagnostic}\n")
        else:
            sys.stderr.write(f"Error: {report.operational_error_category}\n")
    return _verdict_to_exit_code(report.verdict)


def _handle_calibrate(args: argparse.Namespace) -> int:
    redactor = AITraceRedactor()
    mode_raw = args.mode or os.getenv("EVAL_EXECUTION_MODE", "dry_run")
    mode = EvalExecutionMode(mode_raw)
    judge_model = (
        "mock"
        if mode == EvalExecutionMode.DRY_RUN
        else (
            os.getenv("EVAL_JUDGE_MODEL", "").strip()
            or os.getenv("LLM_MODEL_NAME", "").strip()
            or "gemini/gemini-3.8-flash"
        )
    )

    protected_ids: set[str] = set()
    try:
        protected_ids = {str(c["test_id"]) for c in load_protected_suite()}
    except Exception:
        protected_ids = set()

    try:
        samples = load_calibration_sample(args.sample, forbidden_test_ids=protected_ids)
        if mode == EvalExecutionMode.DRY_RUN:
            judge: SemanticJudgePort = MockSemanticJudgeAdapter()
        else:
            judge_api_key, missing = resolve_provider_api_key(judge_model, "EVAL_JUDGE_API_KEY")
            if missing is not None:
                raise SemanticJudgeOperationalError(
                    SemanticErrorCategory.CONFIGURATION_ERROR,
                    f"Missing required API key for judge model '{judge_model}' ({missing})",
                )
            runtime = EvalPipelineRuntime()
            judge = RagasSemanticJudgeAdapter(
                judge_model_id=judge_model,
                embedder=runtime.embedder,
                api_key=judge_api_key,
            )

        record = run_calibration(
            samples=samples,
            judge=judge,
            judge_model_id=judge_model,
            rubric_version=args.rubric_version,
            promote=bool(args.promote),
            faithfulness_threshold=args.faithfulness_threshold,
            citation_threshold=args.citation_threshold,
            answer_relevance_target=args.answer_relevance_target,
        )
    except SemanticJudgeOperationalError as exc:
        sys.stderr.write(
            f"Calibration error ({exc.category.value}): {redactor.scrub_text(exc.diagnostic)}\n"
        )
        return 2

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(
        f"calibration_version={record.calibration_version} status={record.status.value} "
        f"output={args.output}\n"
    )
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    runtime: EvalPipelineRuntime | None = None,
) -> int:
    """Parse CLI arguments and execute the requested evaluation subcommand.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).
        runtime: Optional pre-built EvalPipelineRuntime for fast in-process reuse.

    Returns:
        Deterministic exit code (0 = pass/skip, 1 = gate fail, 2 = operational error).
    """
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "run":
        return _handle_run(args, runtime)
    return _handle_calibrate(args)


if __name__ == "__main__":
    raise SystemExit(main())
