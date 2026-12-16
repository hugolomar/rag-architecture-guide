"""Human-versus-judge rubric calibration workflow for Phase 2 semantic evaluations.

Compares SemanticJudgePort scores against human-reviewed non-protected samples,
computes per-metric agreement statistics, and emits versioned CalibrationRecord
artifacts while strictly prohibiting protected hold-out contamination.
"""

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from evals.exceptions import SemanticJudgeOperationalError
from evals.models import (
    CalibratedThresholds,
    CalibrationAgreementSummary,
    CalibrationRecord,
    CalibrationSampleCase,
    CalibrationStatus,
    MetricAgreementStats,
    SemanticErrorCategory,
    SemanticJudgeInput,
)
from evals.ports import SemanticJudgePort

_AGREEMENT_TOLERANCE = 0.15


def load_calibration_sample(
    sample_path: Path,
    *,
    forbidden_test_ids: set[str] | None = None,
) -> list[CalibrationSampleCase]:
    """Load and validate a human-reviewed non-protected calibration sample.

    Args:
        sample_path: Path to the JSON array of reviewed calibration cases.
        forbidden_test_ids: Optional set of protected hold-out test IDs to reject.

    Returns:
        Validated list of CalibrationSampleCase records.

    Raises:
        SemanticJudgeOperationalError: When the file references protected data, is
            missing, or fails strict schema validation.
    """
    if "protected" in sample_path.name.lower() or ".secrets" in sample_path.parts:
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.PROTECTED_CALIBRATION_PROHIBITED,
            "Calibration cannot read from protected hold-out paths",
        )
    if not sample_path.is_file():
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.CONFIGURATION_ERROR,
            f"Calibration sample file not found: {sample_path}",
        )
    try:
        raw = json.loads(sample_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.CONFIGURATION_ERROR,
            f"Failed to parse calibration sample JSON: {exc}",
        ) from exc

    if not isinstance(raw, list) or not raw:
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.CONFIGURATION_ERROR,
            "Calibration sample must be a non-empty JSON array",
        )

    for entry in raw:
        if isinstance(entry, dict) and str(entry.get("source_split", "")).lower() == "protected":
            raise SemanticJudgeOperationalError(
                SemanticErrorCategory.PROTECTED_CALIBRATION_PROHIBITED,
                "Calibration sample contains protected split provenance, which is prohibited",
            )

    try:
        samples = TypeAdapter(list[CalibrationSampleCase]).validate_python(raw)
    except ValidationError as exc:
        raise SemanticJudgeOperationalError(
            SemanticErrorCategory.CONFIGURATION_ERROR,
            f"Invalid calibration sample schema: {exc}",
        ) from exc

    if forbidden_test_ids:
        collisions = {case.test_id for case in samples} & forbidden_test_ids
        if collisions:
            raise SemanticJudgeOperationalError(
                SemanticErrorCategory.PROTECTED_CALIBRATION_PROHIBITED,
                "Calibration sample contains test_id(s) belonging to the protected hold-out suite",
            )

    return samples


def compute_metric_agreement(
    human_values: list[float],
    judge_values: list[float],
) -> MetricAgreementStats:
    """Compute MAE, ±0.15 tolerance agreement rate, and Pearson correlation.

    Args:
        human_values: Human-reviewed scores in [0.0, 1.0].
        judge_values: Judge-emitted scores in [0.0, 1.0].

    Returns:
        MetricAgreementStats summarizing human-vs-judge alignment.
    """
    n = len(human_values)
    diffs = [abs(h - j) for h, j in zip(human_values, judge_values)]
    mae = round(sum(diffs) / n, 4)
    agreement_rate = round(sum(1 for d in diffs if d <= _AGREEMENT_TOLERANCE) / n, 4)

    mean_h = sum(human_values) / n
    mean_j = sum(judge_values) / n
    var_h = sum((h - mean_h) ** 2 for h in human_values)
    var_j = sum((j - mean_j) ** 2 for j in judge_values)
    if var_h <= 1e-12 or var_j <= 1e-12:
        pearson_r: float | None = None
    else:
        cov = sum((h - mean_h) * (j - mean_j) for h, j in zip(human_values, judge_values))
        pearson_r = round(max(min(cov / math.sqrt(var_h * var_j), 1.0), -1.0), 4)

    return MetricAgreementStats(mae=mae, agreement_rate=agreement_rate, pearson_r=pearson_r)


