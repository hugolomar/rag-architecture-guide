# Tasks: AI Observability and Prompt Governance (`004-ai-observability`)

**Input**: Design documents from `/specs/004-ai-observability/`  
**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/ai-observability-ports-and-deployment.md](contracts/ai-observability-ports-and-deployment.md), [quickstart.md](quickstart.md)

**Tests**: Test-First Development (TDD) is **MANDATORY** per Constitution Article 11. Within Foundational and every User Story phase, write failing unit, contract, or integration tests **before** writing the corresponding implementation code.

**Organization**: Tasks are grouped by User Story (`US1`–`US4`) so each increment is independently testable and verifiable.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: User story label (`[US1]`, `[US2]`, `[US3]`, `[US4]`) — used strictly in User Story phases
- Every task includes exact repository-relative file paths and verbatim contract/data-model constraints

---

## Phase 1: Setup (Shared Infrastructure & Dependencies)

**Purpose**: Lock runtime dependencies, extend bidirectional static import-graph boundaries, and declare local configuration placeholders.

- [x] T001 Add `langfuse>=5.0,<6.0` to runtime dependencies in `pyproject.toml` (adding a `mypy` override only if required by `mypy --strict` on Python 3.14) and regenerate deterministic `uv.lock` via `uv lock`
- [x] T002 [P] Create empty package `src/adapters/ai_observability/__init__.py` and update `.importlinter` to forbid `langfuse` in `domain-isolation`, forbid both `src.adapters.ai_observability` and `langfuse` in `orchestration-isolation` and `api-boundary-isolation`, and add the bidirectional `adapters-isolation` contract forbidding `src.adapters` from importing `src.orchestration`, `src.api`, or `src.ingestion`
- [x] T003 [P] Add Langfuse self-hosted server secrets (`LANGFUSE_NEXTAUTH_SECRET`, `LANGFUSE_SALT`, `LANGFUSE_ENCRYPTION_KEY` as a 64-character hex placeholder with `openssl rand -hex 32` comment, `LANGFUSE_POSTGRES_USER/PASSWORD/DB`, `LANGFUSE_CLICKHOUSE_USER/PASSWORD/DB`, `LANGFUSE_REDIS_PASSWORD`, `LANGFUSE_MINIO_ROOT_USER/PASSWORD`), headless bootstrap keys (`LANGFUSE_INIT_ORG_ID/NAME`, `LANGFUSE_INIT_PROJECT_ID/NAME`, `LANGFUSE_INIT_USER_EMAIL/NAME/PASSWORD`, `LANGFUSE_PUBLIC_KEY` prefixed `pk-lf-`, `LANGFUSE_SECRET_KEY` prefixed `sk-lf-`), and API client settings (`LANGFUSE_ENABLED`, `LANGFUSE_HOST`, `LANGFUSE_PROMPT_NAME`, `LANGFUSE_PROMPT_STAGE`, `LANGFUSE_PROMPT_FETCH_TIMEOUT_SECONDS`, `LANGFUSE_PROMPT_CACHE_TTL_SECONDS`, `LANGFUSE_FLUSH_TIMEOUT_SECONDS`, `AI_TRACE_REDACTION_PATTERNS`) with safe placeholder values to `.env.example`

---

## Phase 2: Foundational (Pure Domain Models, Governance Assembly/Citations & Nominal ABC Ports)

**Purpose**: Establish strict Pydantic v2 domain models (`queries.py`, `prompts.py`, `ai_traces.py`), pure governance logic (`governance.py`), one-port-per-file `abc.ABC` contracts (`ports/prompt_registry.py`, `ports/generation.py`, `ports/ai_observability.py`), and `APISettings` fields that all user stories depend on, keeping `src/domain/enums.py` and `GenerationResult` untouched.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete and all foundational tests pass.

### Foundational Tests (Write FIRST — ensure they FAIL before implementation)

