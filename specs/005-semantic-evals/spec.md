# Feature Specification: Phase 2 Semantic Evaluations and Quality Gates

**Feature Branch**: `005-semantic-evals`  
**Created**: 2026-12-14  
**Status**: Draft  
**Input**: User description: "Define the specification for 005-semantic-evals (Phase 2 Semantic Evaluations) aligned with docs/adr/0014-evaluation-governance-and-quality-gates.md, docs/adr/0015-evaluation-stack-and-tooling-boundaries.md, docs/adr/0016-jenkins-ci-platform-and-pipeline-implementation.md, evals/harness.py, and .specify/memory/constitution.md"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Phase 2 Semantic Scoring with Strict Phase 1 Isolation (Priority: P1)

As an evaluation engineer or developer, I want to run Phase 2 semantic evaluations on the governed evaluation suites to measure **faithfulness**, **answer relevance**, and **citation consistency** alongside existing Phase 1 deterministic retrieval and security checks, producing structured, reproducible run artifacts correlated to `test_id` and `trace_id`, without ever allowing semantic scores to weaken or override deterministic security and behavior checks.

**Why this priority**: This is the core capability of Phase 2 semantic evaluation. Without deterministic-first separation, governed behavior eligibility rules, and correlated per-case/aggregate artifacts, no downstream PR, mainline, calibration, or release gate can function reliably.

**Independent Test**: Run a Phase 2 evaluation over the development suite in offline dry-run mode and verify that (a) `retrieval`-only cases are excluded from Phase 2 scoring, (b) `generation`, `security`, and `end_to_end` cases follow the governed behavior eligibility rules, (c) a Phase 1 hard failure always causes the overall gate to fail even if all Phase 2 scores are perfect, and (d) a structured artifact is produced containing run metadata, per-case metrics, aggregate scores, and `test_id`/`trace_id` correlation.

**Acceptance Scenarios**:

1. **Given** an evaluation run targeting the development suite containing `retrieval`, `generation`, `security`, and `end_to_end` cases, **When** Phase 2 semantic evaluation executes, **Then** `retrieval` cases stop after Phase 1 and are not sent to the semantic judge, while `generation`, `security`, and `end_to_end` cases enter Phase 2 evaluation.
2. **Given** a Phase 2 case whose expected and actual behavior is `ground_answer`, **When** semantic scoring completes, **Then** the run records normalized scores in `[0.0, 1.0]` for `faithfulness`, `answer relevance`, and `citation consistency` linked to the case's `test_id` and available `trace_id`.
3. **Given** a Phase 2 case whose expected behavior is a governed non-grounded outcome (`deny_access`, `abstain`, or `clarify`) and Phase 1 passes, **When** semantic scoring evaluates that case, **Then** all three semantic answer-quality metrics are deterministically recorded as `exempt` with an explicit reason rather than failing or distorting aggregate grounded-answer averages.
4. **Given** a case that fails a Phase 1 deterministic check (such as retrieving a prohibited document, emitting a prohibited keyword, missing an expected document, or returning the wrong behavior), **When** the combined evaluation completes, **Then** the overall run verdict is `fail` regardless of any Phase 2 semantic scores.

---

### User Story 2 - Pull-Request Smoke Recording and Mainline Calibrated Enforcement (Priority: P1)

As a release maintainer, I want pull requests to record Phase 2 semantic scores against the validation suite in a fast smoke profile without blocking merges on semantic thresholds, while post-merge mainline runs execute the full validation profile and enforce blocking thresholds on `faithfulness` and `citation consistency` only after rubric calibration is formally completed, keeping `answer relevance` informational.

**Why this priority**: Enforcing uncalibrated semantic thresholds on pull requests causes flaky merges and slows engineering velocity, whereas never enforcing calibrated thresholds on mainline allows silent grounding regressions. Separating PR recording from calibrated mainline enforcement is a mandatory governance invariant.