def _derive_conservative_threshold(values: list[float]) -> float:
    """Derive a conservative threshold from the lower tail of scored calibration cases."""
    ordered = sorted(values)
    idx = max(0, int(len(ordered) * 0.10))
    return round(ordered[idx], 4)


def run_calibration(
    *,
    samples: list[CalibrationSampleCase],
    judge: SemanticJudgePort,
    judge_model_id: str,
    rubric_version: str = "ragas-rubric-v1",
    promote: bool = False,
    faithfulness_threshold: float | None = None,
    citation_threshold: float | None = None,
    answer_relevance_target: float | None = None,
) -> CalibrationRecord:
    """Execute judge scoring over reviewed samples and construct a CalibrationRecord.

    Args:
        samples: Validated non-protected CalibrationSampleCase list.
        judge: SemanticJudgePort implementation.
        judge_model_id: Identifier of the judge model used for calibration.
        rubric_version: Version identifier of the scoring rubric.
        promote: When True, emits status=CALIBRATED with approved thresholds.
        faithfulness_threshold: Optional explicit faithfulness blocking threshold.
        citation_threshold: Optional explicit citation consistency blocking threshold.
        answer_relevance_target: Optional informational answer relevance reference target.

    Returns:
        Validated CalibrationRecord artifact.
    """
    human_faith: list[float] = []
    human_rel: list[float] = []
    human_cit: list[float] = []
    judge_faith: list[float] = []
    judge_rel: list[float] = []
    judge_cit: list[float] = []

    for case in samples:
        result = judge.score_case(
            SemanticJudgeInput(
                test_id=case.test_id,
                query=case.query,
                answer=case.answer,
                retrieved_contexts=case.retrieved_contexts,
                citations=case.citations,
            )
        )
        human_faith.append(case.human_scores.faithfulness)
        human_rel.append(case.human_scores.answer_relevance)
        human_cit.append(case.human_scores.citation_consistency)
        judge_faith.append(result.scores.faithfulness)
        judge_rel.append(result.scores.answer_relevance)
        judge_cit.append(result.scores.citation_consistency)

    agreement = CalibrationAgreementSummary(
        sample_size=len(samples),
        faithfulness=compute_metric_agreement(human_faith, judge_faith),
        answer_relevance=compute_metric_agreement(human_rel, judge_rel),
        citation_consistency=compute_metric_agreement(human_cit, judge_cit),
    )

    provenance: Literal["dev", "calibration"] = (
        "dev" if all(s.source_split == "dev" for s in samples) else "calibration"
    )
    now = datetime.now(UTC)
    version = f"cal-{now.strftime('%Y-%m-%d-%H%M%S')}"
    thresholds: CalibratedThresholds | None = None
    status = CalibrationStatus.UNCALIBRATED

    if promote:
        status = CalibrationStatus.CALIBRATED
        thresholds = CalibratedThresholds(
            faithfulness=(
                faithfulness_threshold
                if faithfulness_threshold is not None
                else _derive_conservative_threshold(judge_faith)
            ),
            citation_consistency=(
                citation_threshold
                if citation_threshold is not None
                else _derive_conservative_threshold(judge_cit)
            ),
            answer_relevance_target=answer_relevance_target,
        )

    return CalibrationRecord(
        calibration_version=version,
        rubric_version=rubric_version,
        status=status,
        created_at_utc=now.isoformat().replace("+00:00", "Z"),
        sample_provenance=provenance,
        judge_model_id=judge_model_id,
        agreement=agreement,
        thresholds=thresholds,
    )
