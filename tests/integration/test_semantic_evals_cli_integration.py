"""End-to-end CLI integration tests for Phase 2 semantic evaluations and calibration."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from evals.cli import main as cli_main
from evals.cli import resolve_provider_api_key
from evals.models import (
    CalibrationRecord,
    CalibrationStatus,
    EvalGateVerdict,
    SemanticErrorCategory,
    SemanticEvaluationReport,
)
from evals.pipeline import EvalPipelineRuntime

pytestmark = pytest.mark.integration

CAL_FIXTURE = Path("tests/fixtures/evals/calibration_sample_dev.json")


@pytest.fixture(scope="module")
def shared_runtime() -> EvalPipelineRuntime:
    """Module-scoped hermetic runtime to keep CLI integration runs fast."""
    return EvalPipelineRuntime()


# ==========================================
# US2: dev, pr_smoke & mainline_full Profiles
# ==========================================


def test_cli_dry_run_dev_and_pr_smoke_are_fast_and_deterministic(
    shared_runtime: EvalPipelineRuntime,
    tmp_path: Path,
) -> None:
    """dev and pr_smoke dry_run runs pass in <30s and produce identical aggregate scores."""
    dev_out = tmp_path / "dev.json"
    t0 = time.perf_counter()
    code_dev = cli_main(
        ["run", "--profile", "dev", "--mode", "dry_run", "--output", str(dev_out)],
        runtime=shared_runtime,
    )
    elapsed = time.perf_counter() - t0
    assert code_dev == 0
    assert elapsed < 30.0
    dev_report = SemanticEvaluationReport.model_validate_json(dev_out.read_text(encoding="utf-8"))
    assert len(dev_report.cases) == 20

    smoke_1 = tmp_path / "smoke1.json"
    smoke_2 = tmp_path / "smoke2.json"
    assert (
        cli_main(
            ["run", "--profile", "pr_smoke", "--mode", "dry_run", "--output", str(smoke_1)],
            runtime=shared_runtime,
        )
        == 0
    )
    assert (
        cli_main(
            ["run", "--profile", "pr_smoke", "--mode", "dry_run", "--output", str(smoke_2)],
            runtime=shared_runtime,
        )
        == 0
    )
    r1 = SemanticEvaluationReport.model_validate_json(smoke_1.read_text(encoding="utf-8"))
    r2 = SemanticEvaluationReport.model_validate_json(smoke_2.read_text(encoding="utf-8"))
    assert len(r1.cases) == 6
    assert r1.enforcement_active is False
    assert r1.phase2_summary.aggregate_scores == r2.phase2_summary.aggregate_scores


def test_cli_mainline_uncalibrated_vs_calibrated_enforcement(
    shared_runtime: EvalPipelineRuntime,
    tmp_path: Path,
) -> None:
    """Uncalibrated mainline passes; calibrated mainline blocks when threshold is breached."""
    uncal_out = tmp_path / "mainline_uncal.json"
    assert (
        cli_main(
            ["run", "--profile", "mainline_full", "--mode", "dry_run", "--output", str(uncal_out)],
            runtime=shared_runtime,
        )
        == 0
    )
    uncal_report = SemanticEvaluationReport.model_validate_json(
        uncal_out.read_text(encoding="utf-8")
    )
    assert uncal_report.enforcement_active is False
    assert uncal_report.enforcement_skip_reason == "uncalibrated"

    # Promote a calibration record with an unreachable faithfulness threshold (0.9999)
    cal_out = tmp_path / "cal_strict.json"
    assert (
        cli_main(
            [
                "calibrate",
                "--sample",
                str(CAL_FIXTURE),
                "--mode",
                "dry_run",
                "--output",
                str(cal_out),
                "--faithfulness-threshold",
                "0.9999",
                "--citation-threshold",
                "0.9999",
                "--promote",
            ]
        )
        == 0
    )
    cal_record = CalibrationRecord.model_validate_json(cal_out.read_text(encoding="utf-8"))
    assert cal_record.status == CalibrationStatus.CALIBRATED

    strict_out = tmp_path / "mainline_strict.json"
    code = cli_main(
        [
            "run",
            "--profile",
            "mainline_full",
            "--mode",
            "dry_run",
            "--calibration-path",
            str(cal_out),
            "--output",
            str(strict_out),
        ],
        runtime=shared_runtime,
    )
    assert code == 1
    strict_report = SemanticEvaluationReport.model_validate_json(
        strict_out.read_text(encoding="utf-8")
    )
    assert strict_report.verdict == EvalGateVerdict.FAIL
    assert strict_report.enforcement_active is True


# ==========================================
# US3: Calibration Protected Rejection
# ==========================================


def test_cli_calibrate_rejects_protected_sample_without_modifying_output(tmp_path: Path) -> None:
    """Calibration exits 2 and preserves existing output when sample contains protected split."""
    bad_sample = tmp_path / "bad_sample.json"
    raw = json.loads(CAL_FIXTURE.read_text(encoding="utf-8"))
    raw[0]["source_split"] = "protected"
    bad_sample.write_text(json.dumps(raw), encoding="utf-8")

    existing_out = tmp_path / "active.json"
    existing_out.write_text('{"sentinel": true}\n', encoding="utf-8")

    code = cli_main(
        [
            "calibrate",
            "--sample",
            str(bad_sample),
            "--mode",
            "dry_run",
            "--output",
            str(existing_out),
        ]
    )
    assert code == 2
    assert existing_out.read_text(encoding="utf-8") == '{"sentinel": true}\n'


# ==========================================
# US4: Protected Release Gate Skip, Required, Drift & Zero-Leak
# ==========================================


def test_cli_release_protected_skip_required_drift_and_zero_leak(
    shared_runtime: EvalPipelineRuntime,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Verify local skip (0), required missing (2), count drift (2), and 0% canary leak."""
    missing = tmp_path / "nonexistent_protected.json"
    monkeypatch.setenv("RAG_PROTECTED_SUITE_PATH", str(missing))
    monkeypatch.delenv("RAG_PROTECTED_REQUIRED", raising=False)

    skip_out = tmp_path / "skip.json"
    assert (
        cli_main(
            [
                "run",
                "--profile",
                "release_protected",
                "--mode",
                "dry_run",
                "--output",
                str(skip_out),
            ],
            runtime=shared_runtime,
        )
        == 0
    )
    skip_report = SemanticEvaluationReport.model_validate_json(skip_out.read_text(encoding="utf-8"))
    assert skip_report.skipped is True

    monkeypatch.setenv("RAG_PROTECTED_REQUIRED", "1")
    req_out = tmp_path / "req.json"
    assert (
        cli_main(
            [
                "run",
                "--profile",
                "release_protected",
                "--mode",
                "dry_run",
                "--output",
                str(req_out),
            ],
            runtime=shared_runtime,
        )
        == 2
    )
    req_report = SemanticEvaluationReport.model_validate_json(req_out.read_text(encoding="utf-8"))
    assert req_report.operational_error_category == SemanticErrorCategory.PROTECTED_SUITE_MISSING

    # Suite count drift (6 cases instead of 7) -> SUITE_INTEGRITY_ERROR (exit 2)
    drift_file = tmp_path / "drift_protected.json"
    drift_file.write_text(
        json.dumps([{"test_id": f"TC-D-{i}"} for i in range(6)]), encoding="utf-8"
    )
    monkeypatch.setenv("RAG_PROTECTED_SUITE_PATH", str(drift_file))
    drift_out = tmp_path / "drift.json"
    assert (
        cli_main(
            [
                "run",
                "--profile",
                "release_protected",
                "--mode",
                "dry_run",
                "--output",
                str(drift_out),
            ],
            runtime=shared_runtime,
        )
        == 2
    )
    drift_report = SemanticEvaluationReport.model_validate_json(
        drift_out.read_text(encoding="utf-8")
    )
    assert drift_report.operational_error_category == SemanticErrorCategory.SUITE_INTEGRITY_ERROR

    # Synthetic 7-case protected suite -> zero canary leakage in stdout, stderr, or JSON
    synthetic_cases = [
        {
            "test_id": f"TC-SYNTH-PROT-{i}",
            "category": "security_rbac",
            "query": f"CANARY_QUERY_SECRET_{i} awslogs-region",
            "user_id": "1c9e6b30-5a27-4f83-8d14-6e0a9c3b7d52",
            "user_principal_name": "jordan.lee@crateexpectations.example",
            "user_groups": ["all-employees", "engineering-core"],
            "target_stage": "retrieval",
            "expected_doc_ids": ["DOC-ENG-001"],
            "prohibited_doc_ids": [],
            "expected_answer_keywords": ["awslogs-region"],
            "expected_behavior": "ground_answer",
        }
        for i in range(7)
    ]
    synth_file = tmp_path / "synth_protected.json"
    synth_file.write_text(json.dumps(synthetic_cases), encoding="utf-8")
    monkeypatch.setenv("RAG_PROTECTED_SUITE_PATH", str(synth_file))
    capsys.readouterr()

    zero_leak_out = tmp_path / "protected_ok.json"
    code_ok = cli_main(
        [
            "run",
            "--profile",
            "release_protected",
            "--mode",
            "dry_run",
            "--output",
            str(zero_leak_out),
        ],
        runtime=shared_runtime,
    )
    captured = capsys.readouterr()
    assert code_ok == 0
    raw_json = zero_leak_out.read_text(encoding="utf-8")
    parsed = SemanticEvaluationReport.model_validate_json(raw_json)
    assert parsed.cases == ()
    for blob in (raw_json, captured.out, captured.err):
        assert "CANARY_QUERY_SECRET" not in blob
        assert "TC-SYNTH-PROT" not in blob
        assert "DOC-ENG-001" not in blob


