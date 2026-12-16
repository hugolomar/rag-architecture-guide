# Tasks: Phase 2 Semantic Evaluations and Quality Gates (`005-semantic-evals`)

**Input**: Design documents from `/specs/005-semantic-evals/`  
**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/semantic-evals-ports-and-cli.md](contracts/semantic-evals-ports-and-cli.md), [quickstart.md](quickstart.md)

**Tests**: Test-First Development (TDD) is **MANDATORY** per Constitution Article 11. Within Foundational and every User Story phase, write failing unit, contract, or integration tests **before** writing the corresponding implementation code. Every test module under `tests/unit/`, `tests/contract/`, and `tests/integration/` MUST declare `pytestmark = pytest.mark.unit` / `contract` / `integration` (`--strict-markers` in `pyproject.toml`) and use `match=...` on `pytest.raises` for `AssertionError`/`RuntimeError`/`ValueError` (Ruff `PT011`).

**Scope Invariant**: **`src/` MUST remain 100% untouched** across all tasks (strict one-way `evals/ → src/` dependency direction; zero evaluation/CI DTOs or RAGAS code in runtime containers). Never read or inspect `evals/.secrets/protected_set.json` (use synthetic 7-case fixtures in tests).

**Organization**: Tasks are grouped by User Story (`US1`–`US5`) so each increment is independently testable and verifiable.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: User story label (`[US1]`, `[US2]`, `[US3]`, `[US4]`, `[US5]`) — used strictly in User Story phases
- Every task includes exact repository-relative file paths and verbatim contract/data-model constraints

---

## Phase 1: Setup (Shared Infrastructure & Dependencies)

**Purpose**: Lock `ragas>=0.4,<0.5` in the dev dependency group on Python 3.14, configure multi-root `import-linter` boundaries (`src` + `evals`), declare provider-agnostic `EVAL_*` configuration placeholders, and seed the baseline uncalibrated calibration artifact.

- [x] T001 Add `ragas>=0.4,<0.5` exclusively to `[dependency-groups] dev` in `pyproject.toml` (adding a minimal `[[tool.mypy.overrides]]` entry for `ragas.*` only if required by `mypy --strict` on Python 3.14), regenerate deterministic `uv.lock` via `uv lock`, and verify clean Python 3.14 wheel installation via `uv sync --frozen`
- [x] T002 [P] Create empty package `evals/adapters/__init__.py` and update `.importlinter` from single `root_package = src` to multi-root `root_packages = src` and `evals`, adding `runtime-evals-isolation` (forbidding `src` from importing `evals` or `ragas`), `evals-orchestration-isolation` (forbidding `evals.models`, `evals.exceptions`, `evals.ports`, `evals.harness`, `evals.semantic_orchestrator`, and `evals.calibration` from importing `evals.adapters`, `ragas`, or `litellm`), and `evals-adapters-isolation` (forbidding `evals.adapters` from importing `evals.semantic_orchestrator`, `evals.calibration`, `evals.cli`, or `evals.runners`)
- [x] T003 [P] Add provider-agnostic Phase 2 evaluation environment variables (`EVAL_EXECUTION_MODE=dry_run`, `EVAL_GENERATOR_MODEL=gemini/gemini-3.8-flash`, `EVAL_GENERATOR_API_KEY=`, `EVAL_JUDGE_MODEL=gemini/gemini-3.8-flash`, `EVAL_JUDGE_API_KEY=`, `EVAL_JUDGE_TIMEOUT_SECONDS=30.0`, `EVAL_MAX_SCORED_CASES=50`, `EVAL_MAX_COST_USD=1.00`, `EVAL_CALIBRATION_PATH=evals/calibration/active_calibration.json`) with clear comments documenting any LiteLLM `<provider>/<model>` support to `.env.example` (leaving existing `GEMINI_API_KEY` and `LLM_MODEL_NAME` lines untouched)
- [x] T004 [P] Create initial baseline uncalibrated governance artifact `evals/calibration/active_calibration.json` with `calibration_version="cal-v0-uncalibrated"`, `rubric_version="ragas-rubric-v1"`, `status="uncalibrated"`, `sample_provenance="none"`, `judge_model_id="uncalibrated"`, `agreement=null`, and `thresholds=null`

---

## Phase 2: Foundational (Pure Evaluation Models, Nominal Port, Deterministic Gate & Shared Corpus Pipeline)

