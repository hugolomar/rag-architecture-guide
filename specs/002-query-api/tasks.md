# Tasks: Governed Query API and RAG Runtime

**Input**: Design documents from `specs/002-query-api/` (`spec.md`, `plan.md`, `data-model.md`, `research.md`, `contracts/openapi.yaml`)  
**Prerequisites**: Constitution Articles 1-16, ADRs 0003-0017, `.agents/rules/`  
**Tests**: Mandatory TDD discipline per Constitution Article 11 and `.agents/rules/testing-standards.md`. Every functional component has an explicit test task that fails first.

## Format: `[ID] [P?] [Story] Description`
- **[P]**: Can run in parallel (different files, no blocking dependencies)
- **[Story]**: Mapped to spec user story (Foundational, US1, US2, US3, US4, Eval, Polish)
- All descriptions reference exact file paths.

---

## Phase 1: Environment Setup & Dependencies

**Purpose**: Initialize project dependencies and lock file for the Runtime Plane.

- [x] T001 Add runtime dependencies (`fastapi>=0.115`, `uvicorn[standard]>=0.32`, `pyjwt[crypto]>=2.9`, `litellm>=1.50`) and test dependency (`httpx>=0.28`) to `pyproject.toml` and regenerate `uv.lock`.
- [x] T002 [P] Verify local ONNX embeddings cache and run `bash scripts/warmup_models.sh` to ensure offline models are primed.

**Checkpoint**: `uv sync` succeeds and offline environment is locked.

---

## Phase 2: Foundational — Domain Modularization & Abstract Ports (ADRs 0003, 0004)

**Purpose**: Establish clean hexagonal domain architecture, modularize domain entities by bounded context, and define abstract ports before implementing any adapters or delivery logic.

> **CRITICAL**: User story implementations cannot begin until domain ports and entities are established.

- [x] T003 [P] [Foundational] Write unit tests in `tests/unit/test_domain_modularization.py` verifying `src/domain/documents.py`, `src/domain/queries.py`, and public re-exports in `src/domain/__init__.py`.
- [x] T004 [Foundational] Refactor existing document models from `src/domain/models.py` into `src/domain/documents.py` (`ManifestRecord`, `CanonicalDocument`, `GovernedChunk`, `VectorizedChunk`).
- [x] T005 [Foundational] Implement query runtime domain entities in `src/domain/queries.py` (`Citation`, `CallerContext`, `RetrievedChunk`, `GenerationResult`).
- [x] T006 [Foundational] Extend closed catalogs in `src/domain/enums.py` with `BehaviorEnum` (`ground_answer`, `deny_access`, `abstain`, `clarify`).
- [x] T007 [Foundational] Expose public domain entities via `src/domain/__init__.py` and establish backward-compatible alias in `src/domain/models.py`.
- [x] T008 [P] [Foundational] Define abstract behavioral ports inheriting from `abc.ABC` in:
  - `src/domain/ports/identity.py`: `TokenValidatorPort`
  - `src/domain/ports/retrieval.py`: `RetrievalPort`
  - `src/domain/ports/generation.py`: `GenerationPort`
- [x] T009 [P] [Foundational] Define shared vector store, embedding model, ONNX thread, and logging settings in `src/config.py` (`SharedVectorSettings`) as the single source of truth inherited by both `IngestionConfig` and `APISettings`.
- [x] T010 [P] [Foundational] Expand architectural boundary contracts in `.importlinter` to isolate `src.orchestration`, `src.api.routes`/`src.api.schemas`, and forbid `src.config` imports from `src.domain` and `src.orchestration`.

**Verification**:
```bash
uv run pytest tests/unit/test_domain_modularization.py tests/unit/test_domain_models.py -m unit
uv run mypy --strict src/domain/
uv run lint-imports
```

---

## Phase 3: User Story 1 — Authenticated & Security-Trimmed Retrieval (Priority: P1) 🎯 MVP

**Goal**: Authenticate callers via OIDC JWT tokens, extract verified identity groups, and retrieve candidate evidence from Qdrant with deterministic pre-inference security trimming (`allowed_groups` ∩ caller groups != ∅, `status` in `[current, deprecated]`).