- [x] T004 [P] Write unit tests for `PromptStage`, `PromptSource`, `GovernedPromptTemplate` (`{{query}}` and `{{evidence}}` placeholder validation, `extra="forbid"`, `frozen=True`), `AssembledPrompt` (carrying `query`, immutable `tuple[RetrievedChunk, ...]`, `system_message`, `user_message`, `redacted_user_message`), `PromptBuilder` (control-char/tag sanitization, dual `<evidence>` rendering with `[CHUNK_TEXT_OMITTED]` in `redacted_user_message`), `verify_citations`, and `finalize_grounded_synthesis` (hallucinated citation degradation to `ABSTAIN` returning verified `GenerationResult` + `dropped_citation_ids`) in `tests/unit/test_prompt_builder.py`
- [x] T005 [P] Write unit tests for `ModelCompletionStatus`, `ModelInvocationMetadata` (`latency_ms >= 0.0`, nullable `input_tokens`/`output_tokens`/`total_tokens >= 0`), `GatewaySynthesisResult` (prohibiting `BehaviorEnum.DENY_ACCESS` at the type level via `Literal[GROUND_ANSWER, ABSTAIN, CLARIFY]`, `extra="forbid"`, `frozen=True`), `QueryRewriteArtifact`, `RetrievedChunkTraceItem` (rejecting any `text` or extra field via `extra="forbid"`, `rank >= 1`, `DocId`/`ChunkId` regexes), `AuditDecisionItem`, `SemanticQueryTrace`, and unchanged `GenerationResult(answer, behavior, citations)` in `tests/unit/test_domain_modularization.py`
- [x] T006 [P] Update `tests/contract/test_architecture_contracts.py` to assert `PromptRegistryPort` (`src/domain/ports/prompt_registry.py`) and `AIObservabilityPort` (`src/domain/ports/ai_observability.py`) inherit from `abc.ABC` with `@abstractmethod` and to verify `.importlinter` enforces both `orchestration-isolation` (forbidding `src.adapters.ai_observability`) and `adapters-isolation`

### Foundational Implementation

- [x] T007 [P] Add `ModelCompletionStatus` (`success`, `skipped`, `timeout`, `provider_error`), `ModelInvocationMetadata` (`provider`, `model_id`, `latency_ms >= 0.0`, nullable `input_tokens`/`output_tokens`/`total_tokens >= 0`, `completion_status`), and `GatewaySynthesisResult` (`behavior: Literal[GROUND_ANSWER, ABSTAIN, CLARIFY]`, `answer`, `cited_chunk_ids`, `invocation`, `extra="forbid"`, `frozen=True`) in `src/domain/queries.py` while leaving `GenerationResult(answer, behavior, citations)` and `src/domain/enums.py` 100% untouched
- [x] T008 Implement `PromptStage` (`staging`, `production`), `PromptSource` (`remote`, `cache`, `fallback`), `GovernedPromptTemplate` (validating `{{query}}` and `{{evidence}}` in `user_template`), `PromptAssemblyMetadata` (`name`, `version >= 1 | None`, `stage`, `source`, `fallback_reason`, `evidence_chunk_count >= 0`), `AssembledPrompt` (`metadata`, `query`, `context: tuple[RetrievedChunk, ...]`, `system_message`, `user_message`, `redacted_user_message`), and `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` in `src/domain/prompts.py` (depends on T007)
- [x] T009 Extend `src/domain/governance.py` into three chronological sections — (1) pre-synthesis `prioritize_current_evidence`/`resolve_behavior`, (2) prompt isolation & assembly (`sanitize_prompt_text`, `PromptBuilder.validate_template`, `PromptBuilder.assemble` emitting dual `user_message` and `[CHUNK_TEXT_OMITTED]` `redacted_user_message`), and (3) post-synthesis citation verification (`verify_citations`, `finalize_grounded_synthesis`) — importing only `enums.py`, `queries.py`, and `prompts.py` (depends on T008)
- [x] T010 Implement `QueryRewriteArtifact`, `RetrievedChunkTraceItem` (strictly omitting `text`, `extra="forbid"`, `frozen=True`, `rank >= 1`), `AuditDecisionItem`, and `SemanticQueryTrace` in `src/domain/ai_traces.py` and re-export new domain types in `src/domain/__init__.py` (depends on T007, T008)
- [x] T011 Define one-port-per-file ABC-only contracts: `PromptRegistryPort(ABC)` in `src/domain/ports/prompt_registry.py`, `AIObservabilityPort(ABC)` in `src/domain/ports/ai_observability.py`, and evolve `GenerationPort(ABC).generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult` in `src/domain/ports/generation.py` (depends on T008, T010)
- [x] T012 [P] Add validated `APISettings` fields (`langfuse_enabled=False`, `langfuse_host=""`, `langfuse_public_key=""`, `langfuse_secret_key=SecretStr("")`, `langfuse_prompt_name="rag-synthesis"`, `langfuse_prompt_stage=PromptStage.PRODUCTION`, `langfuse_prompt_fetch_timeout_seconds=1.5` bounded `ge=0.1, le=5.0`, `langfuse_prompt_cache_ttl_seconds=60` bounded `ge=0`, `langfuse_flush_timeout_seconds=3.0` bounded `ge=0.1, le=10.0`, `ai_trace_redaction_patterns=""`) in `src/api/config.py` (depends on T008)

