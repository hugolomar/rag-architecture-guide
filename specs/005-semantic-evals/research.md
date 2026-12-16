# Phase 0 Research: Phase 2 Semantic Evaluations and Quality Gates (`005-semantic-evals`)

**Date**: 2026-12-16  
**Feature**: [spec.md](spec.md)  
**Governing ADRs**: [ADR 0014](../../docs/adr/0014-evaluation-governance-and-quality-gates.md), [ADR 0015](../../docs/adr/0015-evaluation-stack-and-tooling-boundaries.md), [ADR 0016](../../docs/adr/0016-jenkins-ci-platform-and-pipeline-implementation.md), [Note 07 (§4)](../../docs/notes/07-operational-nice-to-haves.md)

---

## 1. Subsystem Isolation (`evals/ → src/`) vs. Polluting `src/`

- **Decision**: Keep **`src/` 100% untouched** (zero evaluation/CI DTOs in `src/domain/`, zero RAGAS adapter code in `src/adapters/`) and encapsulate all Phase 2 semantic evaluation models (`evals/models.py`), exceptions (`evals/exceptions.py`), nominal port (`evals/ports.py`), concrete adapters (`evals/adapters/ragas_judge.py`, `evals/adapters/mock_judge.py`), shared corpus pipeline (`evals/pipeline.py`), pure workflows (`evals/semantic_orchestrator.py`, `evals/calibration.py`), and CLI composition root (`evals/cli.py`) inside **`evals/`**, enforcing strict one-way `evals/ → src/` and internal `evals/` hexagonal boundaries via multi-root `import-linter` (`root_packages = src, evals`).
- **Rationale**:
  - **System-Under-Test (SUT) vs. Evaluation Harness separation**: per ADRs 0014–0016, Phase 2 RAGAS evaluation is an offline/CI quality-gate subsystem rather than an online runtime guardrail inside FastAPI or ingestion. Placing CI concepts (`pr_smoke`, `mainline_full`, `git_commit_sha`, `max_cost_usd`, `CalibrationRecord`, `SemanticEvaluationReport`) inside `src/domain/` would pollute the core RAG business domain and exacerbate the 3-layer seam documented in **Note 07 §4**.
  - **Container hygiene (Constitution Article 14)**: `docker/Dockerfile.api` and `docker/Dockerfile.ingestion` run `COPY src /app/src` after `uv sync --frozen --no-dev`. Keeping RAGAS adapters inside `evals/adapters/` instead of `src/adapters/` guarantees zero dead evaluation code is shipped into production runtime images.
  - **Native `import-linter` multi-root enforcement**: `import-linter 2.15` supports `root_packages = src\n    evals` natively, allowing `uv run lint-imports` in `scripts/check.sh` to enforce both `runtime-evals-isolation` (`src` must never import `evals` or `ragas`) and `evals-orchestration-isolation` (`evals.models`, `evals.exceptions`, `evals.ports`, `evals.harness`, `evals.semantic_orchestrator`, `evals.calibration` must never import `evals.adapters`, `ragas`, or `litellm`).
- **Alternatives considered**:
  - *Placing evaluation models/ports/adapters inside `src/domain/evaluations.py` and `src/adapters/evaluation/`*: Rejected because CI/evaluation artifacts are not runtime RAG domain concepts and `src/` is copied directly into `--no-dev` production containers.
  - *Performing the Note 07 §4 `src/application/` refactor inside `005-semantic-evals`*: Rejected because Note 07 §4 explicitly requires an atomic, structural-only PR without mixed feature changes, and offline evaluation belongs outside `src/` regardless.

---

## 2. RAGAS Version, Dependency Group Placement, and Python 3.14 Compatibility