**Purpose**: Establish strict Pydantic v2 evaluation models (`evals/models.py`), operational exception (`evals/exceptions.py`), nominal ABC port (`evals/ports.py`), complete deterministic Phase 1 wrapper (`evals/harness.py`), and shared hermetic corpus pipeline (`evals/pipeline.py` reused by `evals/conftest.py`) that all 5 user stories depend on.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete and all foundational tests pass.

### Foundational Tests (Write FIRST — ensure they FAIL before implementation)

- [x] T005 [P] Write unit tests in `tests/unit/test_evaluation_models.py` verifying all 10 closed `StrEnum` catalogs (`EvalSuiteSplit`, `EvalTargetStage`, `EvalExecutionProfile`, `EvalExecutionMode`, `DeterministicFailureCategory`, `SemanticCaseStatus`, `SemanticExemptionReason`, `SemanticErrorCategory`, `CalibrationStatus`, `EvalGateVerdict`), `ConfigDict(extra="forbid", frozen=True)` strictness, `DocId`/`ChunkId`/32-hex `trace_id` regexes, `NaN`/`Inf` rejection in `SemanticMetricScores`, `CalibrationRecord` state invariants (`uncalibrated` requires `thresholds=None`; `calibrated` requires non-null `thresholds`, `agreement`, and `sample_provenance in {"dev", "calibration"}`), `SemanticEvaluationConfig` profile-to-split parity, `SemanticCaseResult` mutual exclusivity across `scored`/`exempt`/`error`, `SemanticEvaluationReport` zero-leak validator rejecting non-empty `cases` when `suite_split == PROTECTED`, `resolve_case_eligibility`, `compute_aggregate_scores` (`null` when 0 `scored`), and 4-level `resolve_gate_verdict` precedence (`ERROR` > Phase 1 `FAIL` > calibrated `mainline_full` `FAIL` > `PASS`)
- [x] T006 [P] Update `tests/contract/test_architecture_contracts.py` to assert `SemanticJudgePort` (`evals/ports.py`) inherits from `abc.ABC` with `@abstractmethod` and to verify `.importlinter` declares multi-root `root_packages` (`src` and `evals`) plus `runtime-evals-isolation`, `evals-orchestration-isolation`, and `evals-adapters-isolation`
- [x] T007 [P] Extend `evals/test_harness_selfcheck.py` with tests for `evaluate_deterministic_case()` verifying it executes both `assert_phase1_retrieval` (for `PHASE1_STAGES`) and `assert_phase2_generation` (for `PHASE2_STAGES`) and classifies failures into closed `DeterministicFailureCategory` enum values without leaking document IDs or keywords

### Foundational Implementation

- [x] T008 Implement closed `StrEnum` catalogs, Pydantic v2 value objects (`JudgeContextChunk`, `SemanticJudgeInput`, `SemanticMetricScores`, `JudgeScoringResult`, `CalibratedThresholds`, `MetricAgreementStats`, `CalibrationAgreementSummary`, `CalibrationSampleCase`, `CalibrationRecord`, `SemanticEvaluationConfig`, `Phase1Summary`, `Phase2AggregateScores`, `Phase2Summary`, `EvalTrendMetadata`, `SemanticCaseResult`, `SemanticEvaluationReport`), and pure functions (`resolve_case_eligibility`, `compute_aggregate_scores`, `resolve_gate_verdict`) in `evals/models.py` (importing only `src/domain/{documents,enums,queries}.py`, zero external SDKs)
- [x] T009 [P] Implement `SemanticJudgeOperationalError(Exception)` carrying `category: SemanticErrorCategory` and pre-scrubbed `diagnostic: str` in `evals/exceptions.py` (depends on T008)
- [x] T010 [P] Implement nominal ABC contract `SemanticJudgePort(ABC)` with `@abstractmethod def score_case(self, sample: SemanticJudgeInput) -> JudgeScoringResult` in `evals/ports.py` (depends on T008)
- [x] T011 Add non-breaking `evaluate_deterministic_case(case, retrieval_result, gen_result) -> tuple[bool, DeterministicFailureCategory | None]` to `evals/harness.py` wrapping existing `assert_phase1_retrieval` and `assert_phase2_generation` without modifying any existing function signature or behavior (depends on T008)
- [x] T012 Extract shared hermetic in-memory Qdrant, `FastEmbedAdapter`, user-catalog, and `QueryOrchestrator` runtime into `EvalPipelineRuntime` in `evals/pipeline.py` (returning structured `GenerationResult`, prioritized `tuple[JudgeContextChunk, ...]`, and optional 32-hex `trace_id`) and refactor `evals/conftest.py` to delegate to `evals/pipeline.py` while preserving 100% existing `retrieve_fn` and `generate_fn` fixture parity (depends on T008)