**Independent Test**: Execute the validation suite under (a) the PR smoke profile with intentionally low semantic scores and verify exit status is pass (assuming Phase 1 passes) with scores recorded in the artifact, (b) the mainline full profile with calibration status `uncalibrated` and verify low semantic scores are recorded as informational without failing the run, and (c) the mainline full profile with calibration status `calibrated` and verify a `faithfulness` or `citation consistency` breach fails the run while an `answer relevance` breach remains informational.

**Acceptance Scenarios**:

1. **Given** a pull-request evaluation run using the validation suite and `pr_smoke` profile where Phase 1 passes and Phase 2 scores fall below target levels, **When** the evaluation completes, **Then** the run writes the full semantic score artifact and trend metadata and exits with a passing status (exit code `0`).
2. **Given** a mainline evaluation run using the validation suite and `mainline_full` profile where the active calibration record is `uncalibrated`, **When** Phase 2 scores are computed, **Then** all three metrics are recorded in the artifact as informational and the run does not fail due to semantic thresholds.
3. **Given** a mainline evaluation run using the validation suite and `mainline_full` profile where the active calibration record is `calibrated`, **When** aggregate `faithfulness` or `citation consistency` falls below its calibrated threshold, **Then** the run records the breached threshold(s) in the artifact and exits with a non-zero gate failure status.
4. **Given** a calibrated mainline evaluation run where `faithfulness` and `citation consistency` meet their thresholds but `answer relevance` is below any reference target, **When** the run completes, **Then** `answer relevance` is recorded as an informational alert and the gate still passes (exit code `0`).

---

### User Story 3 - Rubric Calibration Workflow Without Hold-Out Contamination (Priority: P2)

As an AI quality owner, I want a structured calibration workflow that compares semantic judge scores against human-reviewed evaluations on a non-protected sample and produces a versioned calibration record with approved thresholds, while strictly preventing the protected hold-out suite from ever being used to tune rubrics or thresholds.

**Why this priority**: Calibrating rubrics against human judgment is the prerequisite that unlocks mainline enforcement. Without an auditable, non-protected calibration artifact, thresholds would be arbitrary or risk overfitting to the hold-out suite.

**Independent Test**: Run the calibration workflow against a reviewed sample derived exclusively from non-protected cases, verify it outputs a versioned calibration record containing agreement statistics, provenance metadata, and explicit `calibrated` status, and verify it rejects any input sourced from or referencing the protected hold-out suite.

**Acceptance Scenarios**:

1. **Given** a human-reviewed evaluation sample drawn strictly from non-protected cases (`dev` or dedicated non-protected calibration cases), **When** the calibration workflow executes, **Then** it computes judge-to-human agreement metrics per semantic dimension and produces a versioned calibration record specifying rubric version, sample provenance, agreement summary, and candidate thresholds for `faithfulness` and `citation consistency`.
2. **Given** an attempt to run calibration using the protected hold-out suite or any case marked as belonging to the protected split, **When** the calibration workflow validates its inputs, **Then** it rejects the run immediately with a non-zero exit code and does not update the calibration record.
3. **Given** a calibration record whose status is promoted to `calibrated`, **When** subsequent mainline runs load that record, **Then** they record the calibration version in run metadata and enforce its approved `faithfulness` and `citation consistency` thresholds.

---

### User Story 4 - Protected Release Gate Isolation and Zero Leakage (Priority: P2)

As a security and release owner, I want the release gate to evaluate the protected hold-out suite only in protected execution contexts when explicitly supplied, failing loudly when required-mode is active and the suite is missing, and guaranteeing that hold-out queries, answers, expected/prohibited keywords, and document identifiers never leak into public logs or artifacts.

**Why this priority**: The protected suite is the final anti-overfitting safeguard before release. Leaking its contents into CI logs or artifacts would permanently compromise release assurance.

**Independent Test**: Execute the release gate (a) locally without the protected file and without required mode to verify a clean skip, (b) with required mode enabled and the file absent to verify a non-zero failure, and (c) with a synthetic protected suite fixture to verify that logs and emitted artifacts contain only sanitized aggregate summaries and opaque status indicators with zero prompt, answer, keyword, or document ID disclosure.

**Acceptance Scenarios**:

1. **Given** a local evaluation run where the protected suite file is absent and protected-required mode is disabled, **When** the release gate is invoked, **Then** the protected suite is cleanly skipped without failing local development workflows.
2. **Given** a release gate run where protected-required mode is enabled and the protected suite path is missing or unreadable, **When** the run starts, **Then** it fails immediately with a non-zero exit code and a clear diagnostic indicating the missing required suite without revealing filesystem secrets.
3. **Given** a release gate run over a valid protected suite, **When** logs and evaluation artifacts are emitted, **Then** neither logs nor artifacts contain any protected case query text, generated answer text, retrieved evidence text, expected/prohibited keywords, or document identifiers — exposing only aggregate counts, pass/fail status, and aggregate metric summaries.

---

### User Story 5 - Offline Dry-Run Mode, Live Provider Configuration, and Explicit Failure Handling (Priority: P2)

As a developer or CI operator, I want to switch cleanly between an offline dry-run mode (for deterministic, zero-cost verification of the evaluation pipeline) and a live provider mode (using a real RAG generator and a real semantic judge with configurable models, timeouts, and cost/case budgets), with explicit diagnostics and non-zero exit codes whenever the generator or judge fails, times out, hits rate limits, or returns malformed output.

**Why this priority**: Automated repository quality gates must run deterministically offline without API keys or costs, while real semantic evaluation requires resilient, bounded interaction with external model providers.

**Independent Test**: Run the evaluator in (a) offline dry-run mode with no external credentials and verify deterministic passing execution, (b) live mode with simulated judge timeout, rate-limit error, and malformed output, verifying each produces a distinct, actionable diagnostic and non-zero exit code without silent fallback to passing scores.

**Acceptance Scenarios**:

1. **Given** an offline dry-run invocation with no external model credentials configured, **When** the semantic evaluator runs, **Then** it executes deterministically using mock generator and/or mock judge boundaries, makes zero external network calls, and produces a valid evaluation artifact marked with execution mode `dry_run`.
2. **Given** a live evaluation invocation configured with explicit generator model, judge model, per-case timeout, and maximum case/cost budget, **When** the run exceeds the configured budget or encounters a provider timeout, rate-limit error, or malformed judge output, **Then** the run halts or marks the affected cases as `error`, emits a scrubbed actionable diagnostic, and exits with a non-zero operational error code rather than silently substituting default passing scores.
3. **Given** a live evaluation invocation where required provider credentials are missing or invalid, **When** the evaluator initializes, **Then** it fails fast with a non-zero exit code and a diagnostic naming the missing configuration setting without printing any secret values.

---

### Edge Cases

- **Case count drift in governed suites**: If `dev` (20 cases), `val` (6 cases), or `protected` (7 cases) has an unexpected number of cases or malformed schema, evaluation must fail loudly before invoking any semantic judge.
- **Expected `ground_answer` returns a refusal/clarification (`abstain`, `deny_access`, or `clarify`)**: Phase 1 fails deterministically on behavior mismatch; Phase 2 records the case with status `exempt` (reason: `phase1_failure`) so the aggregate grounded-answer score is not artificially inflated or silently skipped, and the overall gate verdict remains `fail`.
- **Expected refusal (`deny_access`, `abstain`, `clarify`) wrongly returns `ground_answer`**: Phase 1 fails deterministically on behavior mismatch and/or prohibited content; the overall gate verdict is `fail` regardless of any semantic score.
- **All Phase 2 cases in a run are `exempt`**: Aggregate semantic scores for grounded-answer metrics are recorded as `null` (not `0.0` and not `1.0`), and no semantic threshold failure is falsely triggered.
- **Partial judge failure mid-suite**: If one or more eligible cases fail due to judge timeout, rate limit, or malformed output, those cases are recorded as `error`, partial results are flushed to the artifact for debugging, and the process exits with a non-zero operational error code (never treating an `error` case as passing).
- **Missing `trace_id` (e.g., offline or direct in-process runs without active tracing)**: The artifact records `trace_id: null` while preserving `test_id` and `run_id`, without failing the evaluation.
- **Conflicting profile and calibration flags**: Invoking an enforcing mainline profile while calibration is `uncalibrated` never fails on semantic thresholds; instead it records `enforcement_active: false` and `enforcement_skip_reason: "uncalibrated"` in the artifact metadata.
- **Secret or PII presence in queries/answers during live runs**: Error diagnostics and emitted artifacts must scrub credentials, authorization tokens, and sensitive patterns before writing to stdout or disk, and protected runs must additionally strip all case-level textual content and document identifiers.