- **Decision**: Adopt `ragas>=0.4,<0.5` placed inside `[dependency-groups] dev` in `pyproject.toml` (locked deterministically in `uv.lock`), with lazy `ragas` SDK imports confined inside `evals/adapters/ragas_judge.py` (plus targeted `[[tool.mypy.overrides]]` entries only for untyped third-party `ragas.*` submodules if required by `mypy --strict`).
- **Rationale**:
  - **ADR 0015 §2** mandates **RAGAS** as the Phase 2 semantic evaluator. RAGAS v0.4 (`Requires-Python: >=3.9`) decoupled its core metric architecture from mandatory legacy LangChain chains, natively supports `llm_factory` with LiteLLM (`litellm>=1.50` is already in `pyproject.toml`), and uses Pydantic v2 schemas.
  - Placing `ragas` in `[dependency-groups] dev` ensures production container builds (`uv sync --frozen --no-dev`) exclude heavy evaluation-only packages (`ragas`, `datasets`, `instructor`, `pyarrow`, etc.), honoring **Constitution Articles 6 & 14**.
- **Alternatives considered**:
  - *Adding `ragas` to `[project] dependencies`*: Rejected because production API and ingestion containers never run RAGAS.
  - *DeepEval or custom prompt-only judge without RAGAS*: Rejected because ADR 0015 §2 explicitly selected RAGAS and rejected DeepEval.

---

## 3. Judge LLM Routing & Local FastEmbed Bridge for `AnswerRelevancy`

- **Decision**: Route RAGAS judge completions through LiteLLM (`temperature=0.0`, explicit `api_key` and per-case timeout without mutating `os.environ`), and satisfy RAGAS `AnswerRelevancy` / `ResponseRelevancy` embedding requirements by bridging the existing local `EmbedderPort` (`FastEmbedAdapter` with pre-cached `BAAI/bge-small-en-v1.5`) to RAGAS `BaseRagasEmbeddings`.
- **Rationale**:
  - **ADR 0008** standardizes on LiteLLM as the provider-agnostic model gateway (e.g., `gemini/gemini-3.8-flash` via `GEMINI_API_KEY` in `.env.example`).
  - By default, RAGAS `AnswerRelevancy` / `ResponseRelevancy` attempts to instantiate OpenAI embeddings if no `BaseRagasEmbeddings` instance is injected, which fails in Gemini-only or offline local setups. Bridging `EmbedderPort.embed_query` into `BaseRagasEmbeddings` eliminates external embedding API keys, network latency, and embedding token costs while reusing the project's locked dense embedding model (ADR 0005).
- **Alternatives considered**:
  - *Requiring `OPENAI_API_KEY` for RAGAS embeddings*: Rejected because the repository's primary configured provider in `.env.example` is Gemini via LiteLLM and dense embeddings are standardized on local FastEmbed.

---

## 4. Metric Mapping (`faithfulness`, `answer_relevance`, `citation_consistency`) & `NaN` Hardening

- **Decision**: Implement the three ADR 0015 metrics inside `RagasSemanticJudgeAdapter` as follows:
  1. **`faithfulness`**: RAGAS `Faithfulness` evaluating atomic claim grounding of `answer` against `[chunk.text for chunk in retrieved_contexts]` → finite float in `[0.0, 1.0]`.
  2. **`answer_relevance`**: RAGAS `ResponseRelevancy` / `AnswerRelevancy` using the judge LLM + `EmbedderPort` bridge, configured with `strictness=1` (single reverse-question pass) in `pr_smoke` and `strictness=3` in full profiles (`dev`, `mainline_full`, `release_protected`), clamped to `[0.0, 1.0]` to handle minor negative cosine values or floating-point epsilon (`1.0000001`).
  3. **`citation_consistency`**: Deterministic guard (`0.0` if `citations` is empty on a `ground_answer` or cites any `chunk_id` absent from `retrieved_contexts`) combined with a 1-to-5 RAGAS `RubricsScore` auditing whether the **specifically cited chunks** (`[{chunk_id}] {text}`) factually support every claim in `answer` without misattribution to uncited neighbor chunks, normalized linearly via `(raw_score - 1) / 4.0` into `[0.0, 1.0]`.
  4. **Explicit `NaN` / `None` Guard**: Any `NaN`, `Inf`, `None`, or out-of-range unparseable output from RAGAS raises `SemanticJudgeOperationalError(category=SemanticErrorCategory.MALFORMED_JUDGE_OUTPUT)` rather than propagating `NaN` or substituting a default score (`FR-018`).