**Checkpoint**: Foundation ready — `uv run lint-imports`, `uv run pytest tests/unit/test_evaluation_models.py tests/contract/test_architecture_contracts.py evals/test_harness_selfcheck.py evals/test_suite_integrity.py evals/runners/test_retrieval_dev.py evals/runners/test_regression_val.py` all pass; user story implementation can proceed.

---

## Phase 3: User Story 1 - Phase 2 Semantic Scoring with Strict Phase 1 Isolation (Priority: P1) 🎯 MVP

**Goal**: Execute Phase 2 semantic scoring (`faithfulness`, `answer_relevance`, `citation_consistency`) alongside deterministic Phase 1 checks via `SemanticJudgePort`, excluding `retrieval`-only cases, marking non-grounded passing behaviors (`deny_access`, `abstain`, `clarify`) and Phase 1 failures as `exempt`, guaranteeing Phase 1 hard failures always dominate Phase 2 scores, and emitting reproducible JSON reports correlated with `test_id` and `trace_id`.

**Independent Test**: Run `SemanticEvalOrchestrator` over `dev_set.json` with `MockSemanticJudgeAdapter`; verify `retrieval` cases never call the judge (`phase2_entered=False`, `RETRIEVAL_ONLY_STAGE`), passing refusals/clarifications are `EXEMPT` (`NON_GROUNDED_BEHAVIOR`), Phase 1 failures force `verdict=FAIL` even with `1.0` semantic scores, and per-case results carry `test_id` and `trace_id`.

### Tests for User Story 1 (Write FIRST — ensure they FAIL before implementation)

- [x] T013 [P] [US1] Write unit tests for `MockSemanticJudgeAdapter` in `tests/unit/test_mock_semantic_judge_adapter.py` verifying nominal inheritance from `SemanticJudgePort`, deterministic `[0.0, 1.0]` scoring across repeated calls, `estimated_cost_usd=0.0`, zero network calls, zero `test_id`-based branching (Constitution Article 9), and `0.0` `citation_consistency` when `citations` is empty or references unretrieved chunks
- [x] T014 [P] [US1] Write unit tests for `SemanticEvalOrchestrator` in `tests/unit/test_semantic_eval_orchestrator.py` covering `retrieval`-stage exclusion from judge calls (`SC-002`), `ground_answer` scoring (`status=SCORED`), non-grounded behavior exemption (`deny_access`, `abstain`, `clarify` → `NON_GROUNDED_BEHAVIOR`), Phase 1 failure dominance over perfect `1.0` Phase 2 scores (`SC-001`), all-exempt `null` aggregate scores, and `test_id` + 32-hex/`None` `trace_id` correlation in emitted `SemanticEvaluationReport`

### Implementation for User Story 1

- [x] T015 [P] [US1] Implement `MockSemanticJudgeAdapter(SemanticJudgePort)` in `evals/adapters/mock_judge.py` computing deterministic `[0.0, 1.0]` `faithfulness`, `answer_relevance`, and `citation_consistency` strictly from `SemanticJudgeInput` token/citation overlap with zero `test_id` heuristics and `estimated_cost_usd=0.0`, and register `(MockSemanticJudgeAdapter, SemanticJudgePort)` in `tests/contract/test_architecture_contracts.py`
- [x] T016 [US1] Implement core `SemanticEvalOrchestrator` in `evals/semantic_orchestrator.py` (accepting `SemanticJudgePort`, pipeline retrieval/generation callbacks, `SemanticEvaluationConfig`, and `CalibrationRecord`, coordinating `evaluate_deterministic_case`, `resolve_case_eligibility`, `SemanticJudgePort.score_case`, `compute_aggregate_scores`, `resolve_gate_verdict`, and `SemanticEvaluationReport` serialization without importing `evals.adapters`, `ragas`, or `litellm`) (depends on T011, T012)
- [x] T017 [US1] Verify US1 checkpoint by running `uv run pytest tests/unit/test_mock_semantic_judge_adapter.py tests/unit/test_semantic_eval_orchestrator.py tests/contract/test_architecture_contracts.py` and `uv run lint-imports` (depends on T015, T016)

