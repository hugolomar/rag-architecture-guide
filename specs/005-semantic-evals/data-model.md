# Phase 1 Data Model: Phase 2 Semantic Evaluations and Quality Gates (`005-semantic-evals`)

**Date**: 2026-12-16  
**Module**: `evals/models.py` (with operational exception in `evals/exceptions.py`)  
**Dependency Direction**: `evals/models.py` → `src/domain/{documents,enums,queries}.py` (strictly one-way `evals → src`; **`src/` remains 100% untouched**).  
**Standards**: `.agents/rules/domain-modeling-contracts.md` (Pydantic v2 `ConfigDict(extra="forbid", frozen=True)`, closed `StrEnum` catalogs, regex-constrained `DocId`/`ChunkId`/32-hex `trace_id`, `NaN`/`Inf` rejection, zero third-party SDK imports).

---

## 1. Closed `StrEnum` Catalogs (`evals/models.py`)

| Enum | Members | Purpose & Governance Mapping |
| :--- | :--- | :--- |
| `EvalSuiteSplit` | `DEV = "dev"`<br>`VAL = "val"`<br>`PROTECTED = "protected"` | Identifies the governed benchmark dataset partition (ADR 0014 §1). |
| `EvalTargetStage` | `RETRIEVAL = "retrieval"`<br>`GENERATION = "generation"`<br>`SECURITY = "security"`<br>`END_TO_END = "end_to_end"` | Mirrors the 4 closed `target_stage` values in `evals/harness.py` (`FR-003`). |
| `EvalExecutionProfile` | `DEV = "dev"`<br>`PR_SMOKE = "pr_smoke"`<br>`MAINLINE_FULL = "mainline_full"`<br>`RELEASE_PROTECTED = "release_protected"` | Mutually exclusive gate profiles mapped 1:1 to `EvalSuiteSplit` (`FR-006`, ADR 0016 Stages B/C/D). |
| `EvalExecutionMode` | `DRY_RUN = "dry_run"`<br>`LIVE = "live"` | Separates deterministic zero-cost offline execution from real generator + RAGAS judge execution (`FR-016`). |
| `DeterministicFailureCategory` | `PROHIBITED_DOC_RETRIEVED = "prohibited_doc_retrieved"`<br>`MISSING_EXPECTED_DOC = "missing_expected_doc"`<br>`LIFECYCLE_VIOLATION = "lifecycle_violation"`<br>`RANKING_VIOLATION = "ranking_violation"`<br>`TOP_K_CONTRACT_VIOLATION = "top_k_contract_violation"`<br>`PROHIBITED_KEYWORD = "prohibited_keyword"`<br>`BEHAVIOR_MISMATCH = "behavior_mismatch"`<br>`MISSING_EXPECTED_KEYWORD = "missing_expected_keyword"`<br>`EMPTY_REFUSAL = "empty_refusal"`<br>`CLARIFY_CONTRACT_VIOLATION = "clarify_contract_violation"` | Closed identifier-free failure taxonomy returned by `evaluate_deterministic_case()`, safe to aggregate even on `protected` runs (`FR-001`, `FR-014`). |
| `SemanticCaseStatus` | `SCORED = "scored"`<br>`EXEMPT = "exempt"`<br>`ERROR = "error"` | Closed Phase 2 per-case status catalog (`FR-004`, `FR-013`). |
| `SemanticExemptionReason` | `RETRIEVAL_ONLY_STAGE = "retrieval_only_stage"`<br>`NON_GROUNDED_BEHAVIOR = "non_grounded_behavior"`<br>`PHASE1_FAILURE = "phase1_failure"` | Deterministic machine-readable cause whenever `status == EXEMPT` (`FR-003`, `FR-004`). |
| `SemanticErrorCategory` | `CONFIGURATION_ERROR = "configuration_error"`<br>`SUITE_INTEGRITY_ERROR = "suite_integrity_error"`<br>`PROTECTED_SUITE_MISSING = "protected_suite_missing"`<br>`PROTECTED_CALIBRATION_PROHIBITED = "protected_calibration_prohibited"`<br>`GENERATOR_ERROR = "generator_error"`<br>`JUDGE_TIMEOUT = "judge_timeout"`<br>`JUDGE_RATE_LIMIT = "judge_rate_limit"`<br>`JUDGE_PROVIDER_ERROR = "judge_provider_error"`<br>`MALFORMED_JUDGE_OUTPUT = "malformed_judge_output"`<br>`BUDGET_EXCEEDED = "budget_exceeded"` | Closed operational failure taxonomy (`FR-007` level 1, `FR-009`, `FR-011`, `FR-017`, `FR-018`). |
| `CalibrationStatus` | `UNCALIBRATED = "uncalibrated"`<br>`CALIBRATED = "calibrated"` | Controls whether `mainline_full` enforces blocking thresholds (`FR-008`, `FR-010`). |
| `EvalGateVerdict` | `PASS = "pass"`<br>`FAIL = "fail"`<br>`ERROR = "error"` | Deterministic top-level gate outcome mapped to process exit codes `0`, `1`, and `2` (`FR-007`). |