**Checkpoint**: Foundation ready — `uv run lint-imports` and `pytest tests/unit/test_prompt_builder.py tests/unit/test_domain_modularization.py tests/contract/test_architecture_contracts.py` pass; user story implementation can proceed.

---

## Phase 3: User Story 1 - End-to-End Semantic AI Tracing per Query (Priority: P1) 🎯 MVP

**Goal**: Record one correlated `SemanticQueryTrace` per authenticated query execution across all governed behaviors (`ground_answer`, `deny_access`, `abstain`, `clarify`, and generation timeout/provider failures) behind `AIObservabilityPort`, with an isolated Langfuse `TracerProvider`, pure `GenerationPort` gateway adapters, and safe `NoOpAIObservabilityAdapter`.

**Independent Test**: Submit authenticated queries covering `ground_answer`, `deny_access`, `abstain`, `clarify`, and disabled/unreachable backend states; verify every query emits a single trace correlated by `trace_id` and `request_id` with zero vendor SDK imports in orchestration and 100% parity across existing HTTP and evaluation contracts.

### Tests for User Story 1 (Write FIRST — ensure they FAIL before implementation)

- [x] T013 [P] [US1] Write unit tests for `LangfuseAIObservabilityAdapter` and `NoOpAIObservabilityAdapter` verifying isolated `TracerProvider` creation (zero spans leaked into `TelemetryManager.tracer_provider`), explicit constructor injection (`host`, `public_key`, `secret_key` without reading or mutating `os.environ`), explicit 32-hex `trace_id` correlation, root `rag.query` + child `rag.retrieval` + conditional `rag.generation` mapping, non-blocking exception swallowing, and `3.0s` bounded `flush_and_shutdown()` in `tests/unit/test_langfuse_tracer_adapter.py`
- [x] T014 [P] [US1] Update `tests/unit/test_query_orchestrator.py` (adapting `StubGenerationPort` to `AssembledPrompt -> GatewaySynthesisResult`) to assert `QueryOrchestrator` coordinates `PromptBuilder` → `GenerationPort` → `finalize_grounded_synthesis` and emits `SemanticQueryTrace` via injected `AIObservabilityPort` for `ground_answer`, `deny_access`, pre-synthesis `abstain`, `clarify`, `TimeoutError`, and `GenerationProviderError`, while remaining 100% backward-compatible when `ai_observer=None`
- [x] T015 [P] [US1] Update `tests/contract/test_architecture_contracts.py` to assert `LangfuseAIObservabilityAdapter` and `NoOpAIObservabilityAdapter` nominally inherit from `AIObservabilityPort`, and update existing `GenerationPort` test stubs in `tests/contract/test_query_api_http_contract.py` and `tests/contract/test_query_api_telemetry_contract.py` to the pure `generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult` contract

### Implementation for User Story 1

