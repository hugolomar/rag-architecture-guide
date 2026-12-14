# Phase 1 Data Model: AI Observability and Prompt Governance (`004-ai-observability`)

**Date**: 2026-12-11 | **Branch**: `004-ai-observability` | **Spec**: [spec.md](spec.md) | **Research**: [research.md](research.md)

All domain value objects and boundary entities strictly enforce Pydantic v2 discipline (`ConfigDict(extra="forbid", frozen=True)`), zero silent type coercion, canonical regex identifiers (`DocId`, `ChunkId`), and closed `StrEnum` taxonomies per Constitution Articles 1, 3, and 4 and `.agents/rules/domain-modeling-contracts.md`.

---

## 1. Operational Status & Stage Enumerations

To keep [src/domain/enums.py](../../src/domain/enums.py) strictly reserved for core business governance catalogs (`Department`, `Classification`, `LifecycleStatus`, `IdPGroup`, `BehaviorEnum`), the three operational enumerations live in their respective domain model modules (`src/domain/prompts.py` and `src/domain/queries.py`) rather than in `src/domain/enums.py`, keeping `src/domain/ports/*.py` strictly `abc.ABC`-only:

| Enum | Module | Values | Purpose |
| :--- | :--- | :--- | :--- |
| **`PromptStage`** | `src/domain/prompts.py` | `STAGING = "staging"`<br>`PRODUCTION = "production"` | Environment stage label used to resolve and roll back governed prompts without API redeploy (`FR-004`, `FR-005`). |
| **`PromptSource`** | `src/domain/prompts.py` | `REMOTE = "remote"`<br>`CACHE = "cache"`<br>`FALLBACK = "fallback"` | Deterministic provenance of the resolved prompt recorded in semantic and operational telemetry (`FR-004`, `FR-011`). |
| **`ModelCompletionStatus`** | `src/domain/queries.py` | `SUCCESS = "success"`<br>`SKIPPED = "skipped"`<br>`TIMEOUT = "timeout"`<br>`PROVIDER_ERROR = "provider_error"` | Outcome of the model-gateway invocation (`SKIPPED` when deterministic pre-synthesis resolution produces `deny_access` or `abstain` without calling the LLM) (`FR-001`). |

---

## 2. Prompt Models (`src/domain/prompts.py`) & Assembly Governance (`src/domain/governance.py`)

`src/domain/prompts.py` defines `PromptStage`, `PromptSource`, `GovernedPromptTemplate`, `PromptAssemblyMetadata`, `AssembledPrompt`, and `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` (importing only `RetrievedChunk` from `src/domain/queries.py`). The corresponding port `PromptRegistryPort(ABC)` lives alone in `src/domain/ports/prompt_registry.py` and imports strictly inward from `src/domain/prompts.py`.

Pure deterministic prompt isolation, dual `<evidence>` assembly (`sanitize_prompt_text`, `PromptBuilder`), and post-synthesis citation verification (`verify_citations`, `finalize_grounded_synthesis`) reside in `src/domain/governance.py` (importing only `enums.py`, `queries.py`, and `prompts.py`—zero imports from `ports/` or `ai_traces.py`), organized chronologically into three documented sections:
1. Pre-synthesis evidence & behavior governance (`prioritize_current_evidence`, `resolve_behavior`)
2. Prompt isolation & assembly governance (`sanitize_prompt_text`, `PromptBuilder`)
3. Post-synthesis citation governance (`verify_citations`, `finalize_grounded_synthesis`)

### 2.1 `GovernedPromptTemplate`
Immutable value object representing a synthesis prompt version resolved from `PromptRegistryPort` or local fallback.

| Field | Type | Constraints / Validation |
| :--- | :--- | :--- |
| `name` | `str` | Non-empty identifier (`min_length=1`), default canonical prompt name `"rag-synthesis"`. |
| `version` | `int \| None` | Positive integer (`ge=1`) when resolved from remote/cache; `None` when using built-in local fallback. |
| `stage` | `PromptStage` | Closed enum (`staging` or `production`). |
| `source` | `PromptSource` | Closed enum (`remote`, `cache`, or `fallback`). |
| `system_template` | `str` | Non-empty system instruction (`min_length=1`) enforcing evidence-only grounding and JSON output. |
| `user_template` | `str` | Non-empty template (`min_length=1`) that **MUST** contain both `{{query}}` and `{{evidence}}` placeholder tokens (validated via `@model_validator`). |

