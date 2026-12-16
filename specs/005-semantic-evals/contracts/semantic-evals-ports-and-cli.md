# Contracts: Semantic Evaluation Ports, CLI, Artifacts, and Boundaries (`005-semantic-evals`)

**Date**: 2026-12-16  
**Feature**: [spec.md](../spec.md) | **Data Model**: [data-model.md](../data-model.md)  
**Boundary Principle**: **`src/` remains 100% untouched**. All evaluation contracts, ports, adapters, orchestrators, and CLI entrypoints live under `evals/` with strict one-way `evals → src` dependency direction.

---

## 1. Evaluation Behavioral Port & Exception Contracts

### `SemanticJudgePort` (`evals/ports.py`)

One-port-per-file nominal abstract base class (`abc.ABC` + `@abstractmethod`; `typing.Protocol` prohibited per Constitution Article 3):

```python
from abc import ABC, abstractmethod
from evals.models import JudgeScoringResult, SemanticJudgeInput


class SemanticJudgePort(ABC):
    """Provider-agnostic behavioral contract for Phase 2 semantic answer judging."""

    @abstractmethod
    def score_case(self, sample: SemanticJudgeInput) -> JudgeScoringResult:
        """Score a grounded RAG answer for faithfulness, answer relevance, and citation consistency.

        Args:
            sample: Validated query, generated answer, authorized context chunks, and citations.

        Returns:
            JudgeScoringResult with normalized [0.0, 1.0] metric scores, latency_ms, and estimated_cost_usd.

        Raises:
            SemanticJudgeOperationalError: On judge timeout, rate limit, provider failure, or malformed/NaN output.
        """
```

### `SemanticJudgeOperationalError` (`evals/exceptions.py`)

Domain-meaningful operational exception isolating upstream `ragas`, `litellm`, and transport exceptions (`.agents/rules/adapter-integration-standards.md`):
- Attributes:
  - `category: SemanticErrorCategory` (`JUDGE_TIMEOUT`, `JUDGE_RATE_LIMIT`, `JUDGE_PROVIDER_ERROR`, `MALFORMED_JUDGE_OUTPUT`, `CONFIGURATION_ERROR`)
  - `diagnostic: str` (pre-scrubbed via `AITraceRedactor.scrub_text` of API keys, Bearer tokens, emails, and credentials)

---

## 2. Concrete Judge Adapter Contracts (`evals/adapters/`)

### `RagasSemanticJudgeAdapter(SemanticJudgePort)` (`evals/adapters/ragas_judge.py`)
- Constructor:
  `RagasSemanticJudgeAdapter(*, judge_model_id: str, embedder: EmbedderPort, api_key: str | None = None, timeout_seconds: float = 30.0, answer_relevancy_strictness: int = 3, temperature: float = 0.0)`
- Invariants:
  - **Zero `os.environ` mutation**: credentials and timeout are passed explicitly into the LiteLLM-backed RAGAS judge instance.
  - **Local dense embeddings**: bridges `embedder.embed_query(...)` (`EmbedderPort`) into RAGAS `BaseRagasEmbeddings` so `AnswerRelevancy` / `ResponseRelevancy` executes locally without external OpenAI embedding credentials.
  - **Metric normalization & `NaN` defense**:
    - `faithfulness`: RAGAS `Faithfulness` score validated as finite float in `[0.0, 1.0]`.
    - `answer_relevance`: RAGAS `ResponseRelevancy` / `AnswerRelevancy` finite float clamped to `[0.0, 1.0]`.
    - `citation_consistency`: returns `0.0` immediately if `sample.citations` is empty or references any `chunk_id` absent from `sample.retrieved_contexts`; otherwise evaluates a 1–5 RAGAS `RubricsScore` over labeled `[chunk_id]` evidence blocks and normalizes via `(raw - 1.0) / 4.0` into `[0.0, 1.0]`.
    - Any `NaN`, `Inf`, `None`, or unparseable output raises `SemanticJudgeOperationalError(category=SemanticErrorCategory.MALFORMED_JUDGE_OUTPUT, ...)`.

### `MockSemanticJudgeAdapter(SemanticJudgePort)` (`evals/adapters/mock_judge.py`)
- Deterministic, zero-network, zero-credential adapter used in `EvalExecutionMode.DRY_RUN`.
- Computes deterministic scores in `[0.0, 1.0]` strictly from `SemanticJudgeInput` token/citation overlap with **zero** `test_id` or case-specific branching (Constitution Article 9), reporting `estimated_cost_usd=0.0`.

---