**Checkpoint**: User Story 1 (MVP) is independently functional and verifiable — deterministic Phase 1 dominance, governed behavior eligibility, and correlated structured reports work end-to-end offline.

---

## Phase 4: User Story 2 - Pull-Request Smoke Recording and Mainline Calibrated Enforcement (Priority: P1)

**Goal**: Support `dev`, `pr_smoke` (fast non-blocking PR recording on `val_set.json` with `strictness=1` and `15.0s` timeout), and `mainline_full` (full `val_set.json` profile enforcing calibrated `faithfulness` and `citation_consistency` thresholds only when `status == CALIBRATED`, keeping `answer_relevance` informational) via the `python -m evals.cli run` CLI with deterministic exit codes `0`/`1`/`2` and `EvalTrendMetadata`.

**Independent Test**: Run `python -m evals.cli run` in `dry_run` mode against `val_set.json` under `pr_smoke` (exits `0` even with low semantic scores), `mainline_full` with `uncalibrated` record (`enforcement_active=False`, exits `0`), and `mainline_full` with `calibrated` record (exits `1` on `faithfulness`/`citation_consistency` breach; exits `0` with informational alert on `answer_relevance` breach).

### Tests for User Story 2 (Write FIRST — ensure they FAIL before implementation)

- [x] T018 [P] [US2] Extend `tests/unit/test_semantic_eval_orchestrator.py` to test `pr_smoke` non-blocking exit/verdict (`SC-003`), `mainline_full` with `uncalibrated` record (`enforcement_active=False`, `enforcement_skip_reason="uncalibrated"`), `mainline_full` with `calibrated` record blocking on `faithfulness` or `citation_consistency` breach (`verdict=FAIL`, `breached_metrics` populated), `answer_relevance` staying informational (`verdict=PASS`, `informational_alerts` populated), and `EvalTrendMetadata` git/prompt/calibration provenance
- [x] T019 [P] [US2] Write CLI integration tests in `tests/integration/test_semantic_evals_cli_integration.py` invoking `evals.cli.main([...])` (plus at least one real `subprocess.run` smoke check for process exit codes) in `dry_run` mode across `--profile dev`, `--profile pr_smoke`, and `--profile mainline_full` (both uncalibrated and calibrated temporary calibration files), asserting JSON report schema validity, exit codes `0`/`1`, `< 30s` execution, and identical `aggregate_scores` across two back-to-back `dry_run` invocations (`SC-003`, `SC-004`, `SC-005`)

### Implementation for User Story 2

- [x] T020 [US2] Add calibration record loading (`load_calibration_record`), profile default resolution (`pr_smoke` `strictness=1`/`timeout=15.0s` vs `mainline_full` `strictness=3`/`timeout=30.0s`), and `EvalTrendMetadata` assembly (git commit/branch, prompt metadata, calibration version/status) in `evals/semantic_orchestrator.py` (depends on T016)
- [x] T021 [US2] Implement CLI Composition Root `evals/cli.py` with `run` subcommand (`--profile`, `--mode`, `--output`, `--calibration-path`, `--judge-timeout-seconds`, `--max-scored-cases`, `--max-cost-usd`), `dry_run` adapter wiring (`EvalPipelineRuntime` + `MockGenerationAdapter` + `MockSemanticJudgeAdapter`), atomic JSON report writing, and deterministic exit code mapping (`PASS` → `0`, `FAIL` → `1`, `ERROR` → `2`) (depends on T015, T020)

**Checkpoint**: User Stories 1 and 2 work end-to-end via `python -m evals.cli run` across `dev`, `pr_smoke`, and `mainline_full` (uncalibrated and calibrated).

---

## Phase 5: User Story 3 - Rubric Calibration Workflow Without Hold-Out Contamination (Priority: P2)

**Goal**: Provide a human-vs-judge rubric calibration workflow (`evals/calibration.py` + `python -m evals.cli calibrate`) computing per-metric `mae`, `agreement_rate` (`±0.15`), and `pearson_r` on non-protected reviewed samples, emitting versioned `CalibrationRecord` JSON (`uncalibrated` candidate vs `--promote` `calibrated`), and strictly rejecting any input referencing or matching the `protected` hold-out suite.

