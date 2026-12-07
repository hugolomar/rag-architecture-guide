# Implementation Plan: Governed Query API and RAG Runtime

**Branch**: `002-query-api` | **Date**: 2026-11-21 | **Spec**: [specs/002-query-api/spec.md](spec.md)

**Input**: Feature specification from `/specs/002-query-api/spec.md`

## Summary

This feature implements the **Runtime Plane (Stage B)** of the Governed RAG system. It exposes a secure, observable, contract-first HTTP service that allows authenticated enterprise callers to execute natural language queries against the governed knowledge base.

The runtime enforces Zero-Trust security at the perimeter: inbound requests must supply an OIDC Bearer token validated via Keycloak/JWKS, extracting authoritative subject identity (`user_id`) and group claims (`groups`). It vectorizes queries using dual dense (`bge-small`) and sparse (`bm25`) FastEmbed representations matching the ingestion pipeline, performs hybrid retrieval in Qdrant with deterministic pre-inference security trimming (`allowed_groups ∩ caller.groups != ∅` and `status` in `[current, deprecated]`), deterministically short-circuits `deny_access` and empty-evidence `abstain` via `resolve_behavior()`, and grounds synthesis via in-process LiteLLM structured outputs (Gemini Flash baseline) within protective prompt delimiters to emit `ground_answer`, synthesis `abstain`, or policy-conflict `clarify`. It propagates OpenTelemetry distributed traces and latency metrics under a strict 10-second budget.

Retrieval is never executed outside the caller's authorized scope, so per-document denial is unknowable by design: `deny_access` is reserved for callers without an applicable entitlement, and every other empty-evidence outcome resolves to a uniform `abstain`. Superseded documents stay retrievable with current versions taking precedence; only `archived` content is withheld entirely.

---

## Technical Context

**Language/Version**: Python 3.14 (pinned in `.python-version` per Article 1).

**Primary Dependencies**:
- `fastapi>=0.115` & `uvicorn[standard]>=0.32` (HTTP delivery and composition root)
- `pydantic>=2.0` & `pydantic-settings>=2.0` (strict boundary validation and settings)
- `pyjwt[crypto]>=2.9` (OIDC bearer token validation and JWKS handling)
- `litellm>=1.50` (in-process LLM generation adapter)
- `fastembed>=0.4` (in-process dense/sparse query vectorization matching ingestion)
- `qdrant-client>=1.12` (hybrid retrieval with payload filters)
- `opentelemetry-api>=1.28` & `opentelemetry-sdk>=1.28` (distributed tracing, RED metrics, audit logging)

**Storage**: Qdrant vector database (running locally or in Docker). Searches the governed collection populated in Stage A with pre-inference filtering on `allowed_groups` and `status`.

**Testing & Standards Compliance**:
- Testing Pyramid: `.agents/rules/testing-standards.md` (`pytest>=9.1.1`, unit, contract, integration tiers)
- Evaluation Harness: `evals/harness.py`, `evals/runners/test_retrieval_dev.py`, `test_regression_val.py` (ADRs 0014, 0015)
- Telemetry & Logging: `.agents/rules/telemetry-and-observability.md` (clean flush lifecycle, credential scrubbing)
- Domain Modeling: `.agents/rules/domain-modeling-contracts.md` (Pydantic v2 strict models, closed `StrEnum`)
- Container Packaging: `.agents/rules/container-packaging-standards.md` (multi-stage `Dockerfile.api`, non-root)

**Target Platform**: Linux container (`Dockerfile.api`) orchestrated via Docker Compose alongside Qdrant and Keycloak.

**Project Type**: Synchronous/Asynchronous Web Service (FastAPI) + Hexagonal Shared Domain Extension.

**Performance Goals**: 95% of queries complete in < 3.0 seconds; 100% of transactions terminate within the 10.0-second timeout ceiling.

**Constraints**:
- Zero security leaks: prohibited documents must never cross the retrieval boundary into LLM context.
- Contract-First: `contracts/openapi.yaml` is the single source of truth; zero drift against FastAPI schema.
- Hermetic test isolation: tests must run without internet access, utilizing local cached models and token fixtures.
- Hexagonal core purity: `src/domain/` has zero framework/SDK imports.

