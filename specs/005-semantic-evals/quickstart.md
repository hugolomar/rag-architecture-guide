# Quickstart & Validation Guide: Phase 2 Semantic Evaluations (`005-semantic-evals`)

**Date**: 2026-12-16  
**Spec**: [spec.md](spec.md) | **Data Model**: [data-model.md](data-model.md) | **Contracts**: [contracts/semantic-evals-ports-and-cli.md](contracts/semantic-evals-ports-and-cli.md)

This guide documents runnable end-to-end validation scenarios covering deterministic Phase 1 parity, offline `dry_run` execution across all four gate profiles, rubric calibration & calibrated mainline blocking, protected hold-out zero-leak isolation, and live RAGAS scoring.

---

## Prerequisites

1. Synchronize the locked Python 3.14 development environment (including `ragas` in the `dev` dependency group):
   ```bash
   uv sync --frozen
   ```
2. Ensure pre-cached corpus embeddings are present (rebuilt automatically on first evaluation run if absent):
   ```bash
   uv run python scripts/cache_corpus_points.py
   ```

---

## Scenario 1 — Repository Quality Gates & Phase 1 Backward Compatibility

Verify static typing, lint, import-linter boundaries, unit/contract suites, and existing deterministic Phase 1 pytest runners remain 100% green without external credentials:

```bash
bash scripts/check.sh
uv run pytest evals/test_harness_selfcheck.py evals/runners/test_retrieval_dev.py evals/runners/test_regression_val.py
```

**Expected outcome**: Exit code `0`; zero `ragas` imports in domain/orchestration/API/harness; all 20 `dev` and 6 `val` deterministic checks pass.

---

## Scenario 2 — Offline `dry_run` Across `dev` and `pr_smoke` Profiles (`SC-002`, `SC-003`, `SC-005`)

Run the semantic evaluation CLI in deterministic offline `dry_run` mode with no provider API keys:

```bash
uv run python -m evals.cli run \
  --profile dev \
  --mode dry_run \
  --output artifacts/evals/dev_dry_run.json

uv run python -m evals.cli run \
  --profile pr_smoke \
  --mode dry_run \
  --output artifacts/evals/pr_smoke_dry_run.json
```

**Expected outcome**:
- Both commands complete in `< 30s` with zero external network calls and exit code `0`.
- `artifacts/evals/dev_dry_run.json` contains 20 `cases`: every `target_stage == "retrieval"` case has `phase2_entered: false`, `status: "exempt"`, `exemption_reason: "retrieval_only_stage"`; every `deny_access`/`abstain`/`clarify` case has `status: "exempt"`, `exemption_reason: "non_grounded_behavior"`; only `ground_answer` cases in `{generation, security, end_to_end}` have `status: "scored"`.
- `artifacts/evals/pr_smoke_dry_run.json` records `enforcement_active: false` and `trend_metadata`, exiting `0` regardless of semantic score values as long as Phase 1 passes.

---

## Scenario 3 — Rubric Calibration & Calibrated Mainline Enforcement (`SC-004`)

1. Verify `mainline_full` with default `evals/calibration/active_calibration.json` (`status: "uncalibrated"`) does **not** enforce semantic thresholds:
   ```bash
   uv run python -m evals.cli run \
     --profile mainline_full \
     --mode dry_run \
     --output artifacts/evals/mainline_uncalibrated.json
   ```
   **Expected**: Exit code `0`, `enforcement_active: false`, `enforcement_skip_reason: "uncalibrated"`.

2. Run the calibration workflow against a non-protected reviewed sample fixture (and promote to `calibrated` in a temporary artifact path):
   ```bash
   uv run python -m evals.cli calibrate \
     --sample tests/fixtures/evals/calibration_sample_dev.json \
     --mode dry_run \
     --output artifacts/evals/calibrated_record.json \
     --promote
   ```
   **Expected**: Exit code `0`; `calibrated_record.json` contains `status: "calibrated"`, `agreement` statistics, and `thresholds` (`faithfulness`, `citation_consistency`).

3. Run `mainline_full` pointing at the promoted calibration record:
   ```bash
   uv run python -m evals.cli run \
     --profile mainline_full \
     --mode dry_run \
     --calibration-path artifacts/evals/calibrated_record.json \
     --output artifacts/evals/mainline_calibrated.json
   ```
   **Expected**: `enforcement_active: true`; exits `0` when aggregate `faithfulness` and `citation_consistency` meet thresholds, and exits `1` (`verdict: "fail"`) if a threshold is breached (while `answer_relevance` stays informational).

---

## Scenario 4 — Protected Release Gate Skip, Required Mode, and Zero-Leak Verification (`SC-006`)

1. **Local clean skip** when protected file is absent and `RAG_PROTECTED_REQUIRED` is unset:
   ```bash
   RAG_PROTECTED_SUITE_PATH=/tmp/nonexistent_protected.json \
     uv run python -m evals.cli run \
     --profile release_protected \
     --mode dry_run \
     --output artifacts/evals/protected_skip.json
   ```
   **Expected**: Exit code `0`, `skipped: true`.

2. **Required-mode hard error** when `RAG_PROTECTED_REQUIRED=1` and file is absent:
   ```bash
   RAG_PROTECTED_SUITE_PATH=/tmp/nonexistent_protected.json \
   RAG_PROTECTED_REQUIRED=1 \
     uv run python -m evals.cli run \
     --profile release_protected \
     --mode dry_run \
     --output artifacts/evals/protected_missing.json
   ```
   **Expected**: Exit code `2` (`verdict: "error"`, `operational_error_category: "protected_suite_missing"`).

3. **Zero-leak invariant**: When executed against a synthetic 7-case protected fixture in automated integration tests (never reading real `evals/.secrets/protected_set.json` manually), `cases` in the output JSON is strictly `[]` and zero queries, answers, keywords, or `doc_id`s appear in stdout, stderr, or JSON output.

---

## Scenario 5 — Live RAGAS Evaluation (Optional, Requires Provider API Key)

With `GEMINI_API_KEY` set in `.env` (and optional `ai-observability` Langfuse stack up via `bash scripts/up.sh --ai-observability` if live `trace_id` export is desired):

```bash
set -a && source .env && set +a
uv run python -m evals.cli run \
  --profile pr_smoke \
  --mode live \
  --max-cost-usd 0.50 \
  --output artifacts/evals/pr_smoke_live.json
```

**Expected outcome**: Real synthesis via `LiteLLMGenerationAdapter` + real semantic scoring via `RagasSemanticJudgeAdapter` (`faithfulness`, `answer_relevance` with local FastEmbed embeddings, and `citation_consistency`), correlated `trace_id`s recorded per `val` case, and exit code `0` (provided Phase 1 deterministic checks pass and cost stays within `$0.50`).