### Tests for User Story 1 (Write FIRST — must fail)
- [x] T011 [P] [US1] Write unit tests in `tests/unit/test_oidc_validator.py` verifying JWT signature, issuer, audience, expiration validation, and group claim extraction using fixture keys.
- [x] T012 [P] [US1] Write integration tests in `tests/integration/test_qdrant_retrieval.py` verifying hybrid retrieval scoring and pre-inference security trimming against in-memory Qdrant.
- [x] T013 [P] [US1] Write unit tests in `tests/unit/test_qdrant_adapter.py` verifying collection payload index initialization, model parity enforcement, and strict `RetrievalProviderError` rejection on missing or invalid governance metadata.

### Implementation for User Story 1
- [x] T014 [US1] Implement `OIDCValidatorAdapter` in `src/adapters/auth/oidc_validator.py` implementing `TokenValidatorPort` via `pyjwt[crypto]`, supporting dynamic OIDC JWKS resolution (with key caching and bounded timeout) alongside static RSA public-key verification for hermetic offline suites.
- [x] T015 [US1] Implement `QdrantRetrievalAdapter` in `src/adapters/retrieval/qdrant_retrieval.py` implementing `RetrievalPort` using FastEmbed dense/sparse vectorization, Qdrant RRF hybrid search with pre-inference payload filtering, collection model/dimension parity verification, and strict governance metadata validation (no silent defaults on corrupt payloads).
- [x] T016 [US1] Express lifecycle filtering in `src/adapters/retrieval/qdrant_retrieval.py` as an allow-list (`status` in `[current, deprecated]`) instead of excluding `archived`, ensuring unrecognized or absent statuses cannot pass (FR-004).

**Verification**:
```bash
uv run pytest tests/unit/test_oidc_validator.py tests/unit/test_qdrant_adapter.py -m unit
uv run pytest tests/integration/test_qdrant_retrieval.py -m integration
```

---

## Phase 4: User Story 2 — Evidence-Grounded Synthesis & Governed Behaviors (Priority: P1)

**Goal**: Synthesize answers strictly from retrieved evidence using explicit XML boundary markers (`<evidence>`), cite sources with deterministic identifiers (`doc_id`, `chunk_id`), and handle provider failures gracefully.

### Tests for User Story 2 (Write FIRST — must fail)
- [x] T017 [P] [US2] Write unit tests in `tests/unit/test_generation_adapter.py` asserting prompt boundary isolation, XML escaping of delimiters, citation synthesis, and exception mapping.

### Implementation for User Story 2
- [x] T018 [US2] Implement `LiteLLMGenerationAdapter` in `src/adapters/generation/litellm_adapter.py` implementing `GenerationPort` with XML `<evidence>` boundary escaping, schema-enforced structured synthesis (`ground_answer`, `abstain`, `clarify`), deterministic citation filtering against retrieved chunks, offline cost-map configuration, and startup `warmup()`.
- [x] T019 [US2] Implement deterministic `MockGenerationAdapter` in `src/adapters/generation/mock_adapter.py` implementing `GenerationPort` for offline, hermetic, and fast testing.

**Verification**:
```bash
uv run pytest tests/unit/test_generation_adapter.py -m unit
```

---

## Phase 5: User Story 3 — Pure Domain Behavioral Governance & Orchestration (Priority: P2)

**Goal**: Coordinate end-to-end question answering pipeline through `QueryOrchestrator` adhering to deterministic behavioral governance (`ground_answer`, `deny_access`, `abstain`, `clarify`) per FR-014 and FR-015.

### Tests for User Story 3 (Write FIRST — must fail)
- [x] T020 [P] [US3] Write unit tests in `tests/unit/test_behavior_resolution.py` covering every branch and precedence boundary of the FR-015 rule, including uniform `abstain` for empty-corpus and trimmed outcomes.
- [x] T021 [P] [US3] Write unit tests in `tests/unit/test_query_orchestrator.py` testing end-to-end orchestration across all four governed behaviors.

### Implementation for User Story 3
- [x] T022 [US3] Implement `resolve_behavior()` as a pure domain function in `src/domain/governance.py` encoding pre-synthesis FR-015 gating (`deny_access`, empty `abstain`, or proceed to synthesis).
- [x] T023 [US3] Implement `QueryOrchestrator` in `src/orchestration/query_orchestrator.py` coordinating token validation, hybrid retrieval, behavioral resolution, evidence sorting, and synthesis.

**Verification**:
```bash
uv run pytest tests/unit/test_behavior_resolution.py tests/unit/test_query_orchestrator.py -m unit
```

---

## Phase 6: User Story 4 — Presentation Layer & HTTP Delivery (Priority: P2)