## 3. Shared Corpus Pipeline & Complete Deterministic Gate (`evals/pipeline.py` & `evals/harness.py`)

### `evaluate_deterministic_case(...)` (`evals/harness.py`)
- Keeps all existing public `evals/harness.py` functions (`assert_phase1_retrieval`, `assert_phase2_generation`, `run_evaluation_case`, etc.) 100% unchanged.
- Adds `evaluate_deterministic_case(case, retrieval_result, gen_result) -> tuple[bool, DeterministicFailureCategory | None]`, executing **both** `assert_phase1_retrieval` (when `target_stage in PHASE1_STAGES`) and `assert_phase2_generation` (when `target_stage in PHASE2_STAGES`) so document-ID rules, prohibited answer keywords, expected keywords, and governed behavior rules together form the single **ADR 0015 Deterministic Phase 1 Gate**.

### `EvalPipelineRuntime` (`evals/pipeline.py`)
- Shared hermetic evaluation runtime (in-memory Qdrant populated from `build_or_load_corpus_points`, `FastEmbedAdapter`, user-group catalog from `tests/fixtures/identity/users.json`, and `QueryOrchestrator` wiring) reused by **both** `evals/conftest.py` (pytest runners) and `evals/cli.py` (semantic CLI runner).
- Exposes structured synthesis execution returning `(GenerationResult, tuple[JudgeContextChunk, ...], str | None)` (capturing verified `citations`, prioritized `RetrievedChunk` evidence bodies, and correlated 32-hex `trace_id`) while preserving `evals/conftest.py`'s `retrieve_fn` and `generate_fn` dict contracts unchanged.

---

## 4. CLI & Environment Configuration Contract (`evals/cli.py`, `.env.example`)

### Subcommand 1: `python -m evals.cli run`

```text
uv run python -m evals.cli run \
  --profile {dev,pr_smoke,mainline_full,release_protected} \
  [--mode {dry_run,live}] \
  [--output artifacts/evals/<report>.json] \
  [--calibration-path evals/calibration/active_calibration.json] \
  [--judge-timeout-seconds FLOAT] \
  [--max-scored-cases INT] \
  [--max-cost-usd FLOAT]
```

### Subcommand 2: `python -m evals.cli calibrate`

```text
uv run python -m evals.cli calibrate \
  --sample <path-to-reviewed-sample.json> \
  [--mode {dry_run,live}] \
  [--output evals/calibration/active_calibration.json] \
  [--rubric-version ragas-rubric-v1] \
  [--faithfulness-threshold FLOAT] \
  [--citation-threshold FLOAT] \
  [--answer-relevance-target FLOAT] \
  [--promote]
```

### Process Exit Codes

| Exit Code | `EvalGateVerdict` / Meaning | Triggering Conditions |
| :---: | :--- | :--- |
| `0` | `PASS` (or clean local protected skip) | Deterministic Phase 1 passed AND (profile is `dev`/`pr_smoke`/`release_protected`, OR `mainline_full` is `uncalibrated`, OR `mainline_full` is `calibrated` and both `faithfulness` and `citation_consistency` >= calibrated thresholds). Also `0` when `release_protected` skips cleanly because file is absent and `RAG_PROTECTED_REQUIRED != 1`. |
| `1` | `FAIL` | Any deterministic Phase 1 check failed (`FR-001`, `FR-007` level 2) OR `mainline_full` with `calibrated` record breached `faithfulness` or `citation_consistency` (`FR-007` level 3). |
| `2` | `ERROR` | Missing required protected suite (`RAG_PROTECTED_REQUIRED=1`), suite length/schema drift, attempted calibration on `protected` data (`FR-009`), invalid/missing `live` configuration (`FR-017`), generator/judge timeout/rate-limit/provider error/malformed output, or budget cap exceeded (`FR-018`). Partial artifact is still flushed when run started. |

### Environment Variables (`.env.example` additions)