- [x] T016 [US1] Implement `LangfuseAIObservabilityAdapter(AIObservabilityPort)` (instantiating `Langfuse(host=..., public_key=..., secret_key=..., tracer_provider=TracerProvider(), debug=False)` explicitly without mutating `os.environ`, binding explicit `trace_context={"trace_id": trace_id}`, mapping `rag.query`/`rag.retrieval`/`rag.generation`, swallowing transport/SDK errors non-blockingly, and enforcing `3.0s` bounded `flush_and_shutdown()`) plus `NoOpAIObservabilityAdapter(AIObservabilityPort)` in `src/adapters/ai_observability/langfuse_tracer.py`
- [x] T017 [US1] Refactor `MockGenerationAdapter` in `src/adapters/generation/mock_adapter.py` to implement pure `GenerationPort.generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult` (reading `prompt.query` and `prompt.context`, populating `ModelInvocationMetadata(provider="mock", model_id="mock", completion_status=SUCCESS)`, preserving 100% `evals/` parity)
- [x] T018 [US1] Update `QueryOrchestrator` in `src/orchestration/query_orchestrator.py` to accept optional `ai_observer: AIObservabilityPort | None = None`, accept optional `trace_id: str = ""` and `request_id: str = ""` on `execute_with_context()`, assemble `AssembledPrompt` via `PromptBuilder.assemble(DEFAULT_SYNTHESIS_PROMPT_TEMPLATE, query, evidence)`, invoke `GenerationPort.generate(prompt, user_id)`, run `finalize_grounded_synthesis(raw_result, evidence)` to emit verified `GenerationResult`, build `SemanticQueryTrace` (including `RetrievedChunkTraceItem`, `AuditDecisionItem`, `prompt_metadata`, `redacted_user_message`, and `ModelCompletionStatus.SKIPPED`/`TIMEOUT`/`PROVIDER_ERROR`), and call `ai_observer.record_query_trace(...)` non-blockingly (depends on T017)
- [x] T019 [US1] Propagate active OTel `trace_id` and HTTP `request_id` from `execute_query` into `orchestrator.execute_with_context(...)` in `src/api/routes/query.py` (depends on T018)
- [x] T020 [US1] Add `build_ai_observer(settings)` and `get_ai_observer` DI wiring in `src/api/dependencies.py`, wire `ai_observer` into `QueryOrchestrator`, and initialize + tear down `ai_observer.flush_and_shutdown()` inside the `lifespan` `try...finally` block in `src/api/main.py` (depends on T016, T018)

**Checkpoint**: User Story 1 is independently functional and verifiable (MVP) — every authenticated query produces a correlated `SemanticQueryTrace` via `AIObservabilityPort` with safe no-op/degraded behavior.

---

## Phase 4: User Story 2 - Governed Prompt Versioning, Environment Rollback, and Local Fallback (Priority: P1)

**Goal**: Complete the pure transport refactor of `LiteLLMGenerationAdapter` (zero prompt/citation policy), resolve `staging`/`production` versioned prompts inside `QueryOrchestrator` via `PromptRegistryPort` with a thread-safe `60s` TTL cache and `1.5s` fetch timeout, and fall back deterministically to `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` on any outage, missing label, or malformed template.

**Independent Test**: Verify `staging` vs `production` prompt resolution, TTL cache hits/expiry and post-TTL version rollback, `<1.5s` timeout fallback, malformed-template rejection, and pure `LiteLLMGenerationAdapter` token/latency/structured-JSON parsing without requiring a live LLM call.

### Tests for User Story 2 (Write FIRST — ensure they FAIL before implementation)

- [x] T021 [P] [US2] Write unit tests for `LangfusePromptRegistryAdapter` and `LocalFallbackPromptRegistryAdapter` verifying explicit constructor credentials without mutating `os.environ`, `staging`/`production` label resolution, thread-safe `60s` TTL cache hit/expiry (`source=CACHE` vs `source=REMOTE`) and automatic version rollback after TTL expiry (`SC-002`), hard `1.5s` fetch timeout fallback (`reason="timeout"`), unreachable/auth/missing-label fallback, and malformed remote template rejection (`reason="invalid_template"`) in `tests/unit/test_prompt_registry_adapter.py`
- [x] T022 [P] [US2] Update `tests/unit/test_generation_adapter.py` to test `LiteLLMGenerationAdapter` and `MockGenerationAdapter` strictly against the pure `GenerationPort.generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult` contract (verifying `prompt.system_message`/`prompt.user_message` dispatch, structured JSON parsing, `timeout`/`num_retries=0`, explicit `api_key`, zero `os.environ` mutation, and `ModelInvocationMetadata` latency + `input_tokens`/`output_tokens`/`total_tokens` extraction)
- [x] T023 [P] [US2] Update `tests/contract/test_architecture_contracts.py` to assert `LangfusePromptRegistryAdapter` and `LocalFallbackPromptRegistryAdapter` nominally inherit from `PromptRegistryPort`

### Implementation for User Story 2

