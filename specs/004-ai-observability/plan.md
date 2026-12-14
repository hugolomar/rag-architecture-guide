# Implementation Plan: AI Observability and Prompt Governance

**Branch**: `004-ai-observability` | **Date**: 2026-12-11 | **Spec**: [specs/004-ai-observability/spec.md](spec.md)

**Input**: Feature specification from `/specs/004-ai-observability/spec.md`

## Summary

This feature implements **AI Observability and Prompt Governance** for the Governed RAG runtime, fulfilling [ADR 0013](../../docs/adr/0013-ai-observability-and-prompt-governance.md), [Note 08 (§2)](../../docs/notes/08-security-considerations.md), and Constitution Articles 1–14 while preserving 100% compatibility with existing retrieval, HTTP, evaluation, and operational telemetry contracts.

Concretely, the plan:
1. **Introduces clean hexagonal AI observability & prompt governance boundaries**: defines two dedicated one-port-per-file, ABC-only nominal contracts (`src/domain/ports/prompt_registry.py` for `PromptRegistryPort`; `src/domain/ports/ai_observability.py` for `AIObservabilityPort`) backed by dedicated Pydantic v2 model modules (`src/domain/prompts.py`, `src/domain/ai_traces.py`, and synthesis invocation models in `src/domain/queries.py`), keeping `src/domain/enums.py` untouched for core business catalogs, preserving strict inward `ports/ → domain models` dependency direction across all 7 ports, wiring both ports directly into `QueryOrchestrator`, and enforcing bidirectional hexagonal isolation (`orchestration-isolation` + `adapters-isolation`) via `.importlinter` and `tests/contract/test_architecture_contracts.py` with zero `langfuse` imports in `src/domain/` or `src/orchestration/`.
2. **Makes `LiteLLMGenerationAdapter` a pure model-gateway transport**: moves `<evidence>` boundary assembly, control-char/delimiter sanitization, placeholder validation (`{{query}}`, `{{evidence}}`), dual trace-safe prompt rendering (`[CHUNK_TEXT_OMITTED]`), and deterministic post-generation citation verification (`verify_citations` / `finalize_grounded_synthesis`) out of `LiteLLMGenerationAdapter` into `src/domain/governance.py` (organized into three chronological sections: pre-synthesis evidence/behavior, prompt isolation/assembly, and post-synthesis citation verification) and `QueryOrchestrator`. `GenerationPort.generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult` becomes a pure vendor-agnostic gateway seam while `GenerationResult(answer, behavior, citations)` remains 100% untouched (zero diagnostic smuggling).
3. **Implements resilient Langfuse v5 adapters, pre-export redaction, and cross-plane OTel isolation**: implements `LangfusePromptRegistryAdapter` (`60s` thread-safe TTL cache, `1.5s` fetch timeout, `staging`/`production` label resolution, deterministic local fallback), `LangfuseAIObservabilityAdapter` (isolated OpenTelemetry `TracerProvider` preventing cross-plane span leaks into Alloy/Tempo, explicit `trace_id` correlation, `3.0s` shutdown flush), `AITraceRedactor` (scrubbing Bearer/auth headers, API keys, passwords, emails, and custom regexes; zero chunk text), plus `LocalFallbackPromptRegistryAdapter` and `NoOpAIObservabilityAdapter`, and emits non-sensitive client health metrics/logs via `TelemetryManager` injected at the adapter layer.
4. **Deploys self-hosted Langfuse v4 under a dedicated `ai-observability` Docker Compose profile**: adds pinned, memory-bounded, health-checked containers (`langfuse-web` on `3001:3000` to coexist with Grafana on `3000:3000`, `langfuse-worker`, `langfuse-postgres`, `langfuse-clickhouse`, `langfuse-redis`, `langfuse-minio`) excluded from Alloy's Loki log scraper, with automated `LANGFUSE_INIT_*` bootstrap, idempotent prompt seeding (`scripts/seed_langfuse_prompts.py`), and a 4-mode `scripts/up.sh` CLI (`default`, `--core-only`, `--ai-observability`, `--all`).

---

## Technical Context

**Language/Version**: Python 3.14 (pinned in `.python-version` per Article 1).