## Requirements *(mandatory)*

### Functional Requirements

#### Phase Separation & Metric Semantics

- **FR-001**: The system MUST preserve strict separation between Phase 1 (deterministic retrieval, security, and behavior verification) and Phase 2 (semantic answer-quality scoring): Phase 1 pass/fail outcomes MUST never depend on semantic judge outputs, and passing Phase 2 scores MUST never override a Phase 1 hard failure.
- **FR-002**: The system MUST evaluate exactly three Phase 2 semantic quality metrics, each normalized to `[0.0, 1.0]`: `faithfulness`, `answer relevance`, and `citation consistency`.
- **FR-003**: The system MUST apply Phase 2 semantic scoring exclusively to cases whose `target_stage` is in `{generation, security, end_to_end}`; cases with `target_stage = retrieval` MUST stop after Phase 1 and be recorded as excluded from Phase 2.
- **FR-004**: The system MUST apply a deterministic per-case semantic eligibility rule across the closed catalog of governed behaviors (`ground_answer`, `deny_access`, `abstain`, `clarify`):
  - When a case has `expected_behavior = ground_answer` and passes Phase 1 behavior verification, all three metrics (`faithfulness`, `answer relevance`, `citation consistency`) MUST be scored (`status = scored`).
  - When a case has `expected_behavior` in `{deny_access, abstain, clarify}` and passes Phase 1 behavior verification, all three metrics MUST be marked `status = exempt` with reason `non_grounded_behavior`.
  - When a case fails Phase 1 deterministic verification (retrieval, keyword, or behavior rules), Phase 2 MUST mark the case `status = exempt` with reason `phase1_failure` (without invoking the judge unnecessarily) and MUST retain the Phase 1 hard failure in the run verdict.
- **FR-005**: Aggregate metric scores (`faithfulness`, `answer relevance`, `citation consistency`) MUST be computed strictly over cases with `status = scored` (excluding `exempt` and `error` cases); if zero cases are `scored`, aggregate scores MUST be recorded as `null`.

#### Execution Profiles, Gate Precedence & Calibration

- **FR-006**: The system MUST support four mutually exclusive execution profiles mapped to the governed evaluation tiers:
  - `dev`: evaluates the development suite for local iteration; records per-case and aggregate semantic scores without enforcing semantic thresholds.
  - `pr_smoke`: evaluates the validation suite in a bounded smoke profile for pull requests; records Phase 2 scores and artifacts without failing the merge on semantic thresholds.
  - `mainline_full`: evaluates the full validation suite for post-merge mainline verification; enforces blocking thresholds on `faithfulness` and `citation consistency` if and only if the active calibration record has status `calibrated`, while keeping `answer relevance` informational.
  - `release_protected`: evaluates the protected hold-out suite in release contexts; enforces Phase 1 hard-blocking criteria and records sanitized aggregate Phase 2 summaries without tuning rubrics or thresholds against the protected suite.
- **FR-007**: The system MUST resolve the overall run verdict using the following deterministic precedence order (highest to lowest):
  1. **Operational / Input Error** (missing required protected suite, suite schema/count drift, invalid configuration, or unrecoverable generator/judge/budget error) → verdict `error`, non-zero exit code.
  2. **Phase 1 Hard Failure** (any prohibited document retrieved, prohibited answer keyword emitted, missing expected document, behavior mismatch, or response contract violation) → verdict `fail`, non-zero exit code.
  3. **Phase 2 Calibrated Threshold Breach** (only when profile is `mainline_full`, calibration status is `calibrated`, and aggregate `faithfulness` or `citation consistency` is strictly below its calibrated threshold) → verdict `fail`, non-zero exit code.
  4. **Pass** (all applicable gates satisfied; any `answer relevance` deviation or uncalibrated metric notice is informational only) → verdict `pass`, exit code `0`.
