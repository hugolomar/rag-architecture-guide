# Implementation Plan: Phase 2 Semantic Evaluations and Quality Gates

**Branch**: `005-semantic-evals` | **Date**: 2026-12-16 | **Spec**: [specs/005-semantic-evals/spec.md](spec.md)

**Input**: Feature specification from `/specs/005-semantic-evals/spec.md`

## Summary

This feature implements **Phase 2 Semantic Evaluations and Multi-Tier Quality Gates** for the Enterprise Governed RAG repository, fulfilling [ADR 0014](../../docs/adr/0014-evaluation-governance-and-quality-gates.md), [ADR 0015](../../docs/adr/0015-evaluation-stack-and-tooling-boundaries.md), [ADR 0016 (Stages B–D contracts)](../../docs/adr/0016-jenkins-ci-platform-and-pipeline-implementation.md), [Note 07 (§4)](../../docs/notes/07-operational-nice-to-haves.md), and Constitution Articles 1–16 while keeping **`src/` 100% untouched**.

Concretely, the plan:
1. **Encapsulates all Phase 2 evaluation contracts cleanly inside `evals/` (`evals → src` one-way)**: keeps `src/domain/`, `src/adapters/`, `src/orchestration/`, `src/api/`, and production container images (`Dockerfile.api`, `Dockerfile.ingestion`) completely free of CI/evaluation DTOs and dead RAGAS code. Within `evals/`, enforces full hexagonal discipline: `evals/models.py` (closed `StrEnum` catalogs, strict Pydantic v2 value objects with `ConfigDict(extra="forbid", frozen=True)`, per-case eligibility, aggregate math, 4-level verdict precedence, and schema-enforced protected zero-leak validation), `evals/exceptions.py` (`SemanticJudgeOperationalError`), and `evals/ports.py` (`SemanticJudgePort(ABC)`), verified via multi-root `.importlinter` (`root_packages = src, evals`) and `tests/contract/test_architecture_contracts.py`.
2. **Isolates RAGAS v0.4 and offline `dry_run` behind `SemanticJudgePort`**: implements `RagasSemanticJudgeAdapter` (`evals/adapters/ragas_judge.py`) for `faithfulness` (`Faithfulness`), `answer_relevance` (`ResponseRelevancy` / `AnswerRelevancy` backed by a local `EmbedderPort` → `BaseRagasEmbeddings` bridge requiring zero OpenAI embedding keys), and `citation_consistency` (deterministic citation guard + 1–5 `RubricsScore` normalized to `[0.0, 1.0]` over labeled `[chunk_id]` evidence blocks), alongside `MockSemanticJudgeAdapter` (`evals/adapters/mock_judge.py`) for zero-cost, zero-network, `test_id`-agnostic deterministic `dry_run` execution. Places `ragas>=0.4,<0.5` in `[dependency-groups] dev` so `--no-dev` production containers stay lean.
3. **Unifies deterministic Phase 1 + shared corpus execution, calibration, and CLI gates**: extracts the shared hermetic in-memory Qdrant/FastEmbed/user-catalog pipeline into `evals/pipeline.py` (reused by both `evals/conftest.py` and `evals/cli.py`), adds `evaluate_deterministic_case()` to `evals/harness.py` (running both `assert_phase1_retrieval` and `assert_phase2_generation` as the complete ADR 0015 Deterministic Gate while preserving 100% pytest backward compatibility), implements pure orchestrators in `evals/semantic_orchestrator.py` and `evals/calibration.py`, commits `evals/calibration/active_calibration.json` in `uncalibrated` state, and exposes the CLI composition root `evals/cli.py` (`python -m evals.cli run|calibrate`, exit codes `0` = pass/skip, `1` = gate fail, `2` = operational/input error).

---

## Technical Context

**Language/Version**: Python 3.14 (pinned in `.python-version` per Article 1).