**Scale/Scope**: Support concurrent interactive queries against the 36-document corpus and pass all 20 `dev_set` cases and 6 blocking `val_set` evaluation cases.

---

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Article / Principle | Status | Compliance Details in this Plan |
| :--- | :---: | :--- |
| **Article 1 (Python baseline and strict typing)** | **PASS** | Python 3.14 pinned. Strict static type analysis (`mypy --strict`) enforced across all API, domain, and adapter code. |
| **Article 2 (Hexagonal Architecture & Composition Roots)** | **PASS** | Domain core (`src/domain/`) remains pure with zero external imports. Abstract ports defined in `src/domain/ports/`. FastAPI routes in `src/api/` act as Composition Root. |
| **Article 3 (Behavioral Ports & Nominal Subtyping)** | **PASS** | Ports are defined as `abc.ABC` with `@abstractmethod` (`RetrievalPort`, `GenerationPort`, `TokenValidatorPort`). Adapters inherit nominally. |
| **Article 4 (Data Contracts & Boundary Validation)** | **PASS** | Pydantic v2 models with `extra="forbid"`. Closed enums (`BehaviorEnum`). Access granted solely by intersection of caller groups with `allowed_groups`. |
| **Article 5 (Simplicity and proportionality)** | **PASS** | Ports are introduced only where a provider boundary exists (identity, retrieval, generation). No IoC container, no speculative abstraction layers. |
| **Article 6 (Single dependency authority)** | **PASS** | Dependencies managed exclusively through `pyproject.toml` and locked in `uv.lock`. |
| **Article 7 (Zero-Trust & Deterministic Trimming)** | **PASS** | Identity resolved from OIDC token claims (`sub`, `groups`). Qdrant filters by `allowed_groups` and excludes `archived` before generation; retrieval is never executed outside the caller's authorized scope, including for outcome classification. Context isolated in delimiters against prompt injection. |
| **Article 8 (Secrets stay out of the tree)** | **PASS** | All API keys and tokens injected via environment variables; bearer tokens and credentials redacted from logs and traces. |
| **Article 9 (Evaluation governance and behavioral contract)** | **PASS** | Evaluation runners exercise the production composition root; the harness wiring holds no per-case logic. `dev_set` drives iteration, `val_set` is the blocking gate and is never used for tuning. Zero-leak gate: any prohibited document or keyword is a hard failure. Responses strictly adhere to 4 behaviors. |
| **Article 10 (Dual written-token and semantic retrieval)** | **PASS** | Dense (`bge-small`) and sparse (`bm25`) vectorization reused from FastEmbed adapter matching ingestion representations. Model identity is recorded with the collection and verified at startup. |
| **Article 11 (Testing pyramid and test-first development)** | **PASS** | Complete testing pyramid: unit tests (isolated logic), contract tests (OpenAPI drift), integration tests against real Qdrant via testcontainers, and evaluation runner tests. |
| **Article 12 (Executable architecture and quality gates)** | **PASS** | `import-linter` contracts cover the domain, orchestration, and API layers. OpenAPI drift and behavior-resolution contract tests block the merge. |
| **Article 13 (Observability baseline, lifecycle, and data hygiene)** | **PASS** | OpenTelemetry tracer/meter integrated into the ASGI app with lifespan-bound flush. Trace ID and latency returned in the response payload. Audit records carry the opaque subject identifier, groups, and behavior; credentials and document text are scrubbed. |
| **Article 14 (Container packaging and single-command deployment)** | **PASS** | Multi-stage `Dockerfile.api` and `Dockerfile.ingestion` with non-root `appuser`, pinned base images, and `/healthz` endpoint. `scripts/up.sh` wraps `docker compose` to bring up Qdrant, Keycloak (imported realm + seeded dev users), ingestion, and the API in one command. |
| **Article 15 (Supremacy)** | **PASS** | No local convention in this feature overrides a constitutional invariant; conflicts found during review were resolved in favour of the constitution. |
| **Article 16 (Amendment procedure, versioning, and compliance)** | **PASS** | This plan records compliance explicitly. The telemetry identity decision is applied only after an approved constitutional amendment. |