- **Rationale**:
  - `GenerationResult` (`src/domain/queries.py`) emits prose in `answer` and structured attributions in `citations: list[Citation(doc_id, chunk_id)]` rather than inline `[1]` brackets. Labeled `[chunk_id]` context blocks alongside `cited_chunk_ids` give the RAGAS rubric judge exact visibility into attribution accuracy.
  - Varying `strictness` (`1` vs `3`) and per-case timeout (`15.0s` vs `30.0s`) between `pr_smoke` and `mainline_full` gives ADR 0016's Stage B smoke profile vs Stage C full profile a concrete latency/cost reduction while preserving schema parity.
- **Alternatives considered**:
  - *Binary `DiscreteMetric` for citation consistency*: Rejected because binary `0.0` / `1.0` outputs obscure partial misattribution and make continuous threshold calibration brittle on small suites.

---

## 5. Complete Deterministic Gate Reuse & Shared Corpus Pipeline (`evals/harness.py` & `evals/pipeline.py`)

- **Decision**:
  1. Keep all existing functions and signatures in `evals/harness.py` and existing pytest runners (`evals/runners/test_*.py`, `evals/test_harness_selfcheck.py`, `evals/test_suite_integrity.py`) 100% intact.
  2. Add a non-breaking helper `evaluate_deterministic_case(...)` in `evals/harness.py` that executes **both** `assert_phase1_retrieval` (for `PHASE1_STAGES`) and `assert_phase2_generation` (for `PHASE2_STAGES`) and classifies any `AssertionError` into a closed `DeterministicFailureCategory` without leaking document IDs or keywords. Together, these two existing deterministic functions constitute the complete **ADR 0015 Deterministic Phase 1 Gate** (`FR-001`, `FR-007` level 2).
  3. Extract the hermetic in-memory Qdrant + `FastEmbedAdapter` + user-catalog + `QueryOrchestrator` runtime currently embedded in `evals/conftest.py` into a shared helper module `evals/pipeline.py` (`EvalPipelineRuntime`), consumed by **both** `evals/conftest.py` (preserving exact `retrieve_fn` / `generate_fn` fixtures) and `evals/cli.py` (additionally returning structured `GenerationResult.citations`, prioritized `RetrievedChunk` contexts, and correlated 32-hex `trace_id`).
- **Rationale**:
  - Note the historical naming nuance in `evals/harness.py`: `assert_phase1_retrieval` checks document IDs while `assert_phase2_generation` deterministically checks `prohibited_answer_keywords`, `expected_behavior`, and `expected_answer_keywords`. Under ADR 0015, **both** belong to the deterministic non-LLM gate. Running both inside `evaluate_deterministic_case()` guarantees `prohibited_answer_keywords` and behavior mismatches remain 100% hard-blocking in CLI runs.
  - Extracting `evals/pipeline.py` eliminates ~150 lines of duplicate Qdrant/corpus/context-ranking code between `evals/conftest.py` and `evals/cli.py` and guarantees identical retrieval/context behavior (including `rank_step = 0.02` for `generation`-stage competing-policy `clarify` cases).
- **Alternatives considered**:
  - *Duplicating `evals/conftest.py` corpus setup inside `evals/cli.py`*: Rejected because any future adjustment to corpus loading or context preparation could cause pytest and CLI evaluations to diverge.

---

## 6. Offline `dry_run` Mode, `live` Budget Guardrails, and Exit Code Contract