**Primary Dependencies**:
- Existing runtime & dev dependencies: `litellm>=1.50`, `fastembed>=0.4`, `qdrant-client>=1.12`, `pydantic>=2.0`, `pydantic-settings>=2.0`, `opentelemetry-api>=1.28`, `langfuse>=5.0,<6.0`, `pytest>=9.1.1`, `mypy>=1.13.0`, `ruff>=0.9.0`, `import-linter>=2.15`.
- Added dev/eval dependency in `[dependency-groups] dev` (`pyproject.toml`): `ragas>=0.4,<0.5` (locked deterministically via `uv lock`; excluded from production runtime container images via `--no-dev`).

**Storage**:
- File-based JSON governance & output artifacts:
  - Versioned active calibration record: `evals/calibration/active_calibration.json` (committed in initial `uncalibrated` state).
  - Ephemeral/CI run reports: `artifacts/evals/<profile>_report.json` (gitignored under `artifacts/`).
  - Existing in-memory Qdrant + pre-cached `artifacts/corpus_points.json` reused via `evals/pipeline.py`.

**Testing & Standards Compliance**:
- Python & Typing: `.agents/rules/python-code-standards.md` (`ruff`, `mypy --strict` across `src`, `tests`, and `evals`, PEP 257 Google-style docstrings).
- Domain & Boundary Contracts: `.agents/rules/domain-modeling-contracts.md` (`ConfigDict(extra="forbid", frozen=True)`, closed `StrEnum` catalogs, `DocId`/`ChunkId` regexes, `NaN`/`Inf` rejection, `abc.ABC` nominal ports).
- Adapter Isolation: `.agents/rules/adapter-integration-standards.md` (explicit credentials without `os.environ` mutation, scrubbed `SemanticJudgeOperationalError` wrapping raw `ragas`/`litellm` errors, `NaN` interception).
- Telemetry & Exit Lifecycle: `.agents/rules/telemetry-and-observability.md` (credential scrubbing via `AITraceRedactor.scrub_text`, 32-hex `trace_id` propagation, observer flush before exit, deterministic `0`/`1`/`2` exit codes).
- Container Packaging: `.agents/rules/container-packaging-standards.md` (`src/`, `Dockerfile.api`, and `Dockerfile.ingestion` 100% untouched; `ragas` confined to `dev` group).
- Testing Pyramid: `.agents/rules/testing-standards.md` (TDD across `tests/unit/`, `tests/contract/`, `tests/integration/`, and `evals/` self-checks).

**Target Platform**: Local Linux developer workstations and Linux CI runners (Jenkins Stages B, C, D per ADR 0016).

**Project Type**: Standalone hexagonal evaluation & calibration subsystem (`evals/`) auditing the Governed RAG runtime (`src/`).

**Performance Goals**:
- Offline `dry_run` execution across `dev` (20 cases) and `val` (6 cases) completes deterministically in `< 30 seconds` with zero external network calls (`SC-005`).
- `pr_smoke` live profile minimizes PR latency and judge token usage via single-pass `answer_relevancy_strictness=1` and bounded `15.0s` per-case timeout (`30.0s` and `strictness=3` in `mainline_full`).

**Constraints**:
- Zero modifications or CI-DTO pollution in `src/` (preserving clean separation between runtime SUT and offline evaluation harness per Note 07 §4).
- Zero dependence of Phase 1 pass/fail on LLM-judge outputs; passing Phase 2 scores never override a deterministic hard failure (`FR-001`, `SC-001`).
- Zero tuning or rubric calibration against `protected_set.json` (`FR-009`), and **never** read or inspect `evals/.secrets/protected_set.json` during development or testing (`.agents/rules/ignore-eval-secrets.md`).
- Zero hold-out queries, answers, evidence text, keywords, or `doc_id`s in logs or artifacts for `release_protected` runs (`FR-014`, `SC-006`).
- Zero `ragas` or `evals.adapters` imports in `src/`, `evals/models.py`, `evals/exceptions.py`, `evals/ports.py`, `evals/harness.py`, `evals/semantic_orchestrator.py`, or `evals/calibration.py`.