---

## Project Structure

### Documentation (this feature)

```text
specs/002-query-api/
├── plan.md              # This implementation plan
├── research.md          # Technical research, architecture decisions, and alternatives
├── data-model.md        # Canonical domain models, schemas, and abstract ports
├── quickstart.md        # Local execution, verification commands, and test suites
├── contracts/           # Boundary contracts
│   └── openapi.yaml     # Canonical OpenAPI 3.1.0 contract source of truth
├── checklists/
│   └── requirements.md  # Specification quality checklist
└── tasks.md             # Ordered task breakdown (created by /speckit-tasks)
```

### Source Code Layout (repository root)

```text
src/
├── config.py                        # Shared vector store, embedding, and logging settings (SharedVectorSettings)
├── domain/                          # Hexagonal Domain Core (Pure Python)
│   ├── __init__.py                  # Public facade re-exporting all domain entities
│   ├── enums.py                     # Closed catalogs: Department, Classification, LifecycleStatus, IdPGroup, BehaviorEnum
│   ├── exceptions.py                # Domain and infrastructure exception hierarchy
│   ├── documents.py                 # Document/Ingestion entities: ManifestRecord, CanonicalDocument, GovernedChunk, VectorizedChunk
│   ├── queries.py                   # Query runtime entities: Citation, CallerContext, RetrievedChunk, GenerationResult
│   ├── governance.py                # Pure pre-synthesis behavior rule: resolve_behavior() (FR-015)
│   └── ports/                       # Abstract Ports (abc.ABC)
│       ├── retrieval.py             # RetrievalPort: retrieve(query, caller_groups, top_k)
│       ├── generation.py            # GenerationPort: generate(query, context, user_id)
│       └── identity.py              # TokenValidatorPort: validate_token(token)
│
├── adapters/                        # Outbound Infrastructure Adapters
│   ├── auth/                        # Identity & Token Adapters
│   │   ├── __init__.py
│   │   └── oidc_validator.py        # PyJWT OIDC validator implementing TokenValidatorPort
│   ├── retrieval/                   # Retrieval Adapters
│   │   ├── __init__.py
│   │   └── qdrant_retrieval.py      # Qdrant hybrid retrieval implementing RetrievalPort
│   ├── generation/                  # LLM Generation Adapters
│   │   ├── __init__.py
│   │   ├── litellm_adapter.py       # LiteLLM Gemini Flash implementing GenerationPort
│   │   └── mock_adapter.py          # Deterministic MockGenerationAdapter for tests/evals
│   ├── embeddings/                  # (Promoted & hardened from Stage A for concurrent runtime)
│   │   └── fastembed_adapter.py     # Thread-safe lazy init, warmup(), fail-loud dimension lookup
│   ├── storage/                     # (Reused from Stage A)
│   │   └── qdrant_adapter.py
│   └── telemetry/                   # (Promoted & extended from Stage A for runtime API)
│       └── otel_emitter.py          # TelemetryManager with RED metrics, audit logging, OTLP & flush lifecycle
│
├── api/                             # Inbound Presentation Delivery Layer (Composition Root)
│   ├── __init__.py
│   ├── main.py                      # FastAPI application factory, lifespan, HTTP ErrorResponse handler, and correlation/scrubbing middleware
│   ├── config.py                    # APISettings (inherits SharedVectorSettings + OIDC, timeout, LLM, OTel)
│   ├── schemas.py                   # HTTP Request/Response Pydantic schemas (QueryRequest, QueryResponse, HealthResponse)
│   ├── dependencies.py              # Component factories and singleton DI providers for TokenValidator, Retrieval, Generation
│   └── routes/
│       ├── __init__.py
│       ├── health.py                # GET /healthz liveness/readiness endpoint
│       └── query.py                 # POST /query endpoint orchestrating the pipeline
│
└── orchestration/                   # Application Service Layer
    ├── __init__.py
    └── query_orchestrator.py        # QueryOrchestrator: coordinates retrieval -> generation -> behavior classification

tests/
├── unit/                                  # Pure unit tests (isolated, fast, no I/O)
│   ├── test_api_dependencies.py           # Singleton reuse, LOG_LEVEL/OTEL aliases, dynamic timeout error detail
│   ├── test_behavior_resolution.py        # Validates the deterministic pre-synthesis precedence rule (FR-015)
│   ├── test_domain_modularization.py      # Validates domain module split and public re-exports
│   ├── test_fastembed_initialization.py   # Defensive model initialization, cache dir, and warmup checks
│   ├── test_generation_adapter.py         # Prompt delimiters, injection defense, structured synthesis, citation filtering
│   ├── test_oidc_validator.py             # JWT claim parsing and JWKS/PEM validation with fixture keys
│   ├── test_qdrant_adapter.py             # Collection indexes, parity enforcement, and retrieval payload validation
│   ├── test_query_orchestrator.py         # Orchestrator logic with in-memory port doubles
│   └── test_telemetry.py                  # Structured JSON audit logs, RED metrics, OTLP setup, and scrubbing
│
├── contract/                              # Interface & HTTP contract tests
│   ├── test_architecture_contracts.py     # Abstract port contracts, adapter subtyping, .importlinter parity
│   ├── test_docker_compose_contracts.py   # Compose env mapping and SharedVectorSettings default parity
│   ├── test_eval_harness_integrity.py     # Zero-cheating and QueryOrchestrator routing invariants
│   ├── test_keycloak_realm_contract.py    # Validates realm-enterprise.json clients, roles, and seed users
│   ├── test_openapi_drift.py              # Validates FastAPI schema matches contracts/openapi.yaml
│   ├── test_query_api_http_contract.py    # FastAPI TestClient HTTP contract tests (200, 401, 422, 500, 502, 504)
│   └── test_query_api_telemetry_contract.py # Trace propagation, RED metric deltas, and token scrubbing contracts
│
└── integration/                           # Integration tests against real infrastructure
    └── test_qdrant_retrieval.py           # Hybrid retrieval with pre-filtering against a real Qdrant container

evals/
├── conftest.py                      # Wires the suites to the production composition root (no per-case logic)
├── harness.py                       # Shared deterministic evaluation scoring harness
├── test_harness_selfcheck.py        # Harness invariant self-check suite
└── runners/
    ├── test_retrieval_dev.py        # Local development suite (20 cases)
    ├── test_regression_val.py       # Blocking PR gate suite (6 cases)
    └── test_release_gate.py         # Protected hold-out release gate runner

docker/
├── Dockerfile.api                   # Multi-stage image for FastAPI Query runtime
├── Dockerfile.keycloak              # Pre-built Keycloak Quarkus runtime (--optimized)
├── keycloak/
│   └── realm-enterprise.json        # Development OIDC realm imported on startup
└── docker-compose.yml               # Service orchestration (Qdrant + Keycloak + Ingestion + API)
```

**Structure Decision**: Hexagonal architecture extending existing `src/domain/` and `src/adapters/` while introducing `src/api/` as the presentation delivery mechanism and `src/orchestration/` as the pure application coordinator.

---

## Complexity Tracking

No complexity exemptions are required: every abstraction in this feature maps to an explicit provider boundary.

| Decision / Pattern | Why Needed | Simpler Alternative Rejected Because |
| :--- | :--- | :--- |
| **Behavior resolution as a pure domain rule** | A single authority for the FR-015 precedence order keeps the classification identical across the HTTP route, the orchestrator, and the evaluation suites. | Resolving behavior inside adapters or route handlers lets each path drift, which is how classification logic ended up duplicated in evaluation wiring. |
| **Deterministic mock generation adapter** | Offline suites and CI need reproducible synthesis without network access or provider credentials. | Calling the real provider in tests makes runs non-deterministic, billable, and dependent on outbound connectivity. |
| **Separate identity port** | Token verification is a swappable provider concern (Keycloak today, another IdP later) and must stay outside orchestration. | Validating tokens inline in the route couples the delivery layer to PyJWT and prevents hermetic identity fixtures. |
