# Note 07: Operational and architectural nice-to-haves

**Date:** 2026-12-09 · **Status:** backlog (nice-to-have)

Note 04 tracks ML and retrieval pipeline evolution (reranking, query rewriting, CRAG). This note records **operational and architectural nice-to-haves** intentionally deferred from the initial baseline to preserve simplicity (Constitution Article 5):

1. Keeping Qdrant clean when previously indexed documents are archived, removed, or shortened during live re-ingestion.
2. Separating prompt assembly and citation verification from concrete LLM gateway adapter code once prompt governance or multi-prompt orchestration is introduced.
3. Adding automatic LLM provider/model fallback routing via `litellm.Router` once observability and multi-model evaluation are in place.
4. Introducing a dedicated `src/application/` layer (`use_cases/`, `ports/`, `dtos/`) to separate application-level outbound ports and operational DTOs from pure business domain entities once multi-step orchestration scales.
5. Scaling evaluation retrieval beyond an in-memory Qdrant corpus (`artifacts/corpus_points.json`) once corpus size outgrows single-process RAM.
6. Publishing Phase 2 semantic evaluation scores (`faithfulness`, `answer_relevance`, `citation_consistency`) to Langfuse UI correlated by `trace_id` for visual side-by-side prompt/model comparison.

---

## 1. Live Re-Ingestion: Archived, Deleted, and Shortened Documents

### Current behavior
Running `docker compose --env-file .env -f docker/docker-compose.yml run --rm ingestion` (or `bash scripts/up.sh --ingest`) while the Query API is running works live without restarting the API for **adding new documents** or **updating documents with the same or greater chunk count**:
- `QdrantStorageAdapter` derives deterministic `uuid5(chunk_id)` point IDs, so unchanged chunk IDs overwrite cleanly without duplicates.
- `QdrantRetrievalAdapter` queries Qdrant live on every request (no in-memory chunk cache), so newly indexed chunks are immediately searchable.

### Current limitation
Because `run_ingestion_pipeline` filters out `archived_records` in memory and performs **upsert-only** writes to Qdrant, three lifecycle transitions leave stale points behind:
1. **Active → `archived` (or removed from `manifest.json`):** previously indexed points remain in Qdrant with `status: "active"` and continue to be returned in search results.
2. **Shortened documents:** if a document drops from 5 chunks to 3, trailing chunks (`#3`, `#4`) remain orphaned in the collection.
3. **Permission tightening + shortening (governance risk):** if a shortened document also narrows `allowed_groups`, orphaned trailing chunks retain the older, broader access groups.

### Candidate approaches
- **Option A — Targeted deletion by `doc_id` (simple incremental sync):**
  - Delete existing points matching `doc_id` (already indexed as a `KEYWORD` payload field in `QdrantStorageAdapter`) for all `archived_records`, for any `doc_id` removed from the manifest, and before upserting updated active documents.
  - *Trade-off:* introduces a brief non-atomic window (milliseconds) between `delete` and `upsert` where a modified document has no chunks in Qdrant.
- **Option B — Blue-green Collection Aliases (atomic, production standard):**
  - Point `api` at a stable Qdrant alias (e.g. `governed_documents`).
  - Ingestion writes into a fresh versioned collection (e.g. `governed_documents_<timestamp_or_hash>`), validates point counts and parity, atomically switches the alias via `update_collection_aliases`, and deletes the previous collection.
  - *Benefits:* zero orphaned chunks, zero stale permissions, zero read-inconsistency window, and seamless zero-downtime embedding model migrations.


## 2. Prompt Assembly & Citation Verification Boundary

### Current behavior
`GenerationPort.generate(query, context, user_id) -> GenerationResult` is modeled as a high-level semantic port so `QueryOrchestrator` operates purely on domain objects (`RetrievedChunk`, `GenerationResult`) and `MockGenerationAdapter` can work directly on chunks without parsing prompt strings.

As a result, `LiteLLMGenerationAdapter` (`src/adapters/generation/litellm_adapter.py`) currently handles two distinct responsibilities in one class:
1. **Model gateway transport (pure adapter):** invoking `litellm.completion`, managing API keys, timeouts, structured output schemas, and mapping SDK exceptions to `TimeoutError` / `GenerationProviderError`.
2. **Synthesis & prompt policy (application-level concern):** constructing the prompt with XML `<evidence>` delimiters, sanitizing injected tags, defining `ground_answer`/`abstain`/`clarify` instructions, and deterministically verifying `cited_chunk_ids` against authorized chunks.