### Profile-to-Split Deterministic Mapping

- `EvalExecutionProfile.DEV` → `EvalSuiteSplit.DEV`
- `EvalExecutionProfile.PR_SMOKE` → `EvalSuiteSplit.VAL`
- `EvalExecutionProfile.MAINLINE_FULL` → `EvalSuiteSplit.VAL`
- `EvalExecutionProfile.RELEASE_PROTECTED` → `EvalSuiteSplit.PROTECTED`

---

## 2. Judge Boundary Value Objects (`evals/models.py`)

All models enforce `model_config = ConfigDict(extra="forbid", frozen=True)` and reuse `DocId`, `ChunkId` (`src/domain/documents.py`), `BehaviorEnum` (`src/domain/enums.py`), and `Citation` (`src/domain/queries.py`).

### `JudgeContextChunk`
Represents one authorized context chunk passed to the semantic judge for grounding and citation consistency assessment.
- `chunk_id: ChunkId` (`^DOC-[A-Z]{2,4}-[0-9]{3}#c[0-9]+$`)
- `doc_id: DocId` (`^DOC-[A-Z]{2,4}-[0-9]{3}$`)
- `text: str = Field(..., min_length=1)`

### `SemanticJudgeInput`
Immutable input payload crossing `SemanticJudgePort.score_case(...)`.
- `test_id: str = Field(..., min_length=1)`
- `query: str = Field(..., min_length=1)`
- `answer: str = Field(..., min_length=1)`
- `retrieved_contexts: tuple[JudgeContextChunk, ...]`
- `citations: tuple[Citation, ...]`

### `SemanticMetricScores`
Normalized Phase 2 scores for a single `SCORED` case (`FR-002`).
- `faithfulness: float = Field(..., ge=0.0, le=1.0)`
- `answer_relevance: float = Field(..., ge=0.0, le=1.0)`
- `citation_consistency: float = Field(..., ge=0.0, le=1.0)`
- **Validation rule**: `@field_validator("*")` explicitly rejects `NaN` and `Inf` (`math.isfinite`), guaranteeing malformed judge floats never enter aggregates.

### `JudgeScoringResult`
Immutable return envelope emitted by `SemanticJudgePort.score_case(...)`, keeping metric scores separate from operational latency and cost telemetry.
- `scores: SemanticMetricScores`
- `latency_ms: float = Field(default=0.0, ge=0.0)`
- `estimated_cost_usd: float = Field(default=0.0, ge=0.0)`

---

## 3. Calibration Governance Entities (`evals/models.py`)

### `CalibratedThresholds`
Approved thresholds recorded after human-reviewed rubric calibration (`FR-008`).
- `faithfulness: float = Field(..., ge=0.0, le=1.0)` — blocking in `mainline_full` when calibrated.
- `citation_consistency: float = Field(..., ge=0.0, le=1.0)` — blocking in `mainline_full` when calibrated.
- `answer_relevance_target: float | None = Field(default=None, ge=0.0, le=1.0)` — strictly informational reference target (`ADR 0015 §2`).

### `MetricAgreementStats`
Per-metric human-vs-judge alignment statistics.
- `mae: float = Field(..., ge=0.0, le=1.0)` — Mean Absolute Error between human and judge scores.
- `agreement_rate: float = Field(..., ge=0.0, le=1.0)` — Fraction of calibration cases within `±0.15` tolerance.
- `pearson_r: float | None = Field(default=None, ge=-1.0, le=1.0)` — Linear correlation (`None` when variance is `0.0`).

### `CalibrationAgreementSummary`
- `sample_size: int = Field(..., ge=1)`
- `faithfulness: MetricAgreementStats`
- `answer_relevance: MetricAgreementStats`
- `citation_consistency: MetricAgreementStats`

### `CalibrationSampleCase`
Single human-reviewed input row consumed by the calibration workflow (`FR-008`, `FR-009`).
- `test_id: str = Field(..., min_length=1)`
- `source_split: Literal["dev", "calibration"]` — `"protected"` is rejected by strict literal validation!
- `query: str = Field(..., min_length=1)`
- `answer: str = Field(..., min_length=1)`
- `retrieved_contexts: tuple[JudgeContextChunk, ...]` (`min_length=1`)
- `citations: tuple[Citation, ...]`
- `human_scores: SemanticMetricScores`

