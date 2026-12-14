# Contracts: AI Observability Ports, Telemetry Boundary & Local Deployment

**Feature**: `004-ai-observability` | **Date**: 2026-12-11 | **Spec**: [spec.md](../spec.md)

This contract governs the internal hexagonal boundaries, semantic AI trace schema in Langfuse, prompt governance template format, cross-plane operational telemetry signals, Docker Compose `ai-observability` profile, and `scripts/up.sh` CLI modes. Existing public HTTP contracts (`POST /query`, `GET /health` in `specs/002-query-api/`) remain **100% unchanged**.

---

## 1. Hexagonal Port Contracts (`src/domain/ports/prompt_registry.py`, `src/domain/ports/generation.py`, & `src/domain/ports/ai_observability.py`)

Per Constitution Articles 2 and 3, all cross-layer seams inherit nominally from `abc.ABC` with `@abstractmethod`, following the repository's one-port-per-file, ABC-only convention (`embeddings.py`, `storage.py`, `identity.py`, `retrieval.py`, `generation.py`, `prompt_registry.py`, `ai_observability.py`), with all domain models residing in `src/domain/*.py` (`documents.py`, `queries.py`, `prompts.py`, `ai_traces.py`). `typing.Protocol` and duck typing are prohibited, and zero vendor SDK types (`langfuse`, `litellm`) appear in any port contract (`FR-002`, amended ADR 0013 §4).

### 1.1 `src/domain/ports/prompt_registry.py`

```python
from abc import ABC, abstractmethod

from src.domain.prompts import GovernedPromptTemplate, PromptStage


class PromptRegistryPort(ABC):
    """Abstract behavioral port for environment-staged prompt resolution."""

    @abstractmethod
    def resolve_prompt(
        self,
        name: str,
        stage: PromptStage,
    ) -> GovernedPromptTemplate:
        """Resolve a validated prompt template for the target stage or return local fallback.

        Implementations MUST enforce bounded fetch timeouts, thread-safe caching,
        placeholder validation, and non-throwing deterministic fallback so prompt
        registry outages never fail a query.
        """
        raise NotImplementedError
```

### 1.2 `src/domain/ports/generation.py`

```python
from abc import ABC, abstractmethod

from src.domain.prompts import AssembledPrompt
from src.domain.queries import GatewaySynthesisResult


class GenerationPort(ABC):
    """Abstract behavioral port for pure model-gateway synthesis transport."""

    @abstractmethod
    def generate(
        self,
        prompt: AssembledPrompt,
        user_id: str,
    ) -> GatewaySynthesisResult:
        """Invoke the model gateway with an already-assembled governed prompt.

        Prompt selection, <evidence> delimiter assembly, and post-generation
        deterministic citation verification are owned by domain/orchestration,
        leaving implementations strictly focused on model invocation, structured
        payload parsing, and invocation telemetry (latency, token usage).
        """
        raise NotImplementedError
```

### 1.3 `src/domain/ports/ai_observability.py`

```python
from abc import ABC, abstractmethod

from src.domain.ai_traces import SemanticQueryTrace


class AIObservabilityPort(ABC):
    """Abstract behavioral port for semantic AI query tracing."""

    @abstractmethod
    def record_query_trace(self, trace_payload: SemanticQueryTrace) -> None:
        """Scrub and enqueue a semantic AI trace non-blockingly.

        Implementations MUST never raise transport or SDK exceptions to callers
        and MUST scrub sensitive patterns prior to export.
        """
        raise NotImplementedError

    @abstractmethod
    def flush_and_shutdown(self) -> None:
        """Flush buffered AI traces within a bounded timeout and release resources."""
        raise NotImplementedError
```