### Current limitation
Keeping both responsibilities inside `LiteLLMGenerationAdapter` is intentional and proportional while the system has a single synthesis step and a single real LLM adapter (Constitution Article 5). However, prompt framing and citation verification are application/governance policies rather than LiteLLM transport details, so leaving them inside a concrete adapter creates coupling and potential duplication once prompts become versioned artifacts or additional LLM steps/adapters are added.

### Candidate approach & when to trigger
- **Extract reusable synthesis helpers:** move prompt assembly (e.g., an application-layer `PromptBuilder` backed by a `PromptRegistryPort`) and deterministic citation verification out of `LiteLLMGenerationAdapter` into shared application/domain helpers, leaving the adapter focused strictly on LLM gateway invocation and response parsing.
- **When to trigger:** revisit when implementing **Langfuse Prompt Governance** (ADR 0013), where prompts are versioned and tagged by environment outside adapter code, or **Query Rewriting / CRAG** (Note 04, Phases 2–3), which introduce multiple distinct prompts coordinated inside `src/orchestration/`.

---

## 3. LLM Provider Fallback & Resilience Routing (`litellm.Router`)

### Current behavior
`LiteLLMGenerationAdapter` (`src/adapters/generation/litellm_adapter.py`) calls a single configured model (`LLM_MODEL_NAME`) via `litellm.completion(..., num_retries=0)`. Transient rate limits (`429`), quota exhaustion on the free tier, or upstream `5xx` outages surface directly as `GenerationProviderError` (`502`) or `TimeoutError` (`504`).

### Current limitation
Without a secondary model or failover policy, temporary provider instability or free-tier quota exhaustion immediately degrades query availability. Introducing fallbacks before observability (ADRs 0012–0013) and Phase 2 semantic evaluation (ADR 0015) would be premature, however, because silent failovers would be invisible in traces/metrics and untested for behavioral parity (`ground_answer`/`abstain`/`clarify` and citation accuracy).

### Candidate approach & constraints
- **LiteLLM in-process `Router`:** configure a primary + fallback model list (with cooldowns and optional RPM/TPM guards) strictly inside `LiteLLMGenerationAdapter`, keeping `GenerationPort` and `QueryOrchestrator` unchanged.
- **Latency budget constraint:** total attempt time across primary and fallback must stay strictly within `APISettings.timeout_budget_seconds` (currently `10.0s`) so HTTP `504` guarantees from ADR 0007 remain intact.
- **Governance & data-policy constraint (ADRs 0008–0009):** fallback models must be explicitly approved for the same data-handling posture as the primary provider (never silently fail over governed payloads to an unapproved provider), and every fallback event must be visible in operational/AI telemetry (`model_used`, `fallback_triggered`).
- **When to trigger:** after operational + AI observability (`003`–`004`) and Phase 2 RAGAS evaluations are active so fallback rate, latency impact, and output quality can be measured against the primary model.

---

## 4. Dedicated Application Layer (`src/application/{use_cases,ports,dtos}/`)

### Current behavior
The repository uses a pragmatic 3-layer hexagonal layout (`src/domain/`, `src/orchestration/` + `src/ingestion/`, `src/adapters/` + `src/api/`). All outbound behavioral ports (`src/domain/ports/*.py`) and their boundary Pydantic models (`VectorizedChunk`, `CallerContext`, `GovernedPromptTemplate`, `SemanticQueryTrace`) reside inside `src/domain/`, enforced by `.importlinter` (`domain-isolation`, `orchestration-isolation`, `adapters-isolation`).

### Current limitation
While `src/domain/ports/` is a standard, valid 3-layer hexagonal simplification for a small service with two primary workflows (ingestion and query), it conflates two distinct concepts inside `src/domain/`:
1. **Pure business domain entities & rules:** canonical documents, RBAC access catalogs (`enums.py`), lifecycle prioritization, and citation/behavior governance (`governance.py`).
2. **Application-level outbound ports & operational boundary DTOs:** vectorization/storage seams, prompt registry lookup contracts, and semantic AI trace payloads (`ai_traces.py`), which belong conceptually to the application/use-case boundary rather than core business domain modeling.