**Independent Test**: Run `python -m evals.cli calibrate --sample tests/fixtures/evals/calibration_sample_dev.json --mode dry_run --output <tmp> --promote` and verify a valid `calibrated` record is emitted and usable by `mainline_full`; supply a sample with `source_split="protected"` or a protected `test_id` and verify immediate exit code `2` without modifying output.

### Tests for User Story 3 (Write FIRST — ensure they FAIL before implementation)

- [x] T022 [P] [US3] Create synthetic non-protected human-reviewed calibration fixture `tests/fixtures/evals/calibration_sample_dev.json` (using `source_split="dev"` and synthetic non-secret chunks/citations) and write unit tests in `tests/unit/test_rubric_calibration.py` verifying `mae`, `agreement_rate` (`±0.15`), `pearson_r` (including `None` when variance is `0.0`), candidate (`status=UNCALIBRATED`, `thresholds=None`) vs promoted (`status=CALIBRATED`, approved `thresholds`) output, and hard rejection (`SemanticErrorCategory.PROTECTED_CALIBRATION_PROHIBITED`) when any row uses `source_split="protected"`, references `protected_set.json`, or collides with a protected `test_id`
- [x] T023 [P] [US3] Extend `tests/integration/test_semantic_evals_cli_integration.py` with end-to-end tests for `python -m evals.cli calibrate` (candidate mode, `--promote` round-trip into `mainline_full`, and protected-sample rejection returning exit code `2` without overwriting existing calibration file)

### Implementation for User Story 3

- [x] T024 [US3] Implement pure rubric calibration workflow (`load_calibration_sample`, `compute_metric_agreement`, `run_calibration`) in `evals/calibration.py` depending strictly on `SemanticJudgePort` and `evals/models.py` (zero `ragas`, `litellm`, or `evals.adapters` imports), rejecting any `protected` provenance or protected `test_id` (`FR-009`)
- [x] T025 [US3] Wire the `calibrate` subcommand (`--sample`, `--mode`, `--output`, `--rubric-version`, `--faithfulness-threshold`, `--citation-threshold`, `--answer-relevance-target`, `--promote`) in `evals/cli.py` returning exit code `0` on success and `2` on protected/input/operational errors (depends on T021, T024)

**Checkpoint**: User Story 3 verified — human-vs-judge calibration produces versioned `CalibrationRecord` artifacts and blocks protected hold-out contamination.

---

## Phase 6: User Story 4 - Protected Release Gate Isolation and Zero Leakage (Priority: P2)

**Goal**: Support `release_protected` profile with clean local skip when `protected_set.json` is absent and `RAG_PROTECTED_REQUIRED != 1`, immediate exit code `2` when `RAG_PROTECTED_REQUIRED=1` and the file is absent/unreadable, and strict zero-leakage reporting (`cases == ()`, closed `DeterministicFailureCategory` counts only, zero queries/answers/evidence/keywords/`doc_id`s in stdout, stderr, or JSON).

**Independent Test**: Run `python -m evals.cli run --profile release_protected --mode dry_run` against (a) a nonexistent path without `RAG_PROTECTED_REQUIRED` (exits `0`, `skipped=True`), (b) a nonexistent path with `RAG_PROTECTED_REQUIRED=1` (exits `2`, `PROTECTED_SUITE_MISSING`), and (c) a synthetic 7-case fixture containing canary strings/keywords/`doc_id`s verifying 0% canary presence in stdout, stderr, and JSON report (`SC-006`).

### Tests for User Story 4 (Write FIRST — ensure they FAIL before implementation)

- [x] T026 [P] [US4] Extend `tests/unit/test_semantic_eval_orchestrator.py` and `tests/integration/test_semantic_evals_cli_integration.py` with synthetic 7-case protected fixture tests (never accessing `evals/.secrets/protected_set.json`) verifying: (a) absent file + `RAG_PROTECTED_REQUIRED` unset → exit `0` and `skipped=True`, (b) absent file + `RAG_PROTECTED_REQUIRED=1` → exit `2` and `PROTECTED_SUITE_MISSING`, (c) suite count/schema drift (e.g., 6-case or malformed JSON protected file) → exit `2` and `SUITE_INTEGRITY_ERROR` before any judge call, (d) valid synthetic 7-case suite → `cases == []` and zero canary query text, answer text, chunk text, keywords, or `doc_id`s in stdout, stderr, or JSON output, and (e) synthetic Phase 1 failure on protected suite → exit `1` with only closed `DeterministicFailureCategory` in `phase1_summary.failure_categories`