### Orchestration Pipeline Flow (`QueryOrchestrator`)
`QueryOrchestrator` owns the full governed workflow without round-trip diagnostic smuggling:
1. `TokenValidatorPort.validate_token(bearer_token)` → `CallerContext` (if unentitled → emit `SemanticQueryTrace` with `behavior=DENY_ACCESS`, `completion_status=SKIPPED` and return `GenerationResult`).
2. `RetrievalPort.retrieve(...)` + `prioritize_current_evidence(...)` → `list[RetrievedChunk]` (if empty → emit `SemanticQueryTrace` with `behavior=ABSTAIN`, `completion_status=SKIPPED` and return `GenerationResult`).
3. `PromptRegistryPort.resolve_prompt(name, stage)` (or `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` when `prompt_registry is None` in offline tests/`evals`) + `PromptBuilder.assemble(template, query, evidence)` → `AssembledPrompt`.
4. `GenerationPort.generate(prompt=assembled_prompt, user_id=caller_context.user_id)` → `GatewaySynthesisResult` (if `TimeoutError` or `GenerationProviderError` is raised → emit `SemanticQueryTrace` with `completion_status=TIMEOUT|PROVIDER_ERROR` and re-raise).
5. `finalize_grounded_synthesis(raw_result, evidence)` (`verify_citations`) → verified `GenerationResult(answer, behavior, citations)` + `dropped_citation_ids`.
6. `AIObservabilityPort.record_query_trace(SemanticQueryTrace(...))` using `assembled_prompt.metadata`, `assembled_prompt.redacted_user_message`, `raw_result.invocation`, and final `GenerationResult`.

### Concrete Adapters (`src/adapters/ai_observability/`)
- `LangfusePromptRegistryAdapter(PromptRegistryPort)`: Resolves versioned prompts from Langfuse by `(name, label=stage.value)` with a `60s` thread-safe TTL cache, `1.5s` fetch timeout, template validation via `PromptBuilder.validate_template()`, and deterministic fallback to `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE`.
- `LocalFallbackPromptRegistryAdapter(PromptRegistryPort)`: Always returns `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` (`source=PromptSource.FALLBACK, fallback_reason="disabled"`).
- `LangfuseAIObservabilityAdapter(AIObservabilityPort)`: Applies `AITraceRedactor`, maps `SemanticQueryTrace` onto an isolated-`TracerProvider` Langfuse client correlated by `trace_id`, and flushes on shutdown within `3.0s`.
- `NoOpAIObservabilityAdapter(AIObservabilityPort)`: Safe zero-network implementation used when `LANGFUSE_ENABLED=false` or in unit tests.

### Static Import-Graph Enforcement (`.importlinter`)
- `domain-isolation`: adds `langfuse` to `forbidden_modules`.
- `orchestration-isolation`: adds `src.adapters.ai_observability` and `langfuse` to `forbidden_modules`.
- `api-boundary-isolation`: adds `src.adapters.ai_observability` and `langfuse` to `forbidden_modules`.
- `adapters-isolation` *(new bidirectional hexagonal contract)*: forbids `src.adapters` from importing `src.orchestration`, `src.api`, or `src.ingestion`.
- `tests/contract/test_architecture_contracts.py`: registers `PromptRegistryPort` (`src.domain.ports.prompt_registry`), `AIObservabilityPort` (`src.domain.ports.ai_observability`), all 4 concrete adapters, and verifies both `orchestration-isolation` and `adapters-isolation`.

---

## 2. Governed Prompt Template Contract (`rag-synthesis`)

- **Canonical Prompt Name**: `rag-synthesis` (configurable via `LANGFUSE_PROMPT_NAME`).
- **Langfuse Prompt Type**: `"chat"` (2-message template: `system` + `user`) or `"text"` compiled via `PromptBuilder`; standardized on **`"chat"`** with `[{"role": "system", "content": ...}, {"role": "user", "content": "... {{query}} ... {{evidence}} ..."}]` so both system and user instructions are versioned atomically in Langfuse UI.
- **Required Variables in `user` Message**: `{{query}}` and `{{evidence}}`. Any remote prompt version missing either placeholder fails validation and triggers local fallback (`reason="invalid_template"`).
- **Environment Labels**: `staging` and `production` (`LANGFUSE_PROMPT_STAGE`, default `production`).
- **Evidence Block Format (Invariant)**:
  - Sent to LLM (`user_message`):
    ```xml
    <evidence doc_id="DOC-ENG-001" chunk_id="DOC-ENG-001#c0">
    {sanitized_chunk_text}
    </evidence>
    ```
  - Exported to Langfuse (`redacted_user_message`):
    ```xml
    <evidence doc_id="DOC-ENG-001" chunk_id="DOC-ENG-001#c0">
    [CHUNK_TEXT_OMITTED]
    </evidence>
    ```