- [x] T024 [US2] Implement `LangfusePromptRegistryAdapter(PromptRegistryPort)` (passing explicit `host`, `public_key`, `secret_key` without mutating `os.environ`, thread-safe `threading.Lock` in-memory TTL cache defaulting to `60s`, bounded `1.5s` fetch timeout, `PromptBuilder.validate_template()` validation, and deterministic fallback to `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE`) plus `LocalFallbackPromptRegistryAdapter(PromptRegistryPort)` in `src/adapters/ai_observability/prompt_registry.py`
- [x] T025 [US2] Refactor `LiteLLMGenerationAdapter` in `src/adapters/generation/litellm_adapter.py` into a pure model-gateway transport implementing `GenerationPort.generate(prompt: AssembledPrompt, user_id: str) -> GatewaySynthesisResult` (removing prompt assembly and citation verification logic, dispatching `prompt.system_message` and `prompt.user_message` to `litellm.completion`, parsing structured JSON payload, and capturing `ModelInvocationMetadata` latency + `prompt_tokens`/`completion_tokens`/`total_tokens`)
- [x] T026 [US2] Update `QueryOrchestrator` in `src/orchestration/query_orchestrator.py` to accept optional `prompt_registry: PromptRegistryPort | None = None`, `prompt_name: str = "rag-synthesis"`, and `prompt_stage: PromptStage = PromptStage.PRODUCTION` (resolving via `prompt_registry.resolve_prompt(...)` when provided or `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` when `None`), and add `build_prompt_registry(settings)` + DI wiring into `QueryOrchestrator` in `src/api/dependencies.py` and `src/api/main.py` (depends on T024, T025)

**Checkpoint**: User Stories 1 and 2 work together — `LiteLLMGenerationAdapter` is a 100% pure model-gateway transport, `QueryOrchestrator` resolves prompts by `staging`/`production` label with `60s` cache and `1.5s` fallback, and every trace links to the active prompt version.

---

## Phase 5: User Story 3 - Governed Data Hygiene, Redaction, and Operational Telemetry Isolation (Priority: P1)

**Goal**: Enforce pre-export secret, email, and custom-regex redaction (`AITraceRedactor`), SDK-level `mask_otel_spans` defense-in-depth, zero chunk-body leakage in AI traces, non-sensitive API-side operational metrics/spans/logs in `TelemetryManager` injected at the adapter layer, and verified exclusion of `langfuse-*` logs and query/prompt text from Alloy/Loki/Tempo.

**Independent Test**: Execute queries carrying synthetic Bearer tokens, API keys, passwords, emails, custom regex targets, and authorized/restricted chunks; verify 0% leakage in AI traces, 0% query/prompt/chunk leakage in operational OTel logs/spans/metrics, and contract verification that `config.alloy` excludes `langfuse-*`.

### Tests for User Story 3 (Write FIRST — ensure they FAIL before implementation)

- [x] T027 [P] [US3] Write unit tests for `AITraceRedactor` verifying scrubbing of `Bearer` tokens, `Basic`/`Digest` auth headers, URL `?api_key=`/`&key=`, `x-api-key`, `password`/`secret`/`token`/`api_key` pairs, email addresses (`[REDACTED_EMAIL]`), optional custom regexes from `AI_TRACE_REDACTION_PATTERNS` (`[REDACTED_CUSTOM]`), invalid custom regex fail-loud validation, and full `SemanticQueryTrace` recursive scrubbing in `tests/unit/test_ai_trace_redactor.py`
- [x] T028 [P] [US3] Extend `tests/unit/test_telemetry.py` to assert `TelemetryManager` exposes `ai_observability.prompt.latency` (`unit="ms"`), `ai_observability.prompt.fallback` (`unit="1"`), and `ai_observability.trace.export_errors` (`unit="1"`) metrics plus scrubbed non-sensitive warning logs at `stage="ai_observability.fallback"` and `stage="ai_observability.export"`
- [x] T029 [P] [US3] Extend `tests/contract/test_observability_stack_contracts.py` to assert `docker/observability/alloy/config.alloy` retains the `^(qdrant|keycloak)$` allow-list strictly excluding `langfuse-*` container stdout logs
- [x] T030 [P] [US3] Write integration tests in `tests/integration/test_ai_observability_integration.py` exercising the FastAPI `/query` pipeline end-to-end against a local mock HTTP Langfuse endpoint (and simulated hang/outage) to verify: (a) redacted AI traces with `[CHUNK_TEXT_OMITTED]` and zero secrets/emails/chunk text, (b) zero query/prompt/answer text in operational OTel logs/spans, (c) `staging` vs `production` prompt switching and post-TTL version rollback (`SC-002`), and (d) `<1.5s` timeout fallback completing well inside the `10s` API budget