### 2.2 `PromptAssemblyMetadata`
Compact metadata attached to `AssembledPrompt` and `SemanticQueryTrace`.

| Field | Type | Constraints / Validation |
| :--- | :--- | :--- |
| `name` | `str` | Prompt name (`min_length=1`). |
| `version` | `int \| None` | Resolved remote prompt version (`ge=1`) or `None` for local fallback. |
| `stage` | `PromptStage` | Configured stage (`staging` or `production`). |
| `source` | `PromptSource` | Resolution source (`remote`, `cache`, `fallback`). |
| `fallback_reason` | `str \| None` | Populated only when `source == PromptSource.FALLBACK` (e.g., `"disabled"`, `"timeout"`, `"unreachable"`, `"not_found"`, `"invalid_template"`, `"auth_error"`). |
| `evidence_chunk_count` | `int` | Non-negative count (`ge=0`) of `<evidence>` blocks assembled. |

### 2.3 `AssembledPrompt`
Pure domain value object returned by `PromptBuilder.assemble(template, query, context)` and passed directly into `GenerationPort.generate(prompt, user_id)`:

| Field | Type | Purpose & Security Invariant |
| :--- | :--- | :--- |
| `metadata` | `PromptAssemblyMetadata` | Provenance (`name`, `version`, `stage`, `source`, `fallback_reason`) and evidence block count. |
| `query` | `str` | Original query text (retained for deterministic offline `MockGenerationAdapter` topical checks without changing `evals/`). |
| `context` | `tuple[RetrievedChunk, ...]` | Immutable authorized evidence chunks (retained for deterministic offline `MockGenerationAdapter` conflict/citation checks). |
| `system_message` | `str` | System prompt passed to the LLM and eligible for AI trace capture (contains no chunk text). |
| `user_message` | `str` | LLM-bound user message containing sanitized `query` and sanitized `<evidence doc_id="..." chunk_id="...">\n{chunk_text}\n</evidence>` blocks. **Never exported to Langfuse.** |
| `redacted_user_message` | `str` | AI-trace-bound user message built from the exact same template and sanitized `query`, where every `<evidence>` block body is deterministically replaced with `[CHUNK_TEXT_OMITTED]` (`FR-008`). |

---

## 3. Synthesis Invocation Models (`src/domain/queries.py`) & Semantic AI Trace Models (`src/domain/ai_traces.py`)

- `src/domain/queries.py` adds `ModelCompletionStatus`, `ModelInvocationMetadata`, and `GatewaySynthesisResult` alongside `GenerationResult` (preserving `GenerationResult(answer, behavior, citations)` 100% untouched).
- `src/domain/ai_traces.py` defines the four semantic AI trace models (`QueryRewriteArtifact`, `RetrievedChunkTraceItem`, `AuditDecisionItem`, `SemanticQueryTrace`), importing strictly inward from `enums.py`, `documents.py`, `queries.py`, and `prompts.py`. Neither `queries.py`, `prompts.py`, nor `governance.py` imports `ai_traces.py`.
- `src/domain/ports/ai_observability.py` defines only `AIObservabilityPort(ABC)`, importing `SemanticQueryTrace` from `src/domain/ai_traces.py`.

Intra-domain dependency DAG (strictly acyclic, all `ports/*.py` ABC-only pointing inward):
`enums.py` / `documents.py` → `queries.py` → `prompts.py` → `ai_traces.py`; `governance.py` → (`enums.py`, `queries.py`, `prompts.py`).

### 3.1 `QueryRewriteArtifact`
Forward-compatible optional value object for future query-rewriting stages (`FR-001`, Note 04).