**Scale/Scope**: Evaluates the 33-case governed benchmark split (`20` `dev` + `6` `val` + `7` `protected`) across 4 execution profiles (`dev`, `pr_smoke`, `mainline_full`, `release_protected`) and 2 execution modes (`dry_run`, `live`), plus arbitrarily sized non-protected human-reviewed calibration samples.

---

## Constitution Check

*GATE: Evaluated before Phase 0 research and re-verified after Phase 1 design (`research.md`, `data-model.md`, `contracts/semantic-evals-ports-and-cli.md`, `quickstart.md`). All 16 articles PASS with zero violations.*

| Article / Principle | Status | Compliance Details in this Plan |
| :--- | :---: | :--- |
| **Article 1 (Python baseline and strict typing)** | **PASS** | Targets Python 3.14; `mypy.files` already includes `["src", "tests", "evals"]`, so all new modules in `evals/` and `tests/` pass `mypy --strict` (with minimal `ignore_missing_imports` override only if required for third-party `ragas.*` stubs). |
| **Article 2 (Hexagonal Architecture & Composition Roots)** | **PASS** | `src/` remains 100% pure and untouched (`runtime-evals-isolation` forbids `src → evals`/`ragas`); inside `evals/`, `semantic_orchestrator.py` and `calibration.py` depend strictly on `SemanticJudgePort` (`evals/ports.py`) and domain ports (`src/domain/ports/*`), with concrete adapter instantiation confined to `evals/cli.py`. |
| **Article 3 (Behavioral Ports & Nominal Subtyping)** | **PASS** | `SemanticJudgePort` inherits from `abc.ABC` with `@abstractmethod`; `RagasSemanticJudgeAdapter` and `MockSemanticJudgeAdapter` inherit nominally from `SemanticJudgePort` (`typing.Protocol` prohibited); malformed/unimplemented states raise `SemanticJudgeOperationalError` loudly. |
| **Article 4 (Data Contracts & Boundary Validation)** | **PASS** | All evaluation, judge, calibration, and report models in `evals/models.py` use Pydantic v2 `ConfigDict(extra="forbid", frozen=True)`, closed `StrEnum` catalogs, `DocId`/`ChunkId`/32-hex `trace_id` regexes, and `NaN`/`Inf` rejection validators. |
| **Article 5 (Simplicity and proportionality)** | **PASS** | Keeps `src/` untouched, extracts `evals/pipeline.py` to eliminate fixture duplication with `evals/conftest.py`, and introduces a single port (`SemanticJudgePort`) justified by ADR 0015 (`RagasSemanticJudgeAdapter` vs `MockSemanticJudgeAdapter`). |
| **Article 6 (Single dependency authority)** | **PASS** | `ragas>=0.4,<0.5` is declared solely in `pyproject.toml` (`[dependency-groups] dev`) and locked in `uv.lock`. |
| **Article 7 (Zero-Trust & Deterministic Trimming)** | **PASS** | Pre-inference security trimming and deterministic behavior resolution in `src/` remain untouched; semantic evaluation audits `QueryOrchestrator` from outside `src/`. |
| **Article 8 (Secrets stay out of the tree)** | **PASS** | Zero API keys or hold-out cases in repository files; `.env.example` contains only safe `EVAL_*` configuration defaults; `evals/.secrets/` remains untouched; `SemanticEvaluationReport` enforces `cases == ()` on `protected` runs. |
| **Article 9 (Evaluation governance and behavioral contract)** | **PASS** | `evaluate_deterministic_case()` runs both `assert_phase1_retrieval` and `assert_phase2_generation` so every deterministic rule dominates Phase 2 scores (`FR-001`, `FR-007`); `MockSemanticJudgeAdapter` contains zero `test_id` heuristics; `val_set.json` is never tuned against; `protected_set.json` is never read or used for calibration. |
| **Article 10 (Dual written-token and semantic retrieval)** | **PASS** | Hybrid dense + sparse retrieval and Qdrant parity checks remain untouched; RAGAS `AnswerRelevancy` reuses the project's locked `FastEmbedAdapter` dense model identity. |
| **Article 11 (Testing pyramid and test-first development)** | **PASS** | Mandates TDD across `tests/unit/` (models, eligibility/verdict math, mock & RAGAS judge adapters, calibration math, orchestrator budget/error rules), `tests/contract/` (port/multi-root `.importlinter` contracts), and `tests/integration/` (end-to-end CLI runs across all 4 profiles, synthetic protected zero-leak verification, and calibrate CLI). |
| **Article 12 (Executable architecture and quality gates)** | **PASS** | Multi-root `.importlinter` (`root_packages = src, evals`) and `tests/contract/test_architecture_contracts.py` enforce `runtime-evals-isolation`, `evals-orchestration-isolation`, and `evals-adapters-isolation` automatically in `scripts/check.sh`. |
| **Article 13 (Observability baseline, lifecycle, and data hygiene)** | **PASS** | Propagates 32-hex `trace_id` into `QueryOrchestrator.execute_with_context` and `SemanticCaseResult`, flushes active AI/OTel observers prior to CLI exit, scrubs credentials/emails via `AITraceRedactor`, and reports outcomes strictly via exit codes `0`/`1`/`2`. |
| **Article 14 (Container packaging and single-command deployment)** | **PASS** | `src/`, `Dockerfile.api`, and `Dockerfile.ingestion` remain 100% untouched (`--no-dev` excludes `ragas` and `COPY src` ships zero evaluation code); batch CLI `python -m evals.cli` communicates strictly via exit codes and env vars. |
| **Article 15 (Supremacy)** | **PASS** | All design choices subordinate to constitutional zero-leak, deterministic-security-first, and hexagonal invariants. |
| **Article 16 (Amendment procedure, versioning, and compliance)** | **PASS** | No constitutional amendment required; fully aligned with accepted ADRs 0014, 0015, 0016, and Note 07 §4. |