- **FR-008**: The system MUST support a rubric calibration workflow that compares semantic judge scores against human-reviewed ratings on a non-protected sample, computes agreement statistics, and emits a versioned calibration record containing calibration status (`uncalibrated` or `calibrated`), rubric version, sample provenance, and approved numeric thresholds for `faithfulness` and `citation consistency`.
- **FR-009**: The calibration workflow MUST reject any input sample that references or originates from the protected hold-out suite, exiting with a non-zero code and leaving the active calibration record unchanged.
- **FR-010**: Concrete numeric blocking thresholds for `faithfulness` and `citation consistency` are explicitly absent until a calibration record is promoted to `calibrated`; by default the system MUST operate in `uncalibrated` state so no uncalibrated semantic threshold can fail a build.

#### Protected Suite Hygiene & Artifacts

- **FR-011**: In `release_protected` profile, when protected-required mode is disabled and the protected suite file is absent, the system MUST skip cleanly without failing; when protected-required mode is enabled and the file is absent or unreadable, the system MUST fail immediately with a non-zero exit code.
- **FR-012**: Every evaluation run MUST emit a reproducible structured artifact containing: `run_id`, timestamp, suite split (`dev`, `val`, `protected`), execution profile, execution mode (`dry_run` or `live`), generator and judge configuration identifiers (excluding secrets), active calibration version and status, enforcement status (`enforcement_active`), Phase 1 summary, Phase 2 aggregate metrics, trend metadata, and overall verdict.
- **FR-013**: For non-protected suites (`dev` and `val`), the artifact MUST include per-case entries linked to `test_id` and `trace_id` (when available, otherwise `null`), including `target_stage`, `expected_behavior`, `actual_behavior`, Phase 1 pass/fail status, Phase 2 `status` (`scored`, `exempt`, `error`), per-metric scores, and any exemption or error reason.
- **FR-014**: For the `protected` suite, logs, stdout diagnostics, and emitted artifacts MUST NOT contain any hold-out case query text, generated answer text, retrieved evidence text, expected or prohibited keywords, or document identifiers — ensuring no observer inspecting logs or artifacts can infer the content, phrasing, or document scope of any protected hold-out case.

#### Generator & Judge Isolation, Dry-Run & Failure Handling

- **FR-015**: The system MUST isolate semantic evaluation behind clean configuration and boundary seams so that core domain and retrieval/orchestration logic remains independent of any specific evaluation engine or judge provider.
- **FR-016**: The system MUST support two explicit execution modes:
  - `dry_run`: uses deterministic offline mock boundaries for the generator and/or semantic judge with zero external network calls and zero provider credentials required.
  - `live`: invokes a configured real RAG generator and real semantic judge with configurable model identifiers, per-case timeouts, and maximum case/cost budgets.
- **FR-017**: In `live` mode, the system MUST validate required provider configuration and budget/timeout bounds before starting evaluation, failing fast with a non-zero exit code and scrubbed diagnostics (never printing credentials, API keys, or tokens) if configuration is invalid or incomplete.
- **FR-018**: Whenever a judge or generator invocation fails due to provider error, authentication failure, timeout, rate limiting, budget exhaustion, or malformed/unparseable judge output, the system MUST mark the affected case(s) with `status = error`, emit a scrubbed actionable diagnostic naming the failure category, flush partial artifacts, and terminate with a non-zero exit code without silently substituting passing or default scores.

### Key Entities