**Primary Dependencies**:
- Existing runtime: `fastapi>=0.115`, `litellm>=1.50`, `opentelemetry-api>=1.28`, `opentelemetry-sdk>=1.28`, `opentelemetry-exporter-otlp-proto-grpc>=1.28`, `pydantic>=2.0`, `pydantic-settings>=2.0`, `qdrant-client>=1.12`
- Added runtime dependency in `pyproject.toml`: `langfuse>=5.0,<6.0` (OpenTelemetry-native, Pydantic v2, Python 3.14 compatible; locked via `uv lock`)
- Pinned `ai-observability` container images: `langfuse/langfuse:4.97.0`, `langfuse/langfuse-worker:4.97.0`, `postgres:16.6-alpine`, `clickhouse/clickhouse-server:24.8-alpine`, `redis:7.4-alpine`, `minio/minio:RELEASE.2024-11-07T00-52-20Z`

**Storage**:
- Named Docker volumes under `ai-observability` profile: `langfuse_postgres_data` (prompts, projects, API keys), `langfuse_clickhouse_data` (semantic traces & generations), `langfuse_redis_data` (queue/cache), `langfuse_minio_data` (S3 event payloads).

**Testing & Standards Compliance**:
- Python & Typing: `.agents/rules/python-code-standards.md` (`ruff`, `mypy --strict`, PEP 257 Google-style docstrings)
- Domain Contracts: `.agents/rules/domain-modeling-contracts.md` (`ConfigDict(extra="forbid", frozen=True)`, closed `StrEnum` catalogs, `DocId`/`ChunkId` regexes, `abc.ABC` nominal ports)
- Adapter Isolation: `.agents/rules/adapter-integration-standards.md` (lifespan singletons, `threading.Lock` around prompt TTL cache, scrubbed transport exceptions, isolated `TracerProvider`)
- Telemetry & Lifecycle: `.agents/rules/telemetry-and-observability.md` (stdout JSON logs, `trace_id`/`request_id` correlation, credential/body-text exclusion, `lifespan` `try...finally` bounded flush)
- Container Packaging: `.agents/rules/container-packaging-standards.md` (multi-stage runtime images without build tools, healthchecks on all 6 long-running `ai-observability` containers)
- Testing Pyramid: `.agents/rules/testing-standards.md` (test-first `unit`, `contract`, and `integration` tiers + live stack quickstart verification)

**Target Platform**: Linux containers orchestrated via Docker Compose v2 (`docker/docker-compose.yml` + `scripts/up.sh`).

**Project Type**: Distributed container runtime & batch data pipeline with hexagonal Python core and dual-plane (operational + AI-semantic) observability infrastructure-as-code.

**Performance Goals**:
- Warm prompt resolution from thread-safe in-memory TTL cache (`60s` default) adds `<0.5 ms` overhead.
- Cold prompt fetch is strictly bounded to `<= 1.5s` (`LANGFUSE_PROMPT_FETCH_TIMEOUT_SECONDS`), preserving `>= 8.5s` of the `10.0s` `POST /query` timeout budget (ADR 0007) even during total Langfuse outages.
- Semantic trace recording is asynchronous/background-queued (`<2 ms` request-thread overhead) and searchable in Langfuse within `15 seconds` (`SC-001`), with graceful shutdown flush bounded to `<= 3.0s` (`LANGFUSE_FLUSH_TIMEOUT_SECONDS`).

**Constraints**:
- Zero retrieved chunk body text (denied or authorized) in AI traces (`<evidence>` blocks carry `[CHUNK_TEXT_OMITTED]`; `RetrievedChunkTraceItem` has no `text` field).
- Zero secrets, raw `Authorization` headers, API keys, embedded passwords, or unredacted email addresses in AI traces (`FR-007`).
- Zero user query text, prompt templates, LLM answers, or `langfuse-*` container stdout logs in Alloy / Loki / Tempo / Prometheus (`FR-009`, `FR-010`).
- Zero `langfuse` SDK imports in `src/domain/`, `src/orchestration/`, or `src/api/routes/`; `RetrievalPort`, `GenerationPort`, `GenerationResult`, and `contracts/openapi.yaml` remain completely vendor-agnostic (`FR-002`, amended ADR 0013 §4).

**Scale/Scope**: Single-host Docker Compose deployment adding `6` opt-in `ai-observability` containers (`5.25 GB` combined `mem_limit` ceiling, mapped to `localhost:3001` so `--all` runs cleanly alongside Grafana on `localhost:3000`).

---

## Constitution Check

*GATE: Evaluated before Phase 0 research and re-verified after Phase 1 design (`data-model.md`, `contracts/`, `quickstart.md`). All gates PASS with zero violations.*

