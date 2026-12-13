# Phase 0 Research: AI Observability and Prompt Governance (`004-ai-observability`)

**Date**: 2026-12-11 | **Branch**: `004-ai-observability` | **Spec**: [spec.md](spec.md)

This document consolidates all technical decisions, compatibility checks, and architectural trade-offs resolved prior to Phase 1 design. Zero `NEEDS CLARIFICATION` items remain.

---

## 1. Langfuse Python SDK & Server Compatibility on Python 3.14

- **Decision**: Use **Langfuse Python SDK v5 (`langfuse>=5.0,<6.0`)** in `pyproject.toml` paired with **Langfuse Self-Hosted Server v4 (`docker.io/langfuse/langfuse:4.97.0` and `docker.io/langfuse/langfuse-worker:4.97.0`)** in `docker/docker-compose.yml`.
- **Rationale**:
  - The repository mandates **Python 3.14** and **Pydantic v2** (Constitution Articles 1 & 4). Legacy Langfuse SDKs (`v2` / early `v3`) carried Pydantic v1 compatibility shims that break or emit warnings on Python 3.14. Langfuse Python SDK `v5` natively uses Pydantic v2, `httpx`, and `opentelemetry-sdk` (`Python >=3.11`), making it cleanly compatible with Python 3.14 and `mypy --strict`.
  - Upstream Langfuse container releases are on the v4 release line (`4.97.0`) with the distributed 6-service self-hosted architecture (`langfuse-web`, `langfuse-worker`, PostgreSQL, ClickHouse, Redis, MinIO). Pinning explicit tags (`4.97.0` and pinned Alpine/release tags for backing stores) satisfies Constitution Article 14 and `test_docker_compose_contracts.py` (`:latest` is prohibited).
- **Alternatives considered**:
  - *Langfuse SDK v2 + Server v2*: Rejected because v2 lacks ClickHouse analytical scaling, relies on legacy Pydantic v1 internals incompatible with Python 3.14, and is deprecated upstream.
  - *Direct raw REST calls via `httpx` without `langfuse` SDK*: Rejected per Constitution Article 5 (avoid reinventing vendor batching, prompt compilation/caching primitives, and OTLP observation framing when the official SDK is isolated cleanly behind an adapter).

---

## 2. Dual-Plane OpenTelemetry Isolation (`TracerProvider` Segregation)

- **Decision**: Instantiate `Langfuse(..., tracer_provider=TracerProvider())` inside `LangfuseAdapter` with a **dedicated, non-global OpenTelemetry `TracerProvider`**, completely separate from `TelemetryManager.tracer_provider` (`src/adapters/telemetry/otel_emitter.py`), and correlate traces explicitly by passing the active operational `trace_id` (32-hex string) via `trace_context={"trace_id": trace_id}`.
- **Rationale**:
  - Langfuse Python SDK v5 is built natively on OpenTelemetry and, by default, attaches its span processor to the global `TracerProvider`.
  - Meanwhile, ADR 0013 and `FR-009` enforce a hard confidentiality boundary: user query text, assembled prompts, and LLM responses must go **exclusively** to Langfuse and **never** to operational telemetry (Alloy → Tempo/Loki).
  - Because `TelemetryManager` already creates its own dedicated `TracerProvider` for Alloy OTLP gRPC export, giving `Langfuse` its own isolated `TracerProvider` guarantees **by construction** that AI-semantic observations (with query text and prompts) never enter `TelemetryManager`'s OTLP exporter to Tempo, and operational HTTP/ingestion spans never pollute Langfuse. Passing `trace_id` explicitly preserves 1:1 cross-plane correlation between Grafana (Loki/Tempo) and Langfuse UI.
- **Alternatives considered**:
  - *Sharing a single global `TracerProvider` with attribute filtering*: Rejected because any misconfigured processor filter would leak governed query/prompt text into Tempo, violating ADR 0013 and `SC-004`.

---

## 3. Hexagonal Port Boundaries & Pure Model-Gateway Decoupling (`GenerationPort`)