- **Decision**:
  - **`dry_run` mode**: Wires `MockGenerationAdapter` + `MockSemanticJudgeAdapter`. `MockSemanticJudgeAdapter` computes deterministic, heuristic-free scores in `[0.0, 1.0]` strictly from `SemanticJudgeInput` properties (token overlap between answer and cited context chunks, query-answer lexical overlap, and citation set membership in `retrieved_contexts`) with **zero** `test_id` branching (Constitution Article 9) and zero network/API keys.
  - **`live` mode**: Wires `LiteLLMGenerationAdapter` + `RagasSemanticJudgeAdapter` with pre-flight validation of API keys, model names, `judge_timeout_seconds` (`> 0`), `max_scored_cases` (`>= 1`), and `max_cost_usd` (`> 0.0`). Catches `(TimeoutError, GenerationProviderError)` from `QueryOrchestrator` as `SemanticErrorCategory.GENERATOR_ERROR`, tracks cumulative scored cases and estimated USD cost, and aborts with `SemanticErrorCategory.BUDGET_EXCEEDED` if exceeded.
  - **Process Exit Codes** (`evals/cli.py`):
    - `0`: Gate verdict `pass` (or clean local skip of absent non-required `protected_set`).
    - `1`: Gate verdict `fail` (deterministic hard failure or calibrated `mainline_full` threshold breach on `faithfulness` or `citation_consistency`).
    - `2`: Gate verdict `error` (operational/configuration/input error, generator/judge failure, malformed output, or budget exhaustion).
- **Rationale**:
  - Distinct exit codes (`0` vs `1` vs `2`) let developers and future Jenkins pipelines (ADR 0016 Stages B, C, D) distinguish quality regressions (`1`) from infrastructure/provider errors (`2`).
- **Alternatives considered**:
  - *Single non-zero exit code `1` for all failures*: Rejected because operational outages (`FR-007` level 1) require distinct CI handling from model quality regressions (levels 2–3).

---

## 7. Rubric Calibration Workflow & Versioned Calibration Artifact

- **Decision**: Store the active calibration artifact at `evals/calibration/active_calibration.json` (initialized as `status: "uncalibrated"`, `thresholds: null` per `FR-010`). Implement `evals/calibration.py` (`python -m evals.cli calibrate --sample <path> --output <path> [--promote]`) consuming `CalibrationSampleCase` records (`source_split` strictly in `{"dev", "calibration"}`). Rejects any `protected` provenance or loaded protected `test_id` (`FR-009`, exit code `2`), scores cases via `SemanticJudgePort`, computes per-metric `mae`, `agreement_rate` (`±0.15` tolerance), and `pearson_r`, and writes a validated `CalibrationRecord`.
- **Rationale**:
  - Directly satisfies **ADR 0015 §2** and `FR-008`–`FR-010` with an auditable, version-controlled JSON governance artifact.
- **Alternatives considered**:
  - *Hardcoding `0.80` thresholds in source code*: Rejected per ADR 0015 and `FR-010`.

---

## 8. Protected Hold-Out Zero-Leak Sanitization, Credential Scrubbing, and `trace_id` Correlation

- **Decision**:
  - **Protected Zero-Leak Sanitization (`FR-014`)**: A Pydantic `@model_validator` on `SemanticEvaluationReport` enforces `cases == ()` whenever `suite_split == EvalSuiteSplit.PROTECTED`. Phase 1 failure summaries record only closed `DeterministicFailureCategory` tokens (never `test_id`, `doc_id`, keywords, queries, or answers), and CLI stdout/stderr output prints only aggregate counts, aggregate scores, and `verdict`.
  - **Credential & PII Scrubbing (`FR-017`, `FR-018`)**: Reuses `AITraceRedactor.scrub_text` (`src/adapters/ai_observability/redaction.py`, imported one-way `evals → src`) to scrub diagnostics and report metadata before writing to stdout, stderr, or disk.
  - **`trace_id` Correlation (`FR-013`, ADR 0015 §3)**: Generates a valid 32-hex `trace_id` per case when live tracing / `AIObservabilityPort` is enabled, passing it into `QueryOrchestrator.execute_with_context(..., trace_id=trace_id, request_id=f"eval-{run_id}-{test_id}")` and recording it on `SemanticCaseResult` (`None` in standalone offline `dry_run`).
- **Rationale**:
  - Enforcing `cases == ()` on `PROTECTED` reports at the Pydantic schema boundary makes case-level hold-out leakage impossible by construction.
- **Alternatives considered**:
  - *Redacting only `query`/`answer` text while retaining per-case `test_id` rows in protected reports*: Rejected per `FR-014`.