| Article / Principle | Status | Compliance Details in this Plan |
| :--- | :---: | :--- |
| **Article 1 (Python baseline and strict typing)** | **PASS** | Python 3.14 preserved; Langfuse SDK v5 selected specifically for Python 3.14 + Pydantic v2 compatibility; all new domain/adapter/test modules pass `mypy --strict`. |
| **Article 2 (Hexagonal Architecture & Composition Roots)** | **PASS** | `src/domain/` and `src/orchestration/` depend exclusively on abstract domain ports (`TokenValidatorPort`, `RetrievalPort`, `PromptRegistryPort` in `ports/prompt_registry.py`, `GenerationPort`, `AIObservabilityPort` in `ports/ai_observability.py`), all ABC-only and importing strictly inward from `src/domain/*.py`. Concrete Langfuse/fallback/no-op adapters live in `src/adapters/ai_observability/` and are wired solely in `src/api/dependencies.py` and `src/api/main.py`; `.importlinter` enforces isolation in both directions (`orchestration-isolation` and `adapters-isolation`). |
| **Article 3 (Behavioral Ports & Nominal Subtyping)** | **PASS** | `PromptRegistryPort`, `AIObservabilityPort`, and `GenerationPort` inherit from `abc.ABC` with `@abstractmethod`; all concrete adapters inherit nominally (`typing.Protocol` is not used); `LiteLLMGenerationAdapter` has zero cross-dependency on `PromptRegistryPort`. |
| **Article 4 (Data Contracts & Boundary Validation)** | **PASS** | All new trace, prompt, and gateway synthesis models use Pydantic v2 `ConfigDict(extra="forbid", frozen=True)`, `DocId`/`ChunkId` regex constraints, and closed `StrEnum` catalogs (`PromptStage`, `PromptSource`, `ModelCompletionStatus`). |
| **Article 5 (Simplicity and proportionality)** | **PASS** | Ports are directly mandated by ADR 0013 §4; following the existing `src/domain/*.py` (models/rules) + `src/domain/ports/*.py` (ABC-only) convention eliminates adapter bloat, diagnostic round-tripping, and premature `src/application/` layer proliferation (tracked as a future refactor in Note 07 §4). |
| **Article 6 (Single dependency authority)** | **PASS** | `langfuse>=5.0,<6.0` is added exclusively in `pyproject.toml` and locked in `uv.lock`; multi-stage `Dockerfile.api` installs via `uv sync --frozen --no-dev`. |
| **Article 7 (Zero-Trust & Deterministic Trimming)** | **PASS** | Qdrant pre-inference security trimming is untouched; `PromptBuilder` enforces `<evidence>` XML isolation across all remote and fallback prompts; `GatewaySynthesisResult` prohibits `DENY_ACCESS` at the type level so authorization can never originate from the LLM. |
| **Article 8 (Secrets stay out of the tree)** | **PASS** | All Langfuse database, encryption, NextAuth, and project keys live in `.env` (`.env.example` holds clearly marked local placeholders); `AITraceRedactor` scrubs credentials, tokens, and emails prior to export. |
| **Article 9 (Evaluation governance and behavioral contract)** | **PASS** | `AssembledPrompt` carries `query` and immutable `context` so `MockGenerationAdapter` and `evals/conftest.py` (`dev_set.json` and `val_set.json`) preserve 100% behavioral parity with zero modifications to `evals/`. |
| **Article 10 (Dual written-token and semantic retrieval)** | **PASS** | Hybrid dense + sparse vectorization and Qdrant collection compatibility checks are untouched. |
| **Article 11 (Testing pyramid and test-first development)** | **PASS** | Enforces TDD across `tests/unit/` (prompt builder, citation finalization, redactor, TTL cache, fallback, gateway adapters, orchestrator trace assembly), `tests/contract/` (port inheritance, `.importlinter`, HTTP/telemetry contracts, Compose & Alloy isolation contracts), and `tests/integration/` (real HTTP/container prompt resolution, fallback, and trace ingestion). |
| **Article 12 (Executable architecture and quality gates)** | **PASS** | `.importlinter` and `test_architecture_contracts.py` enforce inward dependencies automatically; `test_docker_compose_contracts.py` enforces `APISettings` parity and pinned `ai-observability` container constraints. |
| **Article 13 (Observability baseline, lifecycle, and data hygiene)** | **PASS** | Preserves zero-leak operational OTLP telemetry (no query/prompt/chunk text in Loki/Tempo), omits chunk text even inside Langfuse traces, isolates `TracerProvider`s across planes, and flushes both `TelemetryManager` and `AIObservabilityPort` in FastAPI `lifespan` `finally`. |
| **Article 14 (Container packaging and single-command deployment)** | **PASS** | Multi-stage `Dockerfile.api` preserved; all 6 `ai-observability` services declare pinned tags, `mem_limit`, and healthchecks; `scripts/up.sh` provides single-command startup across all 4 deterministic modes. |
| **Article 15 (Supremacy)** | **PASS** | All design decisions subordinate to constitutional zero-leak, hexagonal, and test-first invariants. |
| **Article 16 (Amendment procedure, versioning, and compliance)** | **PASS** | No constitutional amendment required; ADR 0013 and Note 08 updates documenting Langfuse container log isolation and pure `GenerationPort` separation are included on this branch. |