### Implementation for User Story 3

- [x] T031 [US3] Implement `AITraceRedactor` (default secret/credential patterns + email regex + optional `AI_TRACE_REDACTION_PATTERNS` parser/validator, `scrub_text`, `scrub_trace`, and `build_mask_otel_spans_hook`) in `src/adapters/ai_observability/redaction.py`
- [x] T032 [US3] Wire `AITraceRedactor` into `LangfuseAIObservabilityAdapter` (`scrub_trace` pre-export + `mask_otel_spans` SDK hook) in `src/adapters/ai_observability/langfuse_tracer.py` (depends on T031)
- [x] T033 [US3] Add `ai_observability.prompt.latency`, `ai_observability.prompt.fallback`, and `ai_observability.trace.export_errors` OTel instruments and helper methods (`record_prompt_resolution`, `record_trace_export_error`) to `TelemetryManager` in `src/adapters/telemetry/otel_emitter.py`
- [x] T034 [US3] Wire `TelemetryManager` operational recorders (`record_prompt_resolution`, `record_trace_export_error`) into `LangfusePromptRegistryAdapter` (`src/adapters/ai_observability/prompt_registry.py`), `LangfuseAIObservabilityAdapter` (`src/adapters/ai_observability/langfuse_tracer.py`), and `src/api/dependencies.py` (`build_prompt_registry`, `build_ai_observer`), add the `query.prompt_resolution` child OTel span (via `self._tracer`) in `src/orchestration/query_orchestrator.py`, and update `docker/observability/alloy/config.alloy` comments documenting explicit ADR 0013 exclusion of `langfuse-*` containers (depends on T032, T033)

**Checkpoint**: User Story 3 verified — strict redaction and dual-plane data isolation hold across unit, contract, and FastAPI integration tests.

---

## Phase 6: User Story 4 - Isolated Local AI Observability Stack Profile (Priority: P2)

**Goal**: Deploy self-hosted Langfuse v4 (6 pinned, memory-bounded, health-checked containers) under a dedicated `ai-observability` Docker Compose profile (`langfuse-web` on `3001:3000`) with headless `LANGFUSE_INIT_*` bootstrap, idempotent prompt seeding (`scripts/seed_langfuse_prompts.py`), and a 4-mode `scripts/up.sh` startup CLI (`default`, `--core-only`, `--ai-observability`, `--all`).

**Independent Test**: Validate Docker Compose contracts (including Langfuse log/OTel isolation env vars), reject conflicting mode flags in `scripts/up.sh`, verify `scripts/seed_langfuse_prompts.py` idempotency and template parity, and confirm `--ai-observability` and `--all` bring all services to healthy readiness with zero manual UI setup and zero port conflicts.

### Tests for User Story 4 (Write FIRST — ensure they FAIL before implementation)