---

## 3. Langfuse Semantic Trace Mapping & Redaction Contract

Each `SemanticQueryTrace` produces one correlated trace in Langfuse:

| Langfuse Concept | Populated Fields | Hygiene Guarantee |
| :--- | :--- | :--- |
| **Root Trace (`rag.query`)** | `trace_id` (exact 32-hex OTel `trace_id`), `user_id` (opaque `sub`), `input={"query": redacted_query, "rewrite": redacted_rewrite}`, `output={"answer": redacted_answer, "behavior": behavior.value, "cited_chunk_ids": cited_chunk_ids}`, `tags=[f"behavior:{behavior.value}", f"prompt_stage:{stage}"]`, `metadata={"request_id": request_id, "total_latency_ms": total_latency_ms, "audit_events": [...]}` | Scrubbed by `AITraceRedactor`; zero `Authorization` headers, secrets, emails, or chunk text. |
| **Child Span (`rag.retrieval`)** | `output={"retrieved_chunks": [RetrievedChunkTraceItem...]}`, `metadata={"candidate_count": len(retrieved_chunks)}` | Contains only `doc_id`, `chunk_id`, `rank`, `score`, `status`, `department`, `classification`—zero chunk body text. |
| **Child Generation (`rag.generation`)** | Recorded when `completion_status != SKIPPED`: `model=model_id`, `input=[{"role": "system", "content": redacted_system_prompt}, {"role": "user", "content": redacted_user_prompt}]`, `output=redacted_answer`, `usage_details={"input": input_tokens, "output": output_tokens, "total": total_tokens}`, `prompt` linked when `source in (REMOTE, CACHE)`, `metadata={"provider": provider, "completion_status": status, "prompt_name": ..., "prompt_version": ..., "prompt_stage": ..., "prompt_source": ..., "latency_ms": ...}` | `<evidence>` bodies strictly contain `[CHUNK_TEXT_OMITTED]`; linked to exact Langfuse prompt version for analytics. |

### Pre-Export Redaction Rules (`AITraceRedactor`)
1. `Bearer\s+[A-Za-z0-9\-._~+/]+=*` → `Bearer [REDACTED]`
2. `([?&](?:api_)?key=)[^&\s]+` → `\1[REDACTED]`
3. `(x-api-key)\s*[:=]\s*[^\s,]+` → `\1=[REDACTED]`
4. `(authorization\s*[:=]\s*(?:basic|digest)\s+)[^\s,]+` → `\1[REDACTED]`
5. `(password|secret|token|api_key)\s*[:=\s]\s*[^\s,&]+` → `\1=[REDACTED]`
6. `\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b` → `[REDACTED_EMAIL]`
7. Optional custom regexes from `AI_TRACE_REDACTION_PATTERNS` → `[REDACTED_CUSTOM]`

---

## 4. Cross-Plane Operational Telemetry Contract (`TelemetryManager`)

Emitted to Alloy → Prometheus / Tempo / Loki (**never** containing query text, prompt templates, or LLM answers). Operational metrics and warning logs are recorded directly inside `LangfusePromptRegistryAdapter` and `LangfuseAIObservabilityAdapter` via injected `TelemetryManager`, keeping `QueryOrchestrator` decoupled from `src.adapters.telemetry` (which only uses `opentelemetry.trace.Tracer` for child spans):