---

## Project Structure

### Documentation (this feature)

```text
specs/004-ai-observability/
├── spec.md                                               # Clarified feature specification
├── plan.md                                               # This implementation plan
├── research.md                                           # Phase 0 technical decisions & compatibility research
├── data-model.md                                         # Phase 1 Pydantic v2 schemas, enums & state rules
├── quickstart.md                                         # Phase 1 end-to-end startup & live verification guide
├── contracts/
│   └── ai-observability-ports-and-deployment.md          # Ports, trace/prompt schemas, OTel metrics & Compose/CLI contracts
├── checklists/
│   └── requirements.md                                   # Specification quality checklist (21/21 passing)
└── tasks.md                                              # Phase 2 dependency-ordered tasks (created by /speckit-tasks)
```

### Source Code & Infrastructure Layout (repository root)

```text
pyproject.toml                                            # Add langfuse>=5.0,<6.0 (+ mypy override only if needed)
uv.lock                                                   # Deterministic lockfile updated via uv lock
.importlinter                                             # Forbid src.adapters.ai_observability and langfuse in domain/orchestration/api; add adapters-isolation (forbidding src.adapters -> orchestration/api/ingestion)
.env.example                                              # Add Langfuse server secrets, backing store creds, LANGFUSE_INIT_*, and API client settings

scripts/
├── up.sh                                                 # Support default (core+observability), --core-only, --ai-observability (core+ai), --all (everything), + --ingest
└── seed_langfuse_prompts.py                              # Idempotent baseline 'rag-synthesis' prompt seeder (staging & production labels)

src/
├── domain/
│   ├── governance.py                                     # 3 chronological governance sections: (1) pre-synthesis prioritize/resolve_behavior,
│   │                                                     # (2) prompt isolation & assembly (sanitize_prompt_text, PromptBuilder),
│   │                                                     # (3) post-synthesis citation verification (verify_citations, finalize_grounded_synthesis)
│   ├── queries.py                                        # Add ModelCompletionStatus, ModelInvocationMetadata, and GatewaySynthesisResult (GenerationResult untouched)
│   ├── prompts.py                                        # PromptStage, PromptSource, GovernedPromptTemplate, PromptAssemblyMetadata,
│   │                                                     # AssembledPrompt, DEFAULT_SYNTHESIS_PROMPT_TEMPLATE
│   ├── ai_traces.py                                      # QueryRewriteArtifact, RetrievedChunkTraceItem, AuditDecisionItem, SemanticQueryTrace
│   └── ports/
│       ├── generation.py                                 # Evolve GenerationPort(ABC).generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult
│       ├── prompt_registry.py                            # PromptRegistryPort(ABC) only (imports from src/domain/prompts.py)
│       └── ai_observability.py                           # AIObservabilityPort(ABC) only (imports from src/domain/ai_traces.py)
├── adapters/
│   ├── ai_observability/
│   │   ├── __init__.py
│   │   ├── redaction.py                                  # AITraceRedactor (Bearer/auth/API keys/passwords + emails + custom regexes)
│   │   ├── prompt_registry.py                            # LangfusePromptRegistryAdapter (60s lock-protected TTL cache, 1.5s timeout, fallback,
│   │   │                                                 # operational health metrics/warnings via TelemetryManager) + LocalFallbackPromptRegistryAdapter
│   │   └── langfuse_tracer.py                            # LangfuseAIObservabilityAdapter (isolated TracerProvider, trace_id correlation,
│   │                                                     # mask_otel_spans defense-in-depth, 3.0s bounded flush) + NoOpAIObservabilityAdapter
│   ├── generation/
│   │   ├── litellm_adapter.py                            # Pure LiteLLM gateway transport: send prompt.system_message + prompt.user_message,
│   │   │                                                 # parse structured JSON + token usage/latency into GatewaySynthesisResult (zero prompt/citation policy)
│   │   └── mock_adapter.py                               # Pure offline mock gateway implementing GenerationPort over AssembledPrompt (100% evals parity)
│   └── telemetry/
│       └── otel_emitter.py                               # Add ai_observability.prompt.latency, ai_observability.prompt.fallback,
│                                                         # ai_observability.trace.export_errors metrics & helper recorders
├── orchestration/
│   └── query_orchestrator.py                             # Coordinate PromptRegistryPort -> PromptBuilder -> GenerationPort -> finalize_grounded_synthesis
│                                                         # -> AIObservabilityPort across ground_answer, deny_access, abstain, clarify & gateway errors
└── api/
    ├── config.py                                         # Add LANGFUSE_* and AI_TRACE_REDACTION_PATTERNS settings to APISettings
    ├── dependencies.py                                   # Factory & DI wiring for PromptRegistryPort, AIObservabilityPort, pure generator, and orchestrator
    ├── main.py                                           # Initialize AI observability singletons in lifespan and call ai_observer.flush_and_shutdown() in finally
    └── routes/
        └── query.py                                      # Pass active OTel trace_id and HTTP request_id into orchestrator.execute_with_context()

docker/
├── docker-compose.yml                                    # Wire LANGFUSE_* env vars on api + add 6 ai-observability profile services (langfuse-web on 3001:3000)
└── observability/
    ├── alloy/
    │   └── config.alloy                                  # Keep allow-list ^(qdrant|keycloak)$ unchanged; update comment documenting ADR 0013 Langfuse exclusion
    └── clickhouse/
        └── low-memory.xml                                # Local ClickHouse memory/cache cap config mounted into langfuse-clickhouse (within 2g mem_limit)

tests/
├── unit/
│   ├── test_prompt_builder.py                            # Dual <evidence> rendering ([CHUNK_TEXT_OMITTED]), tag sanitization, template validation,
│   │                                                     # verify_citations & finalize_grounded_synthesis (hallucinated citation degradation to abstain)
│   ├── test_ai_trace_redactor.py                         # Secrets, Bearer, API keys, passwords, emails, and custom regex scrubbing
│   ├── test_prompt_registry_adapter.py                   # 60s TTL cache hits/expiry, thread-safety, 1.5s timeout fallback, missing label & invalid template fallback
│   ├── test_langfuse_tracer_adapter.py                   # Isolated TracerProvider (zero leak to TelemetryManager), trace_id binding, non-blocking error handling, 3s flush
│   ├── test_generation_adapter.py                        # Update LiteLLMGenerationAdapter & MockGenerationAdapter tests to pure GatewaySynthesisResult contract
│   └── test_query_orchestrator.py                        # Update StubGenerationPort & verify end-to-end PromptRegistryPort + finalize_grounded_synthesis + SemanticQueryTrace
├── contract/
│   ├── test_architecture_contracts.py                    # Register PromptRegistryPort, AIObservabilityPort & concrete adapters; assert .importlinter forbids ai_observability & langfuse
│   ├── test_query_api_http_contract.py                   # Update test GenerationPort stubs to AssembledPrompt -> GatewaySynthesisResult signature
│   ├── test_query_api_telemetry_contract.py              # Update test GenerationPort stubs & assert zero query/prompt leak into operational OTel spans/logs
│   ├── test_docker_compose_contracts.py                  # Verify ai-observability services (profiles, pinned tags, mem_limits, healthchecks, 3001:3000 port, APISettings parity)
│   └── test_observability_stack_contracts.py             # Assert config.alloy explicitly excludes langfuse-* and Langfuse containers disable internal OTel export
└── integration/
    └── test_ai_observability_integration.py              # Local HTTP server & FastAPI integration verifying end-to-end trace payload hygiene, zero Loki/OTel query leaks,
                                                          # stage switching (staging vs production), and <1.5s fallback when Langfuse endpoint drops or hangs
```

**Structure Decision**: Extends the existing single-repository hexagonal layout (`src/domain/`, `src/adapters/`, `src/orchestration/`, `src/api/`, `docker/`, `scripts/`, `tests/`). Keeping `src/domain/enums.py` untouched for core business catalogs, preserving the repository's uniform `src/domain/*.py` (models/rules: `queries.py`, `prompts.py`, `ai_traces.py`, `governance.py`) + `src/domain/ports/*.py` (ABC-only: `generation.py`, `prompt_registry.py`, `ai_observability.py`) convention with strict inward imports, enforcing bidirectional `.importlinter` isolation (`orchestration-isolation` + `adapters-isolation`), and wiring `PromptRegistryPort` + `AIObservabilityPort` directly into `QueryOrchestrator` turns `LiteLLMGenerationAdapter` into a 100% pure LLM gateway transport, preserves `GenerationResult` and `evals/` untouched, and confines all Langfuse SDK dependencies strictly to `src/adapters/ai_observability/` and `scripts/seed_langfuse_prompts.py`.