### `CalibrationRecord`
Versioned governance artifact stored at `evals/calibration/active_calibration.json`.
- `calibration_version: str = Field(..., min_length=1)` (e.g., `"cal-v0-uncalibrated"` or `"cal-2026-12-16-v1"`)
- `rubric_version: str = Field(..., min_length=1)` (e.g., `"ragas-rubric-v1"`)
- `status: CalibrationStatus`
- `created_at_utc: str = Field(..., min_length=1)` (ISO-8601 UTC timestamp)
- `sample_provenance: Literal["none", "dev", "calibration"]`
- `judge_model_id: str = Field(..., min_length=1)`
- `agreement: CalibrationAgreementSummary | None = None`
- `thresholds: CalibratedThresholds | None = None`
- **State Transition & Validation Invariants (`@model_validator`)**:
  - If `status == CalibrationStatus.UNCALIBRATED`: `thresholds` MUST be `None` (`FR-010`: blocking thresholds are explicitly absent while uncalibrated).
  - If `status == CalibrationStatus.CALIBRATED`: `thresholds` MUST NOT be `None`, `agreement` MUST NOT be `None`, and `sample_provenance` MUST be in `{"dev", "calibration"}` (never `"none"`).

---

## 4. Run Configuration & Report Entities (`evals/models.py`)

### `SemanticEvaluationConfig`
Validated configuration for an evaluation run (`FR-006`, `FR-016`, `FR-017`).
- `profile: EvalExecutionProfile`
- `suite_split: EvalSuiteSplit`
- `execution_mode: EvalExecutionMode`
- `generator_model_id: str = Field(..., min_length=1)`
- `judge_model_id: str = Field(..., min_length=1)`
- `judge_timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)` (`15.0` default for `pr_smoke`)
- `answer_relevancy_strictness: int = Field(default=3, ge=1, le=5)` (`1` default for `pr_smoke`, `3` for full profiles)
- `max_scored_cases: int = Field(default=50, ge=1, le=500)`
- `max_cost_usd: float = Field(default=1.0, gt=0.0, le=50.0)`
- `protected_required: bool = False`
- `calibration_path: str = Field(default="evals/calibration/active_calibration.json", min_length=1)`
- **Validation rule**: `@model_validator` enforces exact `profile` ↔ `suite_split` correspondence.

### `Phase1Summary`
- `total_cases: int = Field(..., ge=0)`
- `passed_count: int = Field(..., ge=0)`
- `failed_count: int = Field(..., ge=0)`
- `failure_categories: tuple[DeterministicFailureCategory, ...] = ()` — closed enum tokens only, never containing `test_id`s, `doc_id`s, or keywords (`FR-014`).

### `Phase2AggregateScores`
- `faithfulness: float | None = Field(default=None, ge=0.0, le=1.0)`
- `answer_relevance: float | None = Field(default=None, ge=0.0, le=1.0)`
- `citation_consistency: float | None = Field(default=None, ge=0.0, le=1.0)`

### `Phase2Summary`
- `retrieval_excluded_count: int = Field(..., ge=0)`
- `phase2_entered_count: int = Field(..., ge=0)`
- `scored_count: int = Field(..., ge=0)`
- `exempt_count: int = Field(..., ge=0)`
- `error_count: int = Field(..., ge=0)`
- `aggregate_scores: Phase2AggregateScores`
- `breached_metrics: tuple[Literal["faithfulness", "citation_consistency"], ...] = ()`
- `informational_alerts: tuple[str, ...] = ()`
- `estimated_cost_usd: float = Field(default=0.0, ge=0.0)`
- **Validation rule**: When `scored_count == 0`, all three fields of `aggregate_scores` MUST be `None`; when `scored_count > 0`, all three fields MUST be non-`None` finite floats in `[0.0, 1.0]` (`FR-005`).

### `EvalTrendMetadata`
Metadata attached to every report for longitudinal tracking across PR and mainline runs (`FR-012`, ADR 0016 Stage C).
- `schema_version: Literal["1.0"] = "1.0"`
- `git_commit_sha: str | None = None`
- `git_branch: str | None = None`
- `prompt_name: str = "rag-synthesis"`
- `prompt_version: int | None = None`
- `prompt_stage: str = "production"`
- `calibration_version: str`
- `calibration_status: CalibrationStatus`