| Field | Type | Constraints / Validation |
| :--- | :--- | :--- |
| `original_query` | `str` | Raw (pre-redaction) or redacted inquiry prior to rewrite (`min_length=1`). |
| `rewritten_query` | `str` | Rewritten search inquiry (`min_length=1`). |
| `strategy` | `str` | Identifier of the rewrite strategy (`min_length=1`). |

### 3.2 `RetrievedChunkTraceItem`
Identifier-only retrieval record for semantic AI traces. **Structurally lacks a `text` field (`extra="forbid"`)** so chunk body text can never be attached (`FR-008`).

| Field | Type | Constraints / Validation |
| :--- | :--- | :--- |
| `doc_id` | `DocId` | Canonical regex `^DOC-[A-Z]{2,4}-[0-9]{3}$`. |
| `chunk_id` | `ChunkId` | Canonical regex `^DOC-[A-Z]{2,4}-[0-9]{3}#c[0-9]+$`. |
| `rank` | `int` | 1-based retrieval rank (`ge=1`) after `prioritize_current_evidence`. |
| `score` | `float` | Hybrid RRF relevance score. |
| `status` | `LifecycleStatus` | `current` or `deprecated` (`archived` excluded pre-retrieval). |
| `department` | `Department` | Closed department catalog. |
| `classification` | `Classification` | Closed sensitivity classification catalog. |

### 3.3 `AuditDecisionItem`
Non-sensitive governance/filtering audit metadata recorded in the trace (`FR-008`, ADR 0013 §3).

| Field | Type | Constraints / Validation |
| :--- | :--- | :--- |
| `stage` | `str` | Pipeline stage (e.g., `"query.identity_validation"`, `"query.retrieval"`, `"query.citation_verification"`). |
| `reason` | `str` | Deterministic machine-readable decision reason (e.g., `"no_entitled_groups"`, `"zero_authorized_chunks"`, `"hallucinated_citations_dropped"`). |
| `doc_id` | `DocId \| None` | Optional canonical document identifier when applicable. |

### 3.4 `ModelInvocationMetadata`
Telemetry describing the upstream LLM gateway call (`FR-001`).

| Field | Type | Constraints / Validation |
| :--- | :--- | :--- |
| `provider` | `str` | Model provider prefix parsed from model identifier (e.g., `"gemini"`, `"mock"`). |
| `model_id` | `str` | Full model identifier (e.g., `"gemini/gemini-3.8-flash"`). |
| `latency_ms` | `float` | Non-negative call latency in milliseconds (`ge=0.0`). |
| `input_tokens` | `int \| None` | Prompt token count (`ge=0`) when reported by provider. |
| `output_tokens` | `int \| None` | Completion token count (`ge=0`) when reported by provider. |
| `total_tokens` | `int \| None` | Total token count (`ge=0`) when reported by provider. |
| `completion_status` | `ModelCompletionStatus` | `success`, `skipped`, `timeout`, or `provider_error`. |

### 3.5 `GatewaySynthesisResult` (`src/domain/queries.py` — Pure `GenerationPort` Output)
Returned by `GenerationPort.generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult`. `GenerationResult(answer, behavior, citations)` remains **100% untouched** as the final verified output of `QueryOrchestrator` (`finalize_grounded_synthesis`), eliminating any round-trip diagnostic smuggling:

| Field | Type | Purpose & Governance Invariant |
| :--- | :--- | :--- |
| `behavior` | `Literal[BehaviorEnum.GROUND_ANSWER, BehaviorEnum.ABSTAIN, BehaviorEnum.CLARIFY]` | Raw synthesis behavior emitted by the model gateway. **`DENY_ACCESS` is prohibited at the type level** (Constitution Article 7: authorization is never delegated to the generative model). |
| `answer` | `str` | Raw synthesized answer text emitted by the model gateway. |
| `cited_chunk_ids` | `list[str]` | Unverified raw chunk IDs returned by the model gateway, verified post-gateway against authorized `context` by `finalize_grounded_synthesis()` in `src/domain/governance.py`. |
| `invocation` | `ModelInvocationMetadata` | Provider, model ID, latency, token counts, and completion status captured directly by the model-gateway adapter. |

### 3.6 `SemanticQueryTrace`
Root domain payload passed to `AIObservabilityPort.record_query_trace(trace_payload)`:

| Field | Type | Constraints / Validation |
| :--- | :--- | :--- |
| `trace_id` | `str` | 32-char lowercase hex OpenTelemetry trace ID (or deterministic fallback hex ID in isolated unit tests). |
| `request_id` | `str` | HTTP `X-Request-ID` correlation identifier. |
| `user_id` | `str` | Opaque caller `sub` identifier from verified `CallerContext`. |
| `query_text` | `str` | User query text (subject to pre-export redaction by `AITraceRedactor`). |
| `rewrite_artifact` | `QueryRewriteArtifact \| None` | Optional query rewrite record (`None` until Note 04 query rewriting is active). |
| `retrieved_chunks` | `list[RetrievedChunkTraceItem]` | Ordered authorized chunk identifiers and ranking metadata (zero chunk text). |
| `audit_events` | `list[AuditDecisionItem]` | Non-sensitive governance/audit events recorded during execution. |
| `prompt_metadata` | `PromptAssemblyMetadata \| None` | Present whenever prompt resolution ran (`None` on early `deny_access` or empty-retrieval `abstain`). |
| `assembled_system_prompt` | `str \| None` | System message sent to model gateway (if invoked). |
| `assembled_user_prompt` | `str \| None` | Chunk-omitted `redacted_user_message` (never raw chunk text). |
| `model_invocation` | `ModelInvocationMetadata` | Model invocation metrics (`completion_status=SKIPPED` when LLM was bypassed). |
| `response_answer` | `str` | Final governed answer or refusal message (subject to pre-export redaction). |
| `cited_chunk_ids` | `list[ChunkId]` | Verified citation chunk IDs returned to caller. |
| `behavior` | `BehaviorEnum` | Mutually exclusive outcome: `ground_answer`, `deny_access`, `abstain`, or `clarify`. |
| `total_latency_ms` | `float` | End-to-end orchestration duration in milliseconds (`ge=0.0`). |

---

## 4. Deterministic State & Resolution Rules

### 4.1 Prompt Resolution Precedence (`FR-004`)
```text
[Resolve (name, stage)]
   │
   ├─ 1. AI observability disabled? ──────────────────────────────► Local Fallback (source=fallback, reason="disabled")
   │
   ├─ 2. Fresh entry in thread-safe TTL cache (age < 60s)? ───────► Cached Template (source=cache, version=N)
   │
   ├─ 3. Remote fetch from Langfuse within 1.5s timeout:
   │      ├─ Network error / timeout (>1.5s) / auth failure ──────► Local Fallback (source=fallback, reason="timeout"|"unreachable"|"auth_error")
   │      ├─ Stage label ('staging'|'production') not found ──────► Local Fallback (source=fallback, reason="not_found")
   │      ├─ Missing {{query}} or {{evidence}} placeholders ──────► Local Fallback (source=fallback, reason="invalid_template")
   │      └─ Valid template ──► Store in TTL cache ───────────────► Remote Template (source=remote, version=N)
```

### 4.2 Behavior & Completion Status Mapping (`FR-001`)
| Pipeline Path | `behavior` | `model_invocation.completion_status` | Trace Emitted? |
| :--- | :--- | :--- | :---: |
| Unauthenticated (`401` before `CallerContext` exists) | *(None — HTTP 401)* | *(Not invoked)* | No (captured by operational audit log) |
| Authenticated, `len(groups) == 0` | `deny_access` | `skipped` | **Yes** |
| Authenticated, `len(evidence) == 0` after security trimming | `abstain` | `skipped` | **Yes** |
| LLM succeeds (`ground_answer`, `abstain`, `clarify`, or degraded to `abstain` on zero valid citations) | `ground_answer` / `abstain` / `clarify` | `success` | **Yes** |
| LLM times out (`TimeoutError` → HTTP `504`) | `abstain` (diagnostic fallback on failed trace) | `timeout` | **Yes** (non-blocking before re-raise) |
| LLM fails (`GenerationProviderError` → HTTP `502`) | `abstain` (diagnostic fallback on failed trace) | `provider_error` | **Yes** (non-blocking before re-raise) |