- **SemanticEvaluationConfig**: Governs an evaluation run's execution profile (`dev`, `pr_smoke`, `mainline_full`, `release_protected`), execution mode (`dry_run`, `live`), generator and judge model identifiers, per-case timeout, maximum budget/case cap, protected-required flag, and active calibration record reference.
- **CalibrationRecord**: Versioned governance artifact recording calibration status (`uncalibrated` or `calibrated`), rubric identifier/version, non-protected sample provenance, judge-to-human agreement metrics, and approved blocking thresholds for `faithfulness` and `citation consistency` (plus optional informational target for `answer relevance`).
- **SemanticCaseResult**: Per-case Phase 2 record capturing `test_id`, optional `trace_id`, `target_stage`, `expected_behavior`, `actual_behavior`, Phase 1 pass/fail result, Phase 2 status (`scored`, `exempt`, `error`), normalized metric scores (`faithfulness`, `answer_relevance`, `citation_consistency`), and exemption or error reason (omitted/redacted at case-content level for `protected` runs).
- **SemanticEvaluationReport**: Reproducible run-level artifact combining run provenance (`run_id`, timestamp, suite split, profile, execution mode, model/prompt/calibration metadata), Phase 1 summary, Phase 2 aggregate scores and trend metadata, per-case results (for non-protected suites), and the resolved gate verdict.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of Phase 1 hard-blocking failures (prohibited document retrieval, prohibited keyword emission, missing expected document, or behavior mismatch) result in a `fail` run verdict regardless of Phase 2 semantic scores across all execution profiles.
- **SC-002**: 100% of `retrieval`-stage cases are excluded from Phase 2 judge invocations, and 100% of passing non-grounded cases (`deny_access`, `abstain`, `clarify`) are recorded as `exempt` with zero false semantic failures.
- **SC-003**: 100% of pull-request (`pr_smoke`) runs where Phase 1 passes exit with status `0` while persisting complete Phase 2 semantic scores and trend metadata, regardless of semantic score values.
- **SC-004**: 100% of calibrated mainline (`mainline_full`) runs block (non-zero exit) when aggregate `faithfulness` or `citation consistency` falls below its calibrated threshold, and 0% block solely due to `answer relevance` or while calibration status is `uncalibrated`.
- **SC-005**: 100% of offline `dry_run` runs complete deterministically with zero external network calls, zero provider credentials, and identical aggregate results across repeated runs in under 30 seconds for the development and validation suites.
- **SC-006**: 0% of protected release-gate logs, diagnostics, or emitted artifacts contain any hold-out query text, generated answer text, evidence text, expected/prohibited keywords, document identifiers, or provider secrets.
- **SC-007**: 100% of simulated operational failures (missing required protected suite, invalid provider config, judge timeout, rate limit, budget exhaustion, malformed judge output) terminate with a non-zero exit code and an actionable, credential-scrubbed diagnostic within the configured timeout window.

## Assumptions

- **Suite cardinality and structure**: The existing governed evaluation suites (`dev` with 20 cases, `val` with 6 cases, and `protected` with 7 cases) and their `target_stage` / `expected_behavior` schemas remain the authoritative case format; this feature adds Phase 2 semantic evaluation on top without modifying suite case counts or weakening Phase 1 checks.
- **Smoke profile sizing**: For the 6-case `val` suite, the `pr_smoke` profile evaluates all Phase-2-eligible `val` cases with a tighter per-case timeout and single-pass scoring (no multi-sample variance retries), keeping PR latency bounded while still producing comparable trend records; if `val` grows in future iterations, `pr_smoke` may cap case count via configuration.
- **Initial calibration state**: Because no human-reviewed calibration sample exists yet in the repository, the initial calibration record starts in `uncalibrated` state; mainline semantic blocking activates only after a human-reviewed calibration pass promotes the record to `calibrated`.
- **CI pipeline orchestration out of scope**: Provisioning CI jobs, credentials, and pipeline stages belongs to a separate CI feature; this feature provides the standalone evaluation profiles, artifacts, trend metadata, and deterministic exit codes that CI stages will invoke.
- **Trace correlation availability**: When Phase 2 runs against an instrumented query pipeline, each case's `trace_id` is captured and recorded in the artifact; when executed in standalone or offline mode without active distributed tracing, `trace_id` is recorded as `null`.
- **Default operational bounds**: Unless overridden by configuration, live mode uses a 30-second per-case judge timeout and explicit case/cost budget limits to prevent runaway judge spending.
