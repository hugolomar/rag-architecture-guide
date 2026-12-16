"""Unit tests for the human-vs-judge rubric calibration workflow."""

import json
from pathlib import Path

import pytest

from evals.adapters.mock_judge import MockSemanticJudgeAdapter
from evals.calibration import compute_metric_agreement, load_calibration_sample, run_calibration
from evals.exceptions import SemanticJudgeOperationalError
from evals.models import CalibrationStatus, SemanticErrorCategory

pytestmark = pytest.mark.unit

FIXTURE_PATH = Path("tests/fixtures/evals/calibration_sample_dev.json")


def test_compute_metric_agreement_calculates_mae_agreement_and_pearson() -> None:
    """Agreement stats compute exact MAE, ±0.15 agreement rate, and Pearson correlation."""
    stats = compute_metric_agreement([0.9, 0.8, 0.5], [0.85, 0.75, 0.55])
    assert stats.mae == pytest.approx(0.05, abs=1e-4)
    assert stats.agreement_rate == 1.0
    assert stats.pearson_r is not None and stats.pearson_r > 0.95

    flat = compute_metric_agreement([0.8, 0.8], [0.8, 0.8])
    assert flat.mae == 0.0
    assert flat.pearson_r is None


def test_run_calibration_produces_uncalibrated_candidate_and_promoted_record() -> None:
    """Candidate mode leaves status=uncalibrated; promote=True emits calibrated thresholds."""
    samples = load_calibration_sample(FIXTURE_PATH)
    judge = MockSemanticJudgeAdapter()

    candidate = run_calibration(
        samples=samples,
        judge=judge,
        judge_model_id="mock",
        rubric_version="ragas-rubric-v1",
        promote=False,
    )
    assert candidate.status == CalibrationStatus.UNCALIBRATED
    assert candidate.thresholds is None
    assert candidate.agreement is not None
    assert candidate.agreement.sample_size == 3

    promoted = run_calibration(
        samples=samples,
        judge=judge,
        judge_model_id="mock",
        rubric_version="ragas-rubric-v1",
        promote=True,
        faithfulness_threshold=0.75,
        citation_threshold=0.80,
        answer_relevance_target=0.70,
    )
    assert promoted.status == CalibrationStatus.CALIBRATED
    assert promoted.thresholds is not None
    assert promoted.thresholds.faithfulness == 0.75
    assert promoted.thresholds.citation_consistency == 0.80
    assert promoted.thresholds.answer_relevance_target == 0.70


def test_load_calibration_sample_rejects_protected_provenance_and_ids(tmp_path: Path) -> None:
    """Any protected split provenance or protected test_id collision fails loudly."""
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    raw[0]["source_split"] = "protected"
    bad_file = tmp_path / "bad_protected_sample.json"
    bad_file.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(SemanticJudgeOperationalError, match="protected") as exc_info:
        load_calibration_sample(bad_file)
    assert exc_info.value.category == SemanticErrorCategory.PROTECTED_CALIBRATION_PROHIBITED

    with pytest.raises(SemanticJudgeOperationalError, match="protected") as exc_id:
        load_calibration_sample(FIXTURE_PATH, forbidden_test_ids={"TC-CAL-01"})
    assert exc_id.value.category == SemanticErrorCategory.PROTECTED_CALIBRATION_PROHIBITED