In `001` and `002`, this 3-layer layout caused zero friction because every port (`storage`, `embeddings`, `identity`, `retrieval`, `generation`) operated directly on core RAG concepts (`GovernedChunk`, `RetrievedChunk`, `GenerationResult`). In `004`, introducing the first purely cross-cutting analytical port (`AIObservabilityPort` / `SemanticQueryTrace`) is the exact point where the 3-layer simplification begins to show its seam.

### Candidate approach & when to trigger
- **Extract an explicit `src/application/` layer** in a dedicated structural refactor (no mixed feature changes):
  - `src/domain/`: strictly pure business entities, value objects, business catalogs (`enums.py`), and domain governance rules (`governance.py`), with zero port or telemetry/trace DTOs.
  - `src/application/use_cases/`: `QueryOrchestrator`, `IngestionPipeline`, and future multi-stage RAG workflows.
  - `src/application/ports/`: all `abc.ABC` behavioral ports (`RetrievalPort`, `GenerationPort`, `PromptRegistryPort`, `AIObservabilityPort`, etc.).
  - `src/application/dtos/`: application-boundary payloads such as `SemanticQueryTrace`, commands, and execution records.
  - Update `.importlinter` (`api`/`adapters` → `application` → `domain`), Constitution Article 2 references, and architectural contract tests in the same atomic PR.
- **When to trigger:** revisit before or during **`006` (Pipeline Evolution: Reranking, Query Rewriting, CRAG — Note 04)** if multiple distinct use cases, intermediate workflow DTOs, and additional outbound ports (reranker, query rewriter, evaluator) make the single `src/domain/` package noticeably crowded.

---

## 5. Large-Corpus Evaluation Scaling (Golden Subset / Staging Qdrant)

### Current behavior
`EvalPipelineRuntime` (`evals/pipeline.py`) loads all pre-computed points from `artifacts/corpus_points.json` into `QdrantClient(location=":memory:")`. This keeps `scripts/check.sh` and CI fast and container-free while the corpus is small.

### Current limitation
Loading the full corpus into single-process RAM will not scale to hundreds of thousands of documents or multi-GB vector sets.

### Candidate approaches & when to trigger
- **Golden subset in CI:** index only documents referenced by evaluation cases plus representative hard negatives/restricted neighbors, keeping PR checks fast and hermetic.
- **Dedicated staging Qdrant / snapshot:** point `EvalPipelineRuntime` to `QdrantClient(url=...)` against a persistent evaluation Qdrant instance or restored snapshot instead of `:memory:` (hexagonal `RetrievalPort` and `SemanticEvalOrchestrator` require zero changes).
- **When to trigger:** when `artifacts/corpus_points.json` build time or memory footprint noticeably slows CI or local `evals` runs.

---

## 6. Publishing Phase 2 Semantic Evaluation Scores to Langfuse UI

### Current behavior
`python -m evals.cli run` emits a concise single-line summary to stdout (`verdict`, counts, aggregate scores) and persists the full `SemanticEvaluationReport` JSON artifact (carrying `test_id`, `trace_id`, and per-case scores for non-protected suites).

### Current limitation
Inspecting per-case regressions or comparing prompt/model revisions across runs requires reading JSON report files manually rather than browsing side-by-side charts and case scores in Langfuse UI (`http://localhost:3001`).

### Candidate approach & constraints
- **Optional score exporter in `evals/adapters/`**: after `SemanticEvalOrchestrator` emits a report in `--mode live` (when Langfuse is enabled), publish `faithfulness`, `answer_relevance`, and `citation_consistency` via `langfuse.create_score(trace_id=..., name=..., value=...)` for each `SCORED` case with a non-null `trace_id`, keeping `src/` 100% untouched.
- **Zero-leak constraint**: never export scores, `trace_id`s, or case metadata for `suite_split == "protected"` (`release_protected` runs must remain strictly isolated from external UIs).
- **When to trigger:** once teams actively compare multiple prompt versions (`staging` vs. `production`) or judge runs in Langfuse UI alongside CI artifacts.