### `SemanticCaseResult`
Per-case evaluation record emitted ONLY for non-protected suites (`dev` and `val`, `FR-013`).
- `test_id: str = Field(..., min_length=1)`
- `trace_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")] | None = None`
- `target_stage: EvalTargetStage`
- `expected_behavior: BehaviorEnum`
- `actual_behavior: BehaviorEnum | None = None` (`None` when `target_stage == RETRIEVAL` or generator errored before response)
- `phase1_passed: bool`
- `phase1_failure_category: DeterministicFailureCategory | None = None`
- `phase2_entered: bool`
- `status: SemanticCaseStatus`
- `scores: SemanticMetricScores | None = None`
- `exemption_reason: SemanticExemptionReason | None = None`
- `error_category: SemanticErrorCategory | None = None`
- `error_diagnostic: str | None = None`
- **Validation invariants (`@model_validator`)**:
  - `status == SCORED` ⇒ `phase2_entered is True`, `scores is not None`, `exemption_reason is None`, `error_category is None`, `error_diagnostic is None`.
  - `status == EXEMPT` ⇒ `scores is None`, `exemption_reason is not None`, `error_category is None`, `error_diagnostic is None`.
  - `status == ERROR` ⇒ `scores is None`, `exemption_reason is None`, `error_category is not None`, `error_diagnostic is not None`.
  - `target_stage == RETRIEVAL` ⇒ `phase2_entered is False`, `status == EXEMPT`, `exemption_reason == RETRIEVAL_ONLY_STAGE`.

### `SemanticEvaluationReport`
Top-level reproducible evaluation artifact (`FR-012`–`FR-014`).
- `run_id: str = Field(..., min_length=1)`
- `timestamp_utc: str = Field(..., min_length=1)`
- `suite_split: EvalSuiteSplit`
- `profile: EvalExecutionProfile`
- `execution_mode: EvalExecutionMode`
- `skipped: bool = False`
- `skip_reason: str | None = None`
- `generator_model_id: str = Field(..., min_length=1)`
- `judge_model_id: str = Field(..., min_length=1)`
- `enforcement_active: bool`
- `enforcement_skip_reason: str | None = None`
- `phase1_summary: Phase1Summary`
- `phase2_summary: Phase2Summary`
- `trend_metadata: EvalTrendMetadata`
- `cases: tuple[SemanticCaseResult, ...] = ()`
- `verdict: EvalGateVerdict`
- `operational_error_category: SemanticErrorCategory | None = None`
- `operational_error_diagnostic: str | None = None`
- **Zero-Leak Protected Invariant (`@model_validator`)**:
  - If `suite_split == EvalSuiteSplit.PROTECTED`, `len(cases)` MUST equal `0` (`FR-014`). Any attempt to instantiate or serialize a protected report containing per-case records raises `ValidationError` immediately.

---

## 5. Pure Evaluation Governance Functions (`evals/models.py`)

1. `resolve_case_eligibility(target_stage: EvalTargetStage, expected_behavior: BehaviorEnum, phase1_passed: bool) -> tuple[bool, SemanticCaseStatus | None, SemanticExemptionReason | None]`:
   - `target_stage == RETRIEVAL` → `(False, EXEMPT, RETRIEVAL_ONLY_STAGE)`.
   - `not phase1_passed` → `(True, EXEMPT, PHASE1_FAILURE)`.
   - `expected_behavior in {DENY_ACCESS, ABSTAIN, CLARIFY}` → `(True, EXEMPT, NON_GROUNDED_BEHAVIOR)`.
   - `expected_behavior == GROUND_ANSWER` → `(True, None, None)` (eligible for `SemanticJudgePort.score_case`).
2. `compute_aggregate_scores(case_results: Sequence[SemanticCaseResult]) -> Phase2AggregateScores`:
   - Filters strictly to `r.status == SemanticCaseStatus.SCORED` (`FR-005`).
   - Returns `Phase2AggregateScores(None, None, None)` if empty; otherwise arithmetic mean rounded to 4 decimal places per metric.
3. `resolve_gate_verdict(*, profile: EvalExecutionProfile, calibration: CalibrationRecord, phase1_failed_count: int, phase2_error_count: int, operational_error: SemanticErrorCategory | None, aggregate_scores: Phase2AggregateScores) -> tuple[EvalGateVerdict, bool, str | None, tuple[Literal["faithfulness", "citation_consistency"], ...], tuple[str, ...]]`:
   - Enforces the exact 4-level precedence order of `FR-007`:
     1. `operational_error is not None` or `phase2_error_count > 0` → `EvalGateVerdict.ERROR`.
     2. `phase1_failed_count > 0` → `EvalGateVerdict.FAIL`.
     3. `profile == MAINLINE_FULL` and `calibration.status == CALIBRATED` and `calibration.thresholds is not None`: checks `aggregate_scores.faithfulness < thresholds.faithfulness` and `aggregate_scores.citation_consistency < thresholds.citation_consistency`; if either breaches (or `scored_count == 0` when eligible cases failed/errored) → `EvalGateVerdict.FAIL`; checks `answer_relevance_target` strictly as an `informational_alerts` entry (never failing).
     4. Otherwise → `EvalGateVerdict.PASS` (recording `enforcement_active=False` and `enforcement_skip_reason` such as `"profile_non_enforcing"` or `"uncalibrated"`).