| Variable | Default Placeholder | Purpose |
| :--- | :--- | :--- |
| `EVAL_EXECUTION_MODE` | `dry_run` | Default execution mode (`dry_run` or `live`) when `--mode` is omitted. |
| `EVAL_GENERATOR_MODEL` | `gemini/gemini-3.8-flash` | Any LiteLLM `<provider>/<model>` identifier for RAG synthesis in `live` mode (falls back to `LLM_MODEL_NAME`). |
| `EVAL_GENERATOR_API_KEY` | *(empty)* | Optional explicit API key override for the generator model; when empty, resolves standard provider env var by model prefix (`gemini/` → `GEMINI_API_KEY`, `openai/` → `OPENAI_API_KEY`, `anthropic/` → `ANTHROPIC_API_KEY`, none required for local `ollama/`). |
| `EVAL_JUDGE_MODEL` | `gemini/gemini-3.8-flash` | Any LiteLLM `<provider>/<model>` identifier for the RAGAS semantic judge in `live` mode (may differ from generator model/provider to avoid self-preference bias). |
| `EVAL_JUDGE_API_KEY` | *(empty)* | Optional explicit API key override for the judge model; when empty, resolves standard provider env var by `EVAL_JUDGE_MODEL` prefix. |
| `EVAL_JUDGE_TIMEOUT_SECONDS` | `30.0` | Per-case judge timeout in seconds (`pr_smoke` defaults to `min(configured, 15.0)` unless explicitly overridden via CLI). |
| `EVAL_MAX_SCORED_CASES` | `50` | Hard upper bound on Phase 2 judge-scored cases per run. |
| `EVAL_MAX_COST_USD` | `1.00` | Hard upper bound on estimated cumulative USD spend per `live` run. |
| `EVAL_CALIBRATION_PATH` | `evals/calibration/active_calibration.json` | Path to the active versioned `CalibrationRecord`. |

*(Existing `RAG_PROTECTED_SUITE_PATH`, `RAG_PROTECTED_REQUIRED`, `LLM_MODEL_NAME`, and provider API keys such as `GEMINI_API_KEY` are reused unchanged.)*

---

## 5. Artifact JSON Contracts

### Initial Baseline `evals/calibration/active_calibration.json`

```json
{
  "calibration_version": "cal-v0-uncalibrated",
  "rubric_version": "ragas-rubric-v1",
  "status": "uncalibrated",
  "created_at_utc": "2026-12-16T00:00:00Z",
  "sample_provenance": "none",
  "judge_model_id": "uncalibrated",
  "agreement": null,
  "thresholds": null
}
```

### Non-Protected (`dev` / `val`) vs. `protected` Zero-Leak Report Contract

- **Non-protected (`suite_split in {"dev", "val"}`)**: `cases` contains 1 `SemanticCaseResult` entry per suite case (`20` for `dev`, `6` for `val`), carrying `test_id`, `trace_id` (`32-hex` or `null`), `target_stage`, `expected_behavior`, `actual_behavior`, `phase1_passed`, `phase1_failure_category`, `phase2_entered`, `status`, and `scores` / `exemption_reason` / `error_category` (scrubbed of secrets; no raw chunk bodies).
- **Protected (`suite_split == "protected"`)**:
  - `cases` MUST be `[]` (enforced by Pydantic `@model_validator`).
  - `phase1_summary.failure_categories` contains only closed `DeterministicFailureCategory` enum tokens (never `test_id`, `doc_id`, keywords, queries, or answers).
  - Stdout/stderr CLI summary prints only `run_id`, `profile`, `execution_mode`, `total_cases`, `phase1_passed_count`, `scored_count`, `exempt_count`, `error_count`, aggregate metric numbers, and `verdict`.

---

## 6. Multi-Root `import-linter` & Architectural Contract Extensions

1. **`.importlinter`** (switch `root_package = src` to multi-root `root_packages = src` + `evals`):
   - **`runtime-evals-isolation`** (`type = forbidden`): `source_modules = src` forbids importing `evals` and `ragas` — mechanically enforcing one-way `evals → src` dependency direction across the entire production codebase.
   - **`evals-orchestration-isolation`** (`type = forbidden`): `source_modules = evals.models, evals.exceptions, evals.ports, evals.harness, evals.semantic_orchestrator, evals.calibration` forbids importing `evals.adapters`, `ragas`, and `litellm` — confining SDK imports to `evals.adapters` and adapter wiring to `evals.cli`.
   - **`evals-adapters-isolation`** (`type = forbidden`): `source_modules = evals.adapters` forbids importing `evals.semantic_orchestrator`, `evals.calibration`, `evals.cli`, and `evals.runners`.
2. **`tests/contract/test_architecture_contracts.py`**:
   - Register `SemanticJudgePort` (`evals.ports`) in `test_behavioral_ports_are_abstract_classes`.
   - Register `(RagasSemanticJudgeAdapter, SemanticJudgePort)` and `(MockSemanticJudgeAdapter, SemanticJudgePort)` in `test_concrete_adapters_inherit_from_domain_ports`.
   - Assert `.importlinter` declares `root_packages` containing both `src` and `evals`, plus `runtime-evals-isolation`, `evals-orchestration-isolation`, and `evals-adapters-isolation`.