- [x] T035 [P] [US4] Extend `tests/contract/test_docker_compose_contracts.py` to assert all 6 `ai-observability` services (`langfuse-postgres`, `langfuse-clickhouse`, `langfuse-redis`, `langfuse-minio`, `langfuse-worker`, `langfuse-web`) declare `profiles: ["ai-observability"]`, pinned non-`:latest` image tags, explicit `mem_limit`, healthchecks, named volumes, `3001:3000` host port exclusively on `langfuse-web` (zero host ports on backing stores/worker), `LANGFUSE_LOG_LEVEL=warn`, `LANGFUSE_LOG_FORMAT=json`, `TELEMETRY_ENABLED=false` (and no `OTEL_EXPORTER_OTLP_ENDPOINT`) on `langfuse-web`/`langfuse-worker`, `LANGFUSE_INIT_*` env vars without hardcoded secrets, and 1:1 `api` service env-var parity with `APISettings`
- [x] T036 [P] [US4] Write unit tests for `scripts/seed_langfuse_prompts.py` (verifying idempotent creation of `rag-synthesis` v1 with `["staging", "production"]` labels, byte-for-byte parity between the seeder's baseline template and `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE` in `src/domain/prompts.py`, no-op when already seeded, and non-zero exit on unreachable server) and `scripts/up.sh` flag-parsing conflict rejection (`--core-only --ai-observability`, `--core-only --all`, `--ai-observability --all`) in `tests/unit/test_ai_observability_bootstrap.py`

### Implementation for User Story 4

- [x] T037 [P] [US4] Create local ClickHouse memory-capping configuration file in `docker/observability/clickhouse/low-memory.xml` (capping `max_server_memory_usage_to_ram_ratio` and mark/uncompressed cache sizes within the `2g` container `mem_limit`)
- [x] T038 [US4] Add the 6 `ai-observability` services (`langfuse-postgres:16.6-alpine` `512m`, `langfuse-clickhouse:24.8-alpine` `2g`, `langfuse-redis:7.4-alpine` `256m`, `langfuse-minio:RELEASE.2024-11-07T00-52-20Z` `512m` with `entrypoint: sh` and `command: -c "mkdir -p /data/langfuse && minio server /data --address ':9000' --console-address ':9001'"` plus `mc ready local` healthcheck, `langfuse-worker:4.97.0` `1g`, `langfuse-web:4.97.0` `1g` mapped to `3001:3000` with `NEXTAUTH_URL=http://localhost:3001`, `LANGFUSE_LOG_LEVEL=warn`, `LANGFUSE_LOG_FORMAT=json`, `TELEMETRY_ENABLED=false`, and `LANGFUSE_INIT_*` env vars), 4 named volumes (`langfuse_postgres_data`, `langfuse_clickhouse_data`, `langfuse_redis_data`, `langfuse_minio_data`), and `LANGFUSE_*` / `AI_TRACE_REDACTION_PATTERNS` env vars on `services.api` in `docker/docker-compose.yml` (depends on T037)
- [x] T039 [P] [US4] Implement idempotent prompt seeder `scripts/seed_langfuse_prompts.py` using pure Python stdlib (`urllib.request` with HTTP Basic Auth against `GET`/`POST /api/public/v2/prompts` on `http://localhost:3001` and `sys.stdout.write`/`sys.stderr.write` with zero `print()` calls per Ruff `T20`, mirroring `scripts/seed_keycloak_users.py`) to seed `rag-synthesis` (`type="chat"`, labels `["staging", "production"]`) when absent without overwriting existing user revisions
- [x] T040 [US4] Update `scripts/up.sh` to support the 4 mutually exclusive startup modes (`default` = core + `observability`, `--core-only` = core only, `--ai-observability` = core + `ai-observability` with `OTEL_EXPORTER_OTLP_ENDPOINT=""`, `--all` = core + `observability` + `ai-observability`), all composable with `--ingest`, rejecting conflicting mode flags with exit code `1`, validating required `.env` variables per active mode (including 64-hex `LANGFUSE_ENCRYPTION_KEY` and `pk-lf-`/`sk-lf-` key prefixes when `ai-observability` is active), exporting `LANGFUSE_ENABLED`, and invoking `scripts/seed_langfuse_prompts.py` whenever `ai-observability` is active (depends on T038, T039)

**Checkpoint**: User Story 4 verified — `ai-observability` Compose contracts, idempotent prompt seeding, and all 4 `scripts/up.sh` modes pass validation.

---

## Phase 7: Polish, Documentation & Full Quality Gate Verification

**Purpose**: Synchronize repository documentation and run the complete automated quality gate and quickstart validation.

- [x] T041 [P] Update `README.md` to reflect ADR 0013 (`004-ai-observability`) milestone completion and document the 4 `scripts/up.sh` startup modes (`default`, `--core-only`, `--ai-observability`, `--all`) and Langfuse UI (`http://localhost:3001`)
- [x] T042 Run full repository quality gate `bash scripts/check.sh` (`ruff check`, `ruff format --check`, `mypy --strict`, `lint-imports`, `pytest -m "unit or contract"`) plus `pytest tests/integration/test_ai_observability_integration.py` and fix any typing, lint, docstring, or boundary issues
- [x] T043 Validate end-to-end live scenarios from `specs/004-ai-observability/quickstart.md` (startup mode matrix, correlated trace in Langfuse with redacted query/email and `[CHUNK_TEXT_OMITTED]`, zero query/prompt/Langfuse logs in Loki/Tempo, prompt stage rollback, and `langfuse-web` outage fallback)

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup)**: No dependencies — start immediately (`T001` → `T002`/`T003` in parallel).
- **Phase 2 (Foundational)**: Depends on Phase 1 — **BLOCKS all User Stories (`US1`–`US4`)**.
- **Phase 3 (US1 — Semantic AI Tracing, P1)**: Depends on Phase 2.
- **Phase 4 (US2 — Prompt Governance & Pure Gateway Refactor, P1)**: Depends on Phase 2 and Phase 3 (`T018` for `QueryOrchestrator` base wiring; `T024`/`T025` can run in parallel with `US1` adapter work if staffed).
- **Phase 5 (US3 — Redaction & Cross-Plane Isolation, P1)**: Depends on US1 (`T016`) and US2 (`T024`, `T026`) to wire `AITraceRedactor` and `TelemetryManager` recorders into both adapters.
- **Phase 6 (US4 — Local Docker Compose & CLI, P2)**: Depends on Phase 2 (`T008` for `DEFAULT_SYNTHESIS_PROMPT_TEMPLATE`, `T012` for `APISettings` parity); independent of US3 unit/integration code except final end-to-end live smoke (`T043`).
- **Phase 7 (Polish & Verification)**: Depends on Phases 3–6 completion.