**Goal**: Expose the FastAPI presentation delivery layer (`POST /query`, `GET /healthz`), enforce exhaustive OpenAPI 3.1 contract drift verification, propagate OpenTelemetry distributed trace IDs and latency metrics, and implement ASGI lifespan singleton management and credential scrubbing.

### Tests for User Story 4 (Write FIRST — must fail)
- [x] T024 [P] [US4] Write comprehensive contract drift test in `tests/contract/test_openapi_drift.py` comparing endpoint routes, operation IDs, status codes, component schemas, field constraints, and security requirements against `specs/002-query-api/contracts/openapi.yaml` (FR-011).
- [x] T025 [P] [US4] Write HTTP contract tests in `tests/contract/test_query_api_http_contract.py` testing `POST /query` and `GET /healthz` via FastAPI `TestClient` with deterministic port doubles (asserting status codes `200`, `401`, `422`, `500`, `502`, `504`).
- [x] T026 [P] [US4] Write telemetry contract tests in `tests/contract/test_query_api_telemetry_contract.py` verifying trace ID propagation, latency calculation, RED metric deltas, and bearer token/credential redaction in logs and spans.
- [x] T027 [P] [US4] Write unit tests in `tests/unit/test_api_dependencies.py` verifying lifespan singleton reuse (including `token_validator`), `LOG_LEVEL`/`OTEL_*` settings aliases, and dynamic timeout error budget reporting.

### Implementation for User Story 4
- [x] T028 [US4] Implement HTTP request/response models in `src/api/schemas.py` (`QueryRequest`, `QueryResponse`, `ErrorResponse`, `HealthResponse`).
- [x] T029 [US4] Implement `APISettings` in `src/api/config.py` inheriting `SharedVectorSettings` and declaring OIDC, generation gateway, timeout budget, and OpenTelemetry (`OTEL_*`) configuration.
- [x] T030 [US4] Implement component factories and FastAPI DI providers in `src/api/dependencies.py` acting as Composition Root and reusing `app.state` singletons across requests.
- [x] T031 [US4] Implement HTTP routes in `src/api/routes/query.py` and `src/api/routes/health.py` (`/healthz`).
- [x] T032 [US4] Implement FastAPI application factory and ASGI lifespan in `src/api/main.py` initializing and warming up singletons (Qdrant client, embedder, retriever, generator, token validator), verifying collection model parity, binding `TelemetryManager` flush lifecycle, registering governed `ErrorResponse` HTTP exception handling, and attaching correlation/scrubbing middleware.
- [x] T033 [US4] Enforce the configurable endpoint timeout budget (default 10s, FR-012) in `src/api/routes/query.py`, raising `TimeoutError` and returning governed HTTP 504 reporting the active budget.
- [x] T034 [US4] Consolidate on the domain `AuthenticationError` in `src/domain/exceptions.py`, declaring bearer authentication through the FastAPI security scheme and returning governed error responses.

**Verification**:
```bash
uv run pytest tests/contract/test_openapi_drift.py tests/contract/test_query_api_http_contract.py tests/contract/test_query_api_telemetry_contract.py -m contract
```

---

## Phase 7: Evaluation Suites Integration Gate (Article 9, ADRs 0014, 0015)

**Purpose**: Exercise the production composition root from the formal evaluation suites without going through HTTP.

- [x] T035 [Eval] Wire `evals/conftest.py` to the production composition root (`QueryOrchestrator` with the real retrieval adapter and deterministic generation adapter), adapting only input and output shapes without heuristic text branching.
- [x] T036 [Eval] Build the evaluation index through the production ingestion path (`run_ingestion_pipeline` and `QdrantStorageAdapter.ensure_collection`) in `scripts/cache_corpus_points.py` rather than a parallel re-implementation.
- [x] T037 [Eval] Author fresh PR validation suite (`evals/suites/val_set.json`, 6 cases) covering unexercised corpus areas and maintain comprehensive regression suite (`evals/suites/dev_set.json`, 20 cases) ensuring zero security leaks per Article 9.
- [x] T038 [Eval] Execute `evals/runners/test_retrieval_dev.py` and verify zero security leaks against production retrieval.

**Verification**:
```bash
uv run pytest evals/test_suite_integrity.py
uv run pytest evals/runners/test_retrieval_dev.py -m dev
uv run pytest evals/runners/test_regression_val.py -m validation
```

---

## Phase 8: Container Packaging, Orchestration & Quality Gate (ADR 0017, Art. 14)

**Purpose**: Package the Query API into a secure, multi-stage production container and verify full repository quality gates.