- **Decision**:
  1. Introduce two focused nominal behavioral ports (`abc.ABC`) following the repository's one-port-per-file, ABC-only convention under `src/domain/ports/`, both injected directly into `QueryOrchestrator`, with their Pydantic v2 models placed in dedicated domain model modules (`src/domain/prompts.py`, `src/domain/ai_traces.py`, and `src/domain/queries.py`), keeping `src/domain/enums.py` strictly for business governance catalogs:
     - `src/domain/ports/prompt_registry.py`: `PromptRegistryPort` (`resolve_prompt(name: str, stage: PromptStage) -> GovernedPromptTemplate`), importing its models (`PromptStage`, `PromptSource`, `GovernedPromptTemplate`, `PromptAssemblyMetadata`, `AssembledPrompt`, `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE`) from `src/domain/prompts.py`.
     - `src/domain/ports/ai_observability.py`: `AIObservabilityPort` (`record_query_trace(trace_payload: SemanticQueryTrace) -> None`, `flush_and_shutdown() -> None`), importing its trace models (`QueryRewriteArtifact`, `RetrievedChunkTraceItem`, `AuditDecisionItem`, `SemanticQueryTrace`) from `src/domain/ai_traces.py`.
  2. Move prompt construction, delimiter sanitization, template placeholder validation, chunk-omitted trace prompt rendering, and deterministic citation verification completely out of `src/adapters/generation/litellm_adapter.py` into `src/domain/governance.py` (`sanitize_prompt_text`, `PromptBuilder`, `verify_citations`, `finalize_grounded_synthesis`), organized into three chronological governance sections (pre-synthesis, prompt assembly, post-synthesis), importing only `enums.py`, `queries.py`, and `prompts.py` (zero imports from `ports/` or `ai_traces.py`).
  3. Evolve `GenerationPort.generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult` into a **pure model-gateway transport seam** (aligned with Constitution Articles 2–3 and ADR 0013 §4):
     - `QueryOrchestrator` resolves the prompt via `PromptRegistryPort` (falling back to pure domain `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` when `prompt_registry is None` in offline tests/`evals`), builds `AssembledPrompt` via `PromptBuilder.assemble(template, query, evidence)`, invokes `GenerationPort.generate(prompt, user_id)`, runs deterministic `finalize_grounded_synthesis(raw, evidence)` in domain/orchestration to produce an untouched `GenerationResult(answer, behavior, citations)`, and emits `SemanticQueryTrace` directly to `AIObservabilityPort`—with **zero round-trip diagnostics smuggling** through `GenerationResult`.
     - `AssembledPrompt` (in `src/domain/prompts.py`) carries `query` and `context: tuple[RetrievedChunk, ...]` alongside `system_message`, `user_message`, and `redacted_user_message`, so `MockGenerationAdapter` (and `evals/conftest.py`) retains 100% deterministic offline topical/conflict parity without modifying `evals/`.
     - `GatewaySynthesisResult` (alongside `ModelCompletionStatus` and `ModelInvocationMetadata` in `src/domain/queries.py`) restricts model outputs at the type level to `Literal[BehaviorEnum.GROUND_ANSWER, BehaviorEnum.ABSTAIN, BehaviorEnum.CLARIFY]`, making Constitution Article 7 (*"Authorization is never delegated to the generative model"*) an unrepresentable invalid state (`DENY_ACCESS` can never originate from `GenerationPort`).
  4. Emit operational client-health metrics (`ai_observability.prompt.latency`, `ai_observability.prompt.fallback`, `ai_observability.trace.export_errors`) and scrubbed degradation warnings inside `LangfusePromptRegistryAdapter` and `LangfuseAIObservabilityAdapter` (via injected `TelemetryManager`), keeping `QueryOrchestrator` completely decoupled from `src.adapters.telemetry`.
- **Rationale**:
  - Eliminates the architectural smell of `LiteLLMGenerationAdapter` depending on `PromptRegistryPort`, assembling `<evidence>` XML, verifying citations, and smuggling `prompt_metadata` / `redacted_user_prompt` back up to `QueryOrchestrator`.
  - Keeps `src/domain/enums.py` untouched for core business catalogs, keeps every file in `src/domain/ports/` strictly `abc.ABC`-only pointing inward, and preserves a strict acyclic intra-domain import DAG (`enums` / `documents` ← `queries` ← `prompts` ← `ai_traces`; `governance` depends only on `enums`, `queries`, and `prompts` with zero dependency on `ports/` or `ai_traces`).
  - Sets up the exact orchestration pattern needed for `006` (Query Rewriting & CRAG, Note 04), where multiple distinct governed prompts are coordinated inside `src/orchestration/`.
  - Updating `.importlinter` and `tests/contract/test_architecture_contracts.py` to forbid `src.adapters.ai_observability` and `langfuse` across `src.domain`, `src.orchestration`, and `src.api.routes`/`src.api.schemas`—and adding a new `adapters-isolation` contract forbidding `src.adapters` from importing `src.orchestration`, `src.api`, or `src.ingestion`—enforces Articles 2 & 12 bidirectionally in CI.