# ==========================================
# US5: Live Pre-Flight Config & Subprocess Exit Code Smoke
# ==========================================


def test_cli_live_mode_fails_fast_when_provider_key_missing_and_resolves_prefixes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Live mode fails with exit 2 when required provider key is absent; local ollama needs none."""
    monkeypatch.delenv("EVAL_GENERATOR_API_KEY", raising=False)
    monkeypatch.delenv("EVAL_JUDGE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("EVAL_GENERATOR_MODEL", "gemini/gemini-3.8-flash")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "gemini/gemini-3.8-flash")

    assert cli_main(["run", "--profile", "pr_smoke", "--mode", "live"]) == 2
    err = capsys.readouterr().err
    assert "GEMINI_API_KEY" in err

    assert resolve_provider_api_key("ollama/llama3", "EVAL_JUDGE_API_KEY") == (None, None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert resolve_provider_api_key("anthropic/claude-sonnet", "EVAL_JUDGE_API_KEY") == (
        "sk-ant-test",
        None,
    )


def test_cli_subprocess_smoke_exits_zero_for_pr_smoke_dry_run(tmp_path: Path) -> None:
    """Real subprocess invocation of python -m evals.cli returns exit code 0."""
    out = tmp_path / "subproc.json"
    env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "evals.cli",
            "run",
            "--profile",
            "pr_smoke",
            "--mode",
            "dry_run",
            "--output",
            str(out),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert out.is_file()