### Parallel Opportunities

```bash
# Phase 1 parallelizable tasks (after or alongside T001):
T002 (.importlinter + __init__.py) || T003 (.env.example)

# Phase 2 TDD test authoring in parallel:
T004 (test_prompt_builder.py) || T005 (test_domain_modularization.py) || T006 (test_architecture_contracts.py)

# Phase 3 (US1) TDD test authoring in parallel:
T013 (test_langfuse_tracer_adapter.py) || T014 (test_query_orchestrator.py) || T015 (contract stub & port updates)

# Phase 4 (US2) TDD test authoring in parallel:
T021 (test_prompt_registry_adapter.py) || T022 (test_generation_adapter.py) || T023 (test_architecture_contracts.py)

# Phase 5 (US3) TDD test authoring in parallel:
T027 (test_ai_trace_redactor.py) || T028 (test_telemetry.py) || T029 (test_observability_stack_contracts.py) || T030 (test_ai_observability_integration.py)

# Phase 6 (US4) tests & static config in parallel:
T035 (test_docker_compose_contracts.py) || T036 (test_ai_observability_bootstrap.py) || T037 (clickhouse/low-memory.xml) || T039 (seed_langfuse_prompts.py)
```

---

## Implementation Strategy

### MVP First (Phase 1 + Phase 2 + Phase 3 / US1)
1. Complete **Phase 1 (Setup)** and **Phase 2 (Foundational)** to lock `langfuse>=5.0,<6.0`, bidirectional `.importlinter` rules, strict Pydantic v2 models (`queries.py`, `prompts.py`, `ai_traces.py`), `governance.py`, and one-port-per-file `abc.ABC` ports (`prompt_registry.py`, `generation.py`, `ai_observability.py`).
2. Complete **Phase 3 (US1)** to deliver end-to-end correlated semantic tracing behind `AIObservabilityPort` with isolated `TracerProvider`, pure `MockGenerationAdapter`, and safe no-op fallback.
3. **Validate MVP checkpoint**: run `uv run lint-imports` and `pytest tests/unit/test_prompt_builder.py tests/unit/test_domain_modularization.py tests/unit/test_langfuse_tracer_adapter.py tests/unit/test_query_orchestrator.py tests/contract/` (full `tests/unit/test_generation_adapter.py` goes green upon completing `T022`/`T025` in Phase 4).

### Incremental Delivery
1. **Add US2 (Phase 4)**: Complete pure transport refactor of `LiteLLMGenerationAdapter`, wire `PromptRegistryPort` into `QueryOrchestrator`, enable `staging`/`production` versioned prompts with `60s` cache and `1.5s` fallback.
2. **Add US3 (Phase 5)**: Layer `AITraceRedactor`, `mask_otel_spans`, operational health metrics in `TelemetryManager`, `query.prompt_resolution` span, and dual-plane zero-leak integration tests.
3. **Add US4 (Phase 6)**: Add the 6-container `ai-observability` Compose profile (`localhost:3001`), headless init, `seed_langfuse_prompts.py`, and 4-mode `scripts/up.sh`.
4. **Finalize (Phase 7)**: Update `README.md`, pass `bash scripts/check.sh`, and run live `quickstart.md` verification.