- **Alternatives considered**:
  - *Keeping `GenerationPort.generate(query, context, user_id)` frozen and injecting `PromptRegistryPort` into `LiteLLMGenerationAdapter`*: Rejected because it leaves prompt governance and citation policy coupled inside a concrete transport adapter and forces round-trip diagnostic smuggling inside `GenerationResult`.
  - *Single combined `LangfusePort` for both prompts and tracing*: Rejected because prompt lookup (`PromptRegistryPort`, read-only policy artifact with TTL cache & fallback) and trace export (`AIObservabilityPort`, write-only telemetry sink + shutdown flush) have distinct lifecycles, failure modes, and test doubles.

---

## 4. Pre-Export Redaction & Chunk Body Omission (`<evidence>` Sanitization)

- **Decision**: Enforce two deterministic data-minimization layers before any payload reaches the Langfuse SDK:
  1. **Structural chunk-body omission (`FR-008`)**: `PromptBuilder.assemble()` produces two user-prompt strings from the exact same template: `user_message` (sent to LiteLLM with sanitized chunk text) and `redacted_user_message` (held directly on `AssembledPrompt` in `QueryOrchestrator` for AI tracing, where every `<evidence doc_id="..." chunk_id="...">` block replaces chunk body text with `[CHUNK_TEXT_OMITTED]`). Furthermore, `RetrievedChunkTraceItem` has no `text` attribute (`extra="forbid"`).
  2. **Deterministic + configurable redaction (`FR-007`)**: A dedicated `AITraceRedactor` scrubs `query_text`, `rewrite_artifact`, `assembled_system_prompt`, `assembled_user_prompt`, and `response_answer` prior to export, applying:
     - Default secret patterns: `Authorization` / `Bearer` tokens, `Basic`/`Digest` auth, URL query keys (`api_key=`, `key=`), `x-api-key`, and key-value `password`/`secret`/`token`/`api_key` assignments.
     - Default direct PII pattern: email addresses (`[REDACTED_EMAIL]`).
     - Optional custom regex patterns loaded from `AI_TRACE_REDACTION_PATTERNS` (JSON array or newline/semicolon-delimited regex strings validated at startup).
     - Defense-in-depth `mask_otel_spans` hook on the `Langfuse` client applying the same redactor across all exported span attributes, with `LANGFUSE_DEBUG=false` forced.
- **Rationale**:
  - Dual-rendering in `PromptBuilder` eliminates fragile post-hoc regex stripping of multi-line chunk text from assembled prompts—chunk text simply never enters `SemanticQueryTrace`.
  - Pre-export domain redaction makes scrubbing 100% unit-testable without a live Langfuse server, while `mask_otel_spans` provides an SDK-level safety net.
- **Alternatives considered**:
  - *Relying solely on regex post-processing to strip `<evidence>` contents from the final prompt*: Rejected because malformed or nested text could cause regex edge cases; dual rendering at assembly time is deterministic and infallible.

---

## 5. Bounded Timeouts, In-Memory Prompt Cache, and Resilience

- **Decision**:
  - Maintain a thread-safe (`threading.Lock`) in-memory TTL cache (`default 60s`, `LANGFUSE_PROMPT_CACHE_TTL_SECONDS`) keyed by `(prompt_name, stage)` inside the prompt registry adapter.
  - Enforce a hard `1.5s` fetch timeout (`LANGFUSE_PROMPT_FETCH_TIMEOUT_SECONDS`) on remote prompt fetches (configured at both the HTTP client timeout and bounded executor/socket level). On timeout, connection failure, auth error, missing label, or `PromptBuilder.validate_template()` failure, immediately return `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` (`source=PromptSource.FALLBACK`), increment `ai_observability.prompt.fallback`, and emit a scrubbed operational `WARNING` log.
  - Trace export runs asynchronously via Langfuse's background worker queue (never blocking the request thread), and FastAPI's `lifespan` `finally` block flushes/shuts down `ai_observer.flush_and_shutdown()` within a bounded `3.0s` timeout (`LANGFUSE_FLUSH_TIMEOUT_SECONDS`).