- [x] T039 [P] [Polish] Implement multi-stage `docker/Dockerfile.api` following `.agents/rules/container-packaging-standards.md` with non-root security and pre-cached FastEmbed weights.
- [x] T040 [P] [Polish] Provision the local Keycloak identity provider stack via pre-built optimized image (`docker/Dockerfile.keycloak`), declarative realm import (`docker/keycloak/realm-enterprise.json`), environment-driven password seeding (`scripts/seed_keycloak_users.py`), and contract verification in `tests/contract/test_keycloak_realm_contract.py`.
- [x] T041 [P] [Polish] Provide environment template `.env.example`, single-command stack startup script `scripts/up.sh`, and contract tests in `tests/contract/test_docker_compose_contracts.py` enforcing Compose-to-Settings mapping and `SharedVectorSettings` default parity.
- [x] T042 [Polish] Update `docker/docker-compose.yml` (and align `docker/Dockerfile.ingestion`) to orchestrate Qdrant, Keycloak, one-shot Ingestion, and Query API with bounded memory/thread limits, ordered readiness dependencies, and unified environment contracts.
- [x] T043 [Polish] Execute complete repository quality gate script `bash scripts/check.sh` (linting, formatting, strict typing, architectural contracts, unit/contract tests).

**Verification**:
```bash
bash scripts/check.sh
```

---

## Dependencies & Execution Order

### Phase Dependencies
1. **Phase 1 (Setup)**: No dependencies.
2. **Phase 2 (Foundational)**: Depends on Phase 1. Blocks all subsequent phases.
3. **Phase 3 (User Story 1)**: Depends on Phase 2. Delivers secure retrieval MVP.
4. **Phase 4 (User Story 2)**: Depends on Phase 2. Can proceed in parallel with Phase 3 adapters.
5. **Phase 5 (User Story 3)**: Depends on Phase 3 and Phase 4. Unifies retrieval and generation.
6. **Phase 6 (User Story 4)**: Depends on Phase 5. Delivers the HTTP API and OpenAPI contract.
7. **Phase 7 (Evaluation Gate)**: Depends on Phase 5 (domain ports).
8. **Phase 8 (Packaging & Polish)**: Depends on Phase 6 and Phase 7.

---

## Phase 9: Convergence

- [X] T044 Short-circuit `deny_access` in `src/orchestration/query_orchestrator.py` via `resolve_behavior()` before calling `self.retriever.retrieve()` when `caller_context.groups` is empty, and add a unit test in `tests/unit/test_query_orchestrator.py` verifying `RetrievalPort.retrieve()` is not invoked for unentitled callers per FR-015 / US3-AC1 (partial)
- [X] T045 Wire runtime API RED metrics and OTLP exporter configuration in `src/adapters/telemetry/otel_emitter.py` and `src/api/dependencies.py`, and emit structured audit/error telemetry plus OpenTelemetry span status on failed `POST /query` responses (`401`, `502`, `504`) in `src/api/routes/query.py` per FR-013 / Constitution Article 13 (partial)
- [X] T046 Filter or validate non-catalog group strings in `OIDCValidatorAdapter.validate_token()` in `src/adapters/auth/oidc_validator.py` so unrecognized IdP groups do not raise an unhandled `pydantic.ValidationError` (HTTP 500) when constructing `CallerContext`, and add unit tests in `tests/unit/test_oidc_validator.py` for non-catalog and empty `groups` claims per FR-015 / US3-AC1 (partial)
- [X] T047 Route `generate_fn` (and `end_to_end`/`security` evaluation execution) in `evals/conftest.py` through `QueryOrchestrator` / `resolve_behavior(caller_entitled=...)` and FR-014 sorting instead of calling `eval_orchestrator.generator.generate()` directly per plan: Article 9 / T035 (partial)
- [X] T048 Sanitize XML delimiter tokens (`<evidence`, `</evidence>`) and control formatting sequences in the user `query` string inside `LiteLLMGenerationAdapter.build_prompt()` in `src/adapters/generation/litellm_adapter.py` and add unit tests in `tests/unit/test_generation_adapter.py` per spec Edge Case: Malicious Formatting and Special Tokens (partial)
- [X] T049 Add `src.adapters.retrieval` to `forbidden_modules` under `[importlinter:contract:orchestration-isolation]` in `.importlinter` so concrete retrieval adapter imports from `src.orchestration` are blocked automatically per Constitution Article 12 / T010 (partial)