### Implementation for User Story 4

- [x] T027 [US4] Implement `release_protected` missing-suite skip vs required-error (`PROTECTED_SUITE_MISSING`), suite count/schema drift capture (`AssertionError`/`ValueError`/`json.JSONDecodeError` from `load_*_suite()` → `SUITE_INTEGRITY_ERROR`, exit code `2` before any judge call), and zero-leak `SemanticEvaluationReport` builder (`cases=()` enforced by schema, closed `DeterministicFailureCategory` aggregation only) in `evals/semantic_orchestrator.py` (depends on T020)
- [x] T028 [US4] Enforce zero-leak CLI stdout/stderr summary formatting for `release_protected` (printing only `run_id`, `profile`, `execution_mode`, aggregate counts, aggregate metric numbers, and `verdict`) and wire `RAG_PROTECTED_SUITE_PATH` / `RAG_PROTECTED_REQUIRED` handling in `evals/cli.py` (depends on T021, T027)

**Checkpoint**: User Story 4 verified — protected release gate enforces hold-out isolation with 0% leakage across logs and artifacts.

---

## Phase 7: User Story 5 - Offline Dry-Run Mode, Live Provider Configuration, and Explicit Failure Handling (Priority: P2)

**Goal**: Implement `RagasSemanticJudgeAdapter` (`evals/adapters/ragas_judge.py`) with LiteLLM judge routing, local `FastEmbedAdapter` → `BaseRagasEmbeddings` bridge, 1–5 `RubricsScore` for `citation_consistency`, `NaN`/`Inf` rejection, and scrubbed `SemanticJudgeOperationalError`; wire `live` mode in `evals/cli.py` with provider-agnostic API key resolution (`EVAL_GENERATOR_API_KEY` / `EVAL_JUDGE_API_KEY` + LiteLLM prefix fallback), pre-flight config validation, generator/judge error handling, budget enforcement (`max_scored_cases`, `max_cost_usd`), partial artifact flush, and active observer shutdown flush.

**Independent Test**: Verify `RagasSemanticJudgeAdapter` via mocked RAGAS/LiteLLM calls (normal scores, `pr_smoke` `strictness=1` vs `mainline_full` `strictness=3`, empty/invalid citation `0.0` guard, `NaN` → `MALFORMED_JUDGE_OUTPUT`, timeout/rate-limit/provider errors, zero `os.environ` mutation), and verify `live` CLI pre-flight missing-key failure (`exit 2`, zero secret printing), `GENERATOR_ERROR`, `BUDGET_EXCEEDED`, and partial artifact flush (`SC-007`).

### Tests for User Story 5 (Write FIRST — ensure they FAIL before implementation)

- [x] T029 [P] [US5] Write unit tests for `RagasSemanticJudgeAdapter` in `tests/unit/test_ragas_semantic_judge_adapter.py` verifying nominal inheritance from `SemanticJudgePort`, lazy `ragas` import, explicit LiteLLM routing without mutating `os.environ`, local `EmbedderPort` → `BaseRagasEmbeddings` bridge (zero OpenAI embedding key needed), `Faithfulness` + clamped `ResponseRelevancy` (`strictness=1` vs `3`) + 1–5 `RubricsScore` normalized `(raw - 1.0) / 4.0` for `citation_consistency`, immediate `0.0` on empty or unretrieved citations, `NaN`/`Inf`/`None` raising `SemanticJudgeOperationalError(MALFORMED_JUDGE_OUTPUT)`, timeout/rate-limit/provider exception translation with scrubbed diagnostics (`AITraceRedactor`), and `estimated_cost_usd` extraction
- [x] T030 [P] [US5] Register `(RagasSemanticJudgeAdapter, SemanticJudgePort)` in `tests/contract/test_architecture_contracts.py`
- [x] T031 [P] [US5] Extend `tests/unit/test_semantic_eval_orchestrator.py` and `tests/integration/test_semantic_evals_cli_integration.py` to test `live` mode pre-flight config validation (missing provider key → exit `2` naming env var without printing secrets), provider-agnostic key resolution (`EVAL_GENERATOR_API_KEY` / `EVAL_JUDGE_API_KEY` + prefix fallback for `gemini/`, `openai/`, `anthropic/`, `ollama/`), `QueryOrchestrator` `TimeoutError`/`GenerationProviderError` → `GENERATOR_ERROR` + exit `2`, judge timeout/rate-limit/malformed output → `status=ERROR` + partial artifact flush + exit `2`, `max_scored_cases` / `max_cost_usd` → `BUDGET_EXCEEDED` + exit `2`, and credential scrubbing in all diagnostics (`SC-007`)