- **Rationale**:
  - Worst-case cold cache miss during a total Langfuse blackout costs at most `1.5s`, leaving `8.5s` of the `10.0s` `APISettings.timeout_budget_seconds` (ADR 0007) for Qdrant retrieval and LLM synthesis (`FR-006`, `SC-003`).
  - Thread-safe locking complies with `.agents/rules/adapter-integration-standards.md` (§3) under `asyncio.to_thread` concurrent query execution.
- **Alternatives considered**:
  - *Synchronous trace HTTP POST per query*: Rejected because network jitter on trace ingestion would add tail latency to user queries.

---

## 6. Local Docker Compose Architecture, Port Allocation, Headless Init & CLI Matrix

- **Decision**:
  - **Compose profile**: Add the 6 Langfuse services (`langfuse-web`, `langfuse-worker`, `langfuse-postgres`, `langfuse-clickhouse`, `langfuse-redis`, `langfuse-minio`) under `profiles: ["ai-observability"]` in `docker/docker-compose.yml`.
  - **Host port allocation**: Map `langfuse-web` to **`3001:3000`** (`NEXTAUTH_URL=http://localhost:3001`), keeping internal container communication on `http://langfuse-web:3000`. Backing stores (`langfuse-postgres`, `langfuse-clickhouse`, `langfuse-redis`, `langfuse-minio`) and `langfuse-worker` stay internal-only on the Compose network with zero exposed host ports.
  - **Resource envelope**: Explicit `mem_limit` on all 6 services totaling `5.25 GB` (`langfuse-clickhouse: 2g` with low-memory ClickHouse config override, `langfuse-web: 1g`, `langfuse-worker: 1g`, `langfuse-postgres: 512m`, `langfuse-minio: 512m`, `langfuse-redis: 256m`).
  - **Log & telemetry isolation (`FR-010`, Note 08 §2)**: Keep `docker/observability/alloy/config.alloy` allow-list strictly `^(qdrant|keycloak)$` (do **not** add `langfuse-*`), set `LANGFUSE_LOG_LEVEL=warn`, `LANGFUSE_LOG_FORMAT=json`, `TELEMETRY_ENABLED=false`, and omit `OTEL_EXPORTER_OTLP_ENDPOINT` on Langfuse containers.
  - **Automated bootstrap (`FR-012`)**: Configure official `LANGFUSE_INIT_*` variables (`ORG_ID`, `ORG_NAME`, `PROJECT_ID`, `PROJECT_NAME`, `PROJECT_PUBLIC_KEY`, `PROJECT_SECRET_KEY`, `USER_EMAIL`, `USER_NAME`, `USER_PASSWORD`) on `langfuse-web` sourced from `.env`, plus an idempotent `scripts/seed_langfuse_prompts.py` step invoked by `scripts/up.sh` when `ai-observability` is active to ensure the baseline `rag-synthesis` prompt exists with `staging` and `production` labels.
  - **`scripts/up.sh` 4-mode CLI matrix (`FR-013`)**:
    - Default (no mode flag): `--profile observability`, `LANGFUSE_ENABLED=false`
    - `--core-only`: no profiles, `OTEL_EXPORTER_OTLP_ENDPOINT=""`, `LANGFUSE_ENABLED=false`
    - `--ai-observability`: `--profile ai-observability`, `OTEL_EXPORTER_OTLP_ENDPOINT=""`, `LANGFUSE_ENABLED=true`
    - `--all`: `--profile observability --profile ai-observability`, `LANGFUSE_ENABLED=true`
    - All 4 modes combine cleanly with `--ingest`; passing >1 mode flag exits with status `1` and usage error.
- **Rationale**:
  - Mapping `langfuse-web` to `3001:3000` prevents a fatal port `3000` collision with `grafana` (`3000:3000`) when running `scripts/up.sh --all`.
  - Keeping backing stores unexposed on the host follows container least-privilege best practices and avoids collisions with local developer Postgres (`5432`), Redis (`6379`), or Prometheus/MinIO (`9000`/`9090`) instances.
  - Controlling `LANGFUSE_ENABLED` explicitly per startup mode ensures zero background connection retries when running default or `--core-only` modes.
- **Alternatives considered**:
  - *Reusing a shared Postgres across Keycloak and Langfuse*: Rejected because Keycloak currently uses its embedded local dev store and coupling identity-provider persistence with AI observability persistence breaks profile independence (`--core-only` vs `ai-observability`).