| Signal Type | Name | Attributes / Fields |
| :--- | :--- | :--- |
| **OTel Histogram** | `ai_observability.prompt.latency` (`unit="ms"`) | `stage` (`staging`\|`production`), `source` (`remote`\|`cache`\|`fallback`) |
| **OTel Counter** | `ai_observability.prompt.fallback` (`unit="1"`) | `stage` (`staging`\|`production`), `reason` (`disabled`\|`timeout`\|`unreachable`\|`not_found`\|`invalid_template`\|`auth_error`) |
| **OTel Counter** | `ai_observability.trace.export_errors` (`unit="1"`) | `reason` (`enqueue_error`\|`flush_timeout`\|`sdk_error`) |
| **OTel Child Span** | `query.prompt_resolution` | `prompt.name`, `prompt.stage`, `prompt.source`, `prompt.version` (int or `-1` on fallback) |
| **Structured JSON Log** | `stage="ai_observability.fallback"` or `"ai_observability.export"` | `level="WARNING"`, `trace_id`, `span_id`, `request_id`, `fallback_reason` / `error_code` (only on unexpected degradation when `LANGFUSE_ENABLED=true`, never spamming warnings when intentionally disabled) |

---

## 5. Docker Compose (`ai-observability` Profile) & CLI Startup Contract

### 5.1 Services under `profiles: ["ai-observability"]`
| Service | Container Name | Pinned Image | `mem_limit` | Host Port | Healthcheck |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `langfuse-postgres` | `rag-langfuse-postgres` | `postgres:16.6-alpine` | `512m` | *(none)* | `pg_isready -U ${LANGFUSE_POSTGRES_USER} -d ${LANGFUSE_POSTGRES_DB}` |
| `langfuse-clickhouse` | `rag-langfuse-clickhouse` | `clickhouse/clickhouse-server:24.8-alpine` | `2g` | *(none)* | `wget --no-verbose --tries=1 --spider http://127.0.0.1:8123/ping` |
| `langfuse-redis` | `rag-langfuse-redis` | `redis:7.4-alpine` | `256m` | *(none)* | `redis-cli -a "${LANGFUSE_REDIS_PASSWORD}" ping` |
| `langfuse-minio` | `rag-langfuse-minio` | `minio/minio:RELEASE.2024-11-07T00-52-20Z` | `512m` | *(none)* | `mc ready local` (starts via `mkdir -p /data/langfuse && minio server /data ...`) |
| `langfuse-worker` | `rag-langfuse-worker` | `langfuse/langfuse-worker:4.97.0` | `1g` | *(none)* | `wget --no-verbose --tries=1 --spider http://127.0.0.1:3030/api/health` |
| `langfuse-web` | `rag-langfuse-web` | `langfuse/langfuse:4.97.0` | `1g` | `3001:3000` | `wget --no-verbose --tries=1 --spider http://127.0.0.1:3000/api/public/health` |

- **Alloy Exclusion Invariant**: `docker/observability/alloy/config.alloy` retains `regex = "^(qdrant|keycloak)$"` unchanged. Zero `langfuse-*` container logs enter Loki.
- **Langfuse Log & Telemetry Hygiene**: `langfuse-web` and `langfuse-worker` set `LANGFUSE_LOG_LEVEL=warn`, `LANGFUSE_LOG_FORMAT=json`, `TELEMETRY_ENABLED=false`, and omit `OTEL_EXPORTER_OTLP_ENDPOINT`.

### 5.2 `scripts/up.sh` Deterministic Mode Matrix (`FR-013`)
| Invocation | Active Compose Profiles | `OTEL_EXPORTER_OTLP_ENDPOINT` | `LANGFUSE_ENABLED` | Prompt Seeding Run? |
| :--- | :--- | :--- | :---: | :---: |
| `bash scripts/up.sh [--ingest]` | `observability` (+ `ingestion` if needed) | `http://alloy:4317` (default) | `false` | No |
| `bash scripts/up.sh --core-only [--ingest]` | *(none)* (+ `ingestion` if needed) | `""` (disabled) | `false` | No |
| `bash scripts/up.sh --ai-observability [--ingest]` | `ai-observability` (+ `ingestion` if needed) | `""` (disabled) | `true` | **Yes** (`seed_langfuse_prompts.py`) |
| `bash scripts/up.sh --all [--ingest]` | `observability`, `ai-observability` (+ `ingestion` if needed) | `http://alloy:4317` (default) | `true` | **Yes** (`seed_langfuse_prompts.py`) |
| Multiple mode flags (e.g. `--core-only --all`) | *(aborts prior to `docker compose`)* | N/A | N/A | Exits with code `1` and usage error |