### Implementation for User Story 5

- [x] T032 [US5] Implement `RagasSemanticJudgeAdapter(SemanticJudgePort)` and `_FastEmbedRagasEmbeddings` bridge in `evals/adapters/ragas_judge.py` (lazy `ragas` import, explicit LiteLLM routing with `temperature=0.0`, `timeout_seconds`, and explicit `api_key` without mutating `os.environ`, `Faithfulness`, `ResponseRelevancy` with configurable `strictness` + `[0.0, 1.0]` clamping, 1–5 `RubricsScore` for `citation_consistency` normalized via `(raw - 1.0) / 4.0`, `NaN`/`Inf`/`None` → `MALFORMED_JUDGE_OUTPUT`, and `AITraceRedactor` diagnostic scrubbing)
- [x] T033 [US5] Add generator failure capture (`TimeoutError`, `GenerationProviderError` → `GENERATOR_ERROR`), judge operational error capture, `max_scored_cases` and `max_cost_usd` budget guardrails (`BUDGET_EXCEEDED`), credential scrubbing via `AITraceRedactor.scrub_text`, and partial report flushing on operational errors in `evals/semantic_orchestrator.py` (depends on T027)
- [x] T034 [US5] Wire `live` mode in `evals/cli.py` with provider-agnostic API key resolution (`EVAL_GENERATOR_API_KEY` / `EVAL_JUDGE_API_KEY` + prefix fallback), fail-fast pre-flight validation (`CONFIGURATION_ERROR` → exit `2`), `LiteLLMGenerationAdapter` + `RagasSemanticJudgeAdapter` construction, and optional `AIObservabilityPort.flush_and_shutdown()` in `try...finally` (depends on T028, T032, T033)

**Checkpoint**: User Story 5 verified — both `dry_run` and `live` modes work with provider-agnostic configuration, budget/timeout guardrails, scrubbed diagnostics, and deterministic exit codes `0`/`1`/`2`.

---

## Phase 8: Polish, Documentation & Full Quality Gate Verification

**Purpose**: Synchronize repository documentation, verify `src/` remained 100% untouched, run the complete automated quality gate suite, and validate all runnable `quickstart.md` scenarios.

- [x] T035 [P] Update `README.md` to document the `005-semantic-evals` Phase 2 semantic evaluation milestone, `python -m evals.cli run` / `calibrate` commands, execution profiles (`dev`, `pr_smoke`, `mainline_full`, `release_protected`), and `dry_run` vs `live` modes
- [x] T036 Run full repository quality gate `bash scripts/check.sh` (`ruff check`, `ruff format --check`, `mypy --strict` across `src tests evals`, multi-root `lint-imports`, `pytest tests/unit tests/contract evals/test_suite_integrity.py`), plus `uv run pytest evals/test_harness_selfcheck.py evals/runners/test_retrieval_dev.py evals/runners/test_regression_val.py tests/integration/test_semantic_evals_cli_integration.py`, verify `git diff --stat src/` is empty, and fix any lint, typing, docstring, or boundary issues
- [x] T037 Validate end-to-end runnable scenarios (`Scenarios 1–4`, plus optional `Scenario 5` if live API credentials are configured) from `specs/005-semantic-evals/quickstart.md`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup)**: No dependencies — start with `T001` (`ragas>=0.4,<0.5` on Python 3.14), then `T002`/`T003`/`T004` in parallel.
- **Phase 2 (Foundational)**: Depends on Phase 1 — **BLOCKS all User Stories (`US1`–`US5`)**.
- **Phase 3 (US1 — Core Phase 2 Scoring & Phase 1 Isolation, P1 🎯 MVP)**: Depends on Phase 2.
- **Phase 4 (US2 — PR Smoke & Mainline Calibrated Enforcement, P1)**: Depends on Phase 2 and Phase 3 (`T015`, `T016`).
- **Phase 5 (US3 — Rubric Calibration Workflow, P2)**: Depends on Phase 2 (`T008`, `T010`) and Phase 4 (`T021` for `cli.py` subcommand wiring; `T022`/`T024` can run in parallel with US2).
- **Phase 6 (US4 — Protected Release Gate & Zero Leakage, P2)**: Depends on Phase 4 (`T020`, `T021`).
- **Phase 7 (US5 — RAGAS Live Adapter, Dry-Run/Live Parity & Error Handling, P2)**: `T029`/`T030`/`T032` (`RagasSemanticJudgeAdapter`) depend only on Phase 2 (`T008`–`T010`) and can run in parallel with US2–US4; `T033`/`T034` depend on Phase 6 (`T027`, `T028`).
- **Phase 8 (Polish & Verification)**: Depends on Phases 3–7 completion.