---

## Project Structure

### Documentation (this feature)

```text
specs/005-semantic-evals/
├── spec.md                                        # Feature specification
├── plan.md                                        # This implementation plan
├── research.md                                    # Phase 0 technical decisions & RAGAS v0.4 research
├── data-model.md                                  # Phase 1 Pydantic v2 models, StrEnums & verdict rules
├── quickstart.md                                  # Phase 1 runnable validation & CLI scenario guide
├── contracts/
│   └── semantic-evals-ports-and-cli.md            # SemanticJudgePort, CLI, exit code, artifact & multi-root import contracts
├── checklists/
│   └── requirements.md                            # Specification quality checklist (all items passing)
└── tasks.md                                       # Phase 2 dependency-ordered tasks (created by /speckit-tasks)
```

### Source Code (repository root)

```text
pyproject.toml                                     # Add ragas>=0.4,<0.5 to [dependency-groups] dev (+ mypy override if needed)
uv.lock                                            # Deterministic lockfile updated via uv lock
.importlinter                                      # Switch to multi-root (src + evals); add runtime-evals-isolation,
                                                   # evals-orchestration-isolation, and evals-adapters-isolation
.env.example                                       # Add provider-agnostic EVAL_EXECUTION_MODE, EVAL_GENERATOR_MODEL, EVAL_GENERATOR_API_KEY,
                                                   # EVAL_JUDGE_MODEL, EVAL_JUDGE_API_KEY, EVAL_JUDGE_TIMEOUT_SECONDS,
                                                   # EVAL_MAX_SCORED_CASES, EVAL_MAX_COST_USD, EVAL_CALIBRATION_PATH

src/                                               # 100% UNTOUCHED (zero evaluation/CI pollution in runtime SUT)

evals/
├── models.py                                      # Closed StrEnums, JudgeContextChunk, SemanticJudgeInput, SemanticMetricScores,
│                                                  # JudgeScoringResult, CalibrationRecord, SemanticEvaluationConfig, SemanticCaseResult,
│                                                  # SemanticEvaluationReport, eligibility/aggregate/verdict functions
├── exceptions.py                                  # SemanticJudgeOperationalError(category, diagnostic)
├── ports.py                                       # SemanticJudgePort(ABC) nominal behavioral contract
├── adapters/
│   ├── __init__.py
│   ├── ragas_judge.py                             # RagasSemanticJudgeAdapter (Faithfulness, ResponseRelevancy + FastEmbed bridge,
│   │                                              # CitationConsistency RubricsScore, NaN guard, explicit LiteLLM routing)
│   └── mock_judge.py                              # MockSemanticJudgeAdapter (deterministic offline test_id-agnostic dry_run scorer)
├── pipeline.py                                    # Shared hermetic corpus/Qdrant/user-catalog/orchestrator runtime reused by
│                                                  # both evals/conftest.py and evals/cli.py
├── conftest.py                                    # Delegate corpus/Qdrant/orchestrator setup to evals/pipeline.py (100% fixture parity)
├── harness.py                                     # Keep all existing functions 100% intact; add non-breaking
│                                                  # evaluate_deterministic_case() running both retrieval & answer deterministic checks
├── semantic_orchestrator.py                       # Pure Phase 1 + Phase 2 workflow orchestrator (SemanticJudgePort, budgets,
│                                                  # generator/judge error handling, redaction, trace_id correlation, zero-leak reports)
├── calibration.py                                 # Pure human-vs-judge rubric calibration workflow (rejects protected inputs)
├── cli.py                                         # Composition root CLI (`python -m evals.cli run | calibrate`, exit codes 0/1/2)
└── calibration/
    └── active_calibration.json                    # Initial versioned CalibrationRecord (status="uncalibrated", thresholds=null)

tests/
├── fixtures/
│   └── evals/
│       └── calibration_sample_dev.json            # Synthetic non-protected reviewed sample fixture for calibration testing
├── unit/
│   ├── test_evaluation_models.py                  # Unit tests for StrEnums, Pydantic validators, NaN rejection, protected zero-leak,
│   │                                              # eligibility matrix, aggregates, and 4-level verdict precedence
│   ├── test_mock_semantic_judge_adapter.py        # Unit tests for deterministic test_id-agnostic dry_run scoring
│   ├── test_ragas_semantic_judge_adapter.py       # Unit tests for RAGAS metric wiring, FastEmbed bridge, citation rubric normalization,
│   │                                              # NaN/timeout/rate-limit/malformed error translation, zero os.environ mutation
│   ├── test_semantic_eval_orchestrator.py         # Unit tests for deterministic Phase 1 dominance, stage filtering, generator/judge
│   │                                              # errors, budgets, partial flush, and trace_id correlation
│   └── test_rubric_calibration.py                 # Unit tests for agreement stats, promotion, and protected-split rejection
├── contract/
│   └── test_architecture_contracts.py             # Extend nominal port/adapter checks and multi-root .importlinter contract assertions
└── integration/
    └── test_semantic_evals_cli_integration.py     # End-to-end CLI tests across dev, pr_smoke, mainline_full (uncalibrated/calibrated),
                                                   # synthetic release_protected zero-leak & skip/required modes, and calibrate CLI
```

**Structure Decision**: Keeps `src/` strictly reserved for the deployable Governed RAG system (`Dockerfile.api` and `Dockerfile.ingestion`) and organizes Phase 2 semantic evaluation inside `evals/` (`models.py`, `exceptions.py`, `ports.py`, `adapters/`, `pipeline.py`, `semantic_orchestrator.py`, `calibration.py`, `cli.py`) with multi-root `.importlinter` enforcing both `src ↛ evals` and hexagonal layer boundaries inside `evals/`.

---

## Complexity Tracking

*No Constitution Check violations exist; table intentionally omitted.*