### Parallel Opportunities

```bash
# Phase 1 parallelizable tasks (after or alongside T001):
T002 (evals/adapters/__init__.py + .importlinter) || T003 (.env.example) || T004 (active_calibration.json)

# Phase 2 TDD test authoring in parallel:
T005 (test_evaluation_models.py) || T006 (test_architecture_contracts.py) || T007 (test_harness_selfcheck.py)

# Phase 2 independent modules after T008:
T009 (evals/exceptions.py) || T010 (evals/ports.py) || T011 (evals/harness.py) || T012 (evals/pipeline.py + conftest.py)

# Phase 3 (US1) TDD test authoring in parallel:
T013 (test_mock_semantic_judge_adapter.py) || T014 (test_semantic_eval_orchestrator.py)

# Phase 4 (US2) TDD test authoring in parallel:
T018 (orchestrator profile/calibration tests) || T019 (test_semantic_evals_cli_integration.py)

# Phase 5 (US3) TDD test authoring in parallel:
T022 (calibration_sample_dev.json + test_rubric_calibration.py) || T023 (CLI calibrate integration tests)

# Phase 7 (US5) TDD test authoring in parallel:
T029 (test_ragas_semantic_judge_adapter.py) || T030 (architecture contract registration) || T031 (live config/budget/error tests)
```

---

## Implementation Strategy

### MVP First (Phase 1 + Phase 2 + Phase 3 / US1)
1. Complete **Phase 1 (Setup)** to lock `ragas>=0.4,<0.5` on Python 3.14, configure multi-root `.importlinter` (`src` + `evals`), declare `EVAL_*` variables, and initialize `evals/calibration/active_calibration.json`.
2. Complete **Phase 2 (Foundational)** to build `evals/models.py`, `evals/exceptions.py`, `evals/ports.py`, `evaluate_deterministic_case()` in `evals/harness.py`, and shared `evals/pipeline.py` (with zero modifications to `src/`).
3. Complete **Phase 3 (US1)** to deliver offline deterministic Phase 1 + Phase 2 semantic scoring (`MockSemanticJudgeAdapter` + `SemanticEvalOrchestrator`) with strict Phase 1 dominance and correlated JSON reports.
4. **Validate MVP checkpoint**: `T017` green + `uv run lint-imports` green.

### Incremental Delivery
1. **Add US2 (Phase 4)**: Add `pr_smoke` non-blocking recording, `mainline_full` calibrated enforcement, `EvalTrendMetadata`, and `python -m evals.cli run` (`0`/`1`/`2` exit codes).
2. **Add US3 (Phase 5)**: Add `evals/calibration.py` and `python -m evals.cli calibrate` with protected-split rejection.
3. **Add US4 (Phase 6)**: Add `release_protected` local skip, `RAG_PROTECTED_REQUIRED=1` hard error, and zero-leak report/stdout sanitization.
4. **Add US5 (Phase 7)**: Add `RagasSemanticJudgeAdapter` (LiteLLM + local FastEmbed bridge + 1–5 citation rubric + `NaN` guard), provider-agnostic `live` CLI wiring, and budget/error handling.
5. **Finalize (Phase 8)**: Update `README.md`, pass `bash scripts/check.sh` + integration suites with `git diff --stat src/` empty, and verify `quickstart.md`.
