# Implementation Plan: Operational Observability and Telemetry Stack

**Branch**: `003-operational-observability` | **Date**: 2026-12-10 | **Spec**: [specs/003-operational-observability/spec.md](spec.md)

**Input**: Feature specification from `/specs/003-operational-observability/spec.md`

## Summary

This feature implements the **Operational Observability Stack** for the Governed RAG system across both the Data Plane (`ingestion`) and Runtime Plane (`api`), fulfilling Constitution Articles 13 and 14, ADR 0011, the 2026-12-09 amendment to ADR 0012, and ADR 0017 (while keeping AI-semantic tracing and prompt governance with Langfuse cleanly deferred to `004`).

Concretely, the plan:
1. **Completes real OTLP gRPC (`:4317`) export** in `TelemetryManager` (`opentelemetry-exporter-otlp-proto-grpc`) for **traces, operational metrics, and structured logs** while preserving newline-delimited JSON on `stdout`, fixing the legacy `:4318` vs `:4317` port mismatch across `Dockerfile.ingestion` and `IngestionConfig`, wiring `otlp_endpoint` in `src/ingestion/cli.py`, and uniting child stage spans under single correlated root `trace_id`s in both `api` and `ingestion`.
2. **Enforces zero-leak telemetry hygiene and bounded resilience**: applies `mask_sensitive_data()` across both `stdout` and OTLP log/span emitters (covering bearer tokens, passwords, API keys, URL query keys, and headers), strictly omits raw user query text and chunk body text from operational telemetry, and enforces bounded export/`force_flush()` timeouts (`2.0s`) so collector unavailability never blocks requests or crashes batch runs.
3. **Deploys the unified Grafana OSS stack in Docker Compose**: **Grafana Alloy** (receiving OTLP from `api`/`ingestion` + scraping Docker `stdout`/`stderr` via an explicit `^(qdrant|keycloak)$` allow-list over read-only `/var/run/docker.sock`), **Prometheus** (remote-write receiver + active target scraping, 7-day retention, and 3 concrete alert rules routed to **Alertmanager**), **Loki** (native OTLP + Docker logs, 7-day retention), **Tempo** (OTLP traces, 7-day retention), and **Grafana** (mandatory `.env`-backed login with anonymous access disabled, pre-provisioned datasources with bidirectional `trace_id` correlation, and baseline operational dashboard).
4. **Starts core + observability by default in `scripts/up.sh`** (preserving `--ingest`) and adds `--core-only` as a lightweight escape hatch.

---

## Technical Context

**Language/Version**: Python 3.14 (pinned in `.python-version` per Article 1).

**Primary Dependencies**:
- Existing runtime: `opentelemetry-api>=1.28`, `opentelemetry-sdk>=1.28` (locked at `1.45.2`), `fastapi>=0.115`, `pydantic>=2.0`, `pydantic-settings>=2.0`
- Added runtime dependency in `pyproject.toml`: `opentelemetry-exporter-otlp-proto-grpc>=1.28` (locked in `uv.lock` matching `1.45.2`)
- Pinned container images: `grafana/alloy:v1.5.1`, `prom/prometheus:v2.55.1`, `prom/alertmanager:v0.27.0`, `grafana/loki:3.3.2`, `grafana/tempo:2.6.1`, `grafana/grafana:11.4.0`

**Storage**:
- `prometheus_data` named Docker volume (7-day TSDB retention: `--storage.tsdb.retention.time=7d`)
- `loki_data` named Docker volume (7-day log retention: `168h` with compactor retention enabled)
- `tempo_data` named Docker volume (7-day trace block retention: `168h`)
- `grafana_data` named Docker volume (provisioned datasources and operational dashboard)

**Testing & Standards Compliance**:
- Python & Typing: `.agents/rules/python-code-standards.md` (`ruff`, `mypy --strict`, Google-style docstrings, zero legalistic noise)
- Telemetry & Lifecycle: `.agents/rules/telemetry-and-observability.md` (stdout JSON, correlation IDs, credential/body scrubbing, `try...finally` `flush_and_shutdown()`, deterministic CLI exit codes)
- Adapter Isolation: `.agents/rules/adapter-integration-standards.md` (singleton lifespan wiring, scrubbed transport errors, allow-list filtering)
- Container Packaging: `.agents/rules/container-packaging-standards.md` (multi-stage Dockerfiles, zero build tools in runtime, healthchecks on long-running services only)
- Testing Pyramid: `.agents/rules/testing-standards.md` (`unit`, `contract`, and real-socket/container `integration` tiers + live Compose stack verification)

**Target Platform**: Linux containers orchestrated via Docker Compose v2 (`docker/docker-compose.yml` + `scripts/up.sh`).

**Project Type**: Distributed container runtime & batch data pipeline with hexagonal Python core and declarative observability infrastructure-as-code.

**Performance Goals**:
- Telemetry export is asynchronous in runtime requests and adds `<5 ms` p95 overhead to `POST /query` (well within the `10.0s` timeout budget).
- Ephemeral batch `force_flush()` completes in `<200 ms` when Alloy is healthy and bounds worst-case collector-down wait to `<= 2.0s` per provider.
- Signals searchable across Prometheus, Loki, and Tempo within `15 seconds` of emission (`SC-001`).

**Constraints**:
- Zero leakage of credentials, raw bearer tokens, raw user query text, direct PII, or document body text in logs, spans, metrics, or alerts.
- `/var/run/docker.sock` mounted read-only (`:ro`) exclusively on `alloy`.
- Grafana anonymous access disabled (`GF_AUTH_ANONYMOUS_ENABLED=false`); admin credentials injected strictly via `.env`.
- Hexagonal purity preserved: zero observability SDK imports in `src/domain/`, and public HTTP OpenAPI schema (`contracts/openapi.yaml`) unchanged.

**Scale/Scope**: Single-host Docker Compose deployment (`4` core/batch containers + `6` observability containers, ~2.7 GB total observability `mem_limit` ceiling, with `--core-only` fallback).

---

## Constitution Check

*GATE: Evaluated before Phase 0 research and re-verified after Phase 1 design. All gates PASS.*

| Article / Principle | Status | Compliance Details in this Plan |
| :--- | :---: | :--- |
| **Article 1 (Python baseline and strict typing)** | **PASS** | Python 3.14 preserved; all telemetry, orchestration, and test code typed under `mypy --strict` without untyped `Any` leaks. |
| **Article 2 (Hexagonal Architecture & Composition Roots)** | **PASS** | `src/domain/` untouched and free of OpenTelemetry imports. `TelemetryManager` stays in `src/adapters/telemetry/` and is wired exclusively in `src/api/dependencies.py` and `src/ingestion/cli.py`. |
| **Article 3 (Behavioral Ports & Nominal Subtyping)** | **PASS** | Existing domain ports (`TokenValidatorPort`, `RetrievalPort`, `GenerationPort`, `EmbedderPort`, `ChunkStorageWriterPort`) remain unchanged. |
| **Article 4 (Data Contracts & Boundary Validation)** | **PASS** | `APISettings` and `IngestionConfig` validate OTLP endpoint and bounded timeout settings via Pydantic v2. |
| **Article 5 (Simplicity and proportionality)** | **PASS** | Uses standard OTLP gRPC protocol and a single unified collector (`Grafana Alloy`) instead of dual OTel Collector + Promtail agents; baseline dashboard focuses strictly on existing operational metrics. |
| **Article 6 (Single dependency authority)** | **PASS** | `opentelemetry-exporter-otlp-proto-grpc` declared solely in `pyproject.toml` and locked in `uv.lock`; containers install via `uv sync --frozen --no-dev`. |
| **Article 7 (Zero-Trust & Deterministic Trimming)** | **PASS** | Pre-inference security trimming is untouched; operational spans record only authorized `doc_ids` metadata after retrieval filtering, never document text. |
| **Article 8 (Secrets stay out of the tree)** | **PASS** | Grafana admin credentials live only in `.env` (`.env.example` holds placeholders); `_ScrubbingLogFilter` and scrubbed span exception events strip tokens, passwords, and API keys. |
| **Article 9 (Evaluation governance and behavioral contract)** | **PASS** | `QueryOrchestrator` optional `tracer` parameter preserves 100% compatibility with `evals/` (`dev_set` and `val_set`); response behaviors remain unchanged. |
| **Article 10 (Dual written-token and semantic retrieval)** | **PASS** | Hybrid vectorization and Qdrant parity contracts are unaffected. |
| **Article 11 (Testing pyramid and test-first development)** | **PASS** | Enforces unit tests (scrubbing, timeouts, span hierarchy), contract tests (Compose/config/PromQL invariants), and real gRPC socket integration tests (`tests/integration/`). |
| **Article 12 (Executable architecture and quality gates)** | **PASS** | `import-linter`, `ruff`, `mypy --strict`, and contract tests enforce all boundaries automatically in `scripts/check.sh`. |
| **Article 13 (Observability baseline, lifecycle, and data hygiene)** | **PASS** | Directly fulfills end-to-end OTLP traces/metrics/logs + stdout JSON, `trace_id`/`span_id`/`request_id`/`run_id` correlation, `force_flush()` on batch exit, and strict PII/secret/query/body-text exclusion. |
| **Article 14 (Container packaging and single-command deployment)** | **PASS** | Multi-stage `Dockerfile.api` and `Dockerfile.ingestion` preserved; pinned upstream tags, healthchecks on all 6 long-running observability services (none on batch `ingestion`), and single-command startup via `scripts/up.sh`. |
| **Article 15 (Supremacy)** | **PASS** | All design choices subordinate to constitutional data-hygiene and single-command invariants. |
| **Article 16 (Amendment procedure, versioning, and compliance)** | **PASS** | No constitutional amendment required; ADR 0012 amendment for Grafana Alloy was completed and committed prior to planning. |

---

## Project Structure

### Documentation (this feature)

```text
specs/003-operational-observability/
├── spec.md                          # Clarified feature specification
├── plan.md                          # This implementation plan
├── research.md                      # Phase 0 technical decisions and rationale
├── data-model.md                    # Phase 1 telemetry schemas, metrics mapping, and span catalog
├── quickstart.md                    # Phase 1 end-to-end startup and live verification guide
├── contracts/
│   └── telemetry-signals.md         # Compose, Alloy, Grafana correlation, alert, and CLI contracts
├── checklists/
│   └── requirements.md              # Specification quality checklist (21/21 passing)
└── tasks.md                         # Phase 2 dependency-ordered task list (created by /speckit-tasks)
```

### Source Code & Infrastructure Layout (repository root)

```text
pyproject.toml                       # Add opentelemetry-exporter-otlp-proto-grpc>=1.28
uv.lock                              # Locked dependency graph updated via uv lock
.env.example                         # Add GRAFANA_ADMIN_USER, GRAFANA_ADMIN_PASSWORD, OTEL_EXPORTER_OTLP_ENDPOINT
README.md                            # Update Observability milestone status (ADR 0011 + ADR 0012 Implemented)
scripts/
└── up.sh                            # Start core + observability profile by default (validating GRAFANA_ADMIN_*);
                                     # --core-only omits observability and passes OTEL_EXPORTER_OTLP_ENDPOINT=""

src/
├── adapters/
│   └── telemetry/
│       └── otel_emitter.py          # Add OTLPLogExporter + LoggerProvider, _ScrubbingLogFilter, expanded SENSITIVE_PATTERNS,
│                                    # rename api.query.duration_ms -> api.query.duration (unit="ms"),
│                                    # active-span trace_id/span_id log injection, fix start_stage_span() as @contextmanager, bounded 2s timeouts
├── api/
│   ├── config.py                    # Default otel_exporter_otlp_endpoint="", add otel_export_timeout_seconds=2.0
│   └── dependencies.py              # Pass otel_export_timeout_seconds and wire telemetry_manager.tracer into QueryOrchestrator
├── ingestion/
│   ├── config.py                    # Fix legacy :4318 default -> "", add otel_export_timeout_seconds=2.0
│   ├── cli.py                       # Pass otlp_endpoint and export_timeout_seconds to TelemetryManager
│   └── pipeline.py                  # Existing `with telemetry.start_stage_span()` blocks now share a single root trace_id automatically
└── orchestration/
    └── query_orchestrator.py        # Optional tracer emitting query.identity_validation, query.retrieval, query.generation spans

docker/
├── Dockerfile.api                   # Align default OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4317
├── Dockerfile.ingestion             # Fix OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4317 (was otel-collector:4318)
├── docker-compose.yml               # Wire OTEL env vars on api/ingestion + add alloy, prometheus, alertmanager, loki, tempo, grafana
└── observability/
    ├── alloy/
    │   └── config.alloy             # OTLP gRPC :4317 receiver + allow-list (qdrant|keycloak) Docker log scraper
    ├── prometheus/
    │   ├── prometheus.yml           # Alertmanager wiring, rule_files, scrape_configs (alloy, prom, alertmanager, loki, tempo, qdrant)
    │   └── alerts.yml               # 3 baseline operational alert rules (5xx > 5%/2m, P95 > 5s/2m, up == 0/1m)
    ├── alertmanager/
    │   └── alertmanager.yml         # Local alert grouping, deduplication, and default receiver configuration
    ├── loki/
    │   └── loki-config.yml          # Loki 3.x single-node schema, native OTLP ingestion, 168h (7d) compactor retention
    ├── tempo/
    │   └── tempo-config.yml         # Tempo 2.x OTLP gRPC :4317 receiver, local storage, 168h (7d) block retention
    └── grafana/
        ├── provisioning/
        │   ├── datasources/
        │   │   └── datasources.yml  # Prometheus, Loki (derivedFields -> Tempo), Tempo (tracesToLogsV2 -> Loki)
        │   └── dashboards/
        │       └── dashboards.yml   # File provider loading /var/lib/grafana/dashboards into 'RAG Operational'
        └── dashboards/
            └── rag-operational.json # Baseline operational dashboard (API RED metrics, Ingestion counters, target up)

tests/
├── unit/
│   ├── test_telemetry.py            # Update start_stage_span() test to `with`, update metric assertion to api.query.duration,
│   │                                # verify parent-child trace_id correlation, scrubbing across stdout + OTLP log handler,
│   │                                # URL/header secret patterns, active-span log enrichment, bounded timeout fallback
│   ├── test_query_orchestrator.py   # Verify child spans (identity_validation, retrieval, generation) & zero query/chunk text attributes
│   ├── test_api_dependencies.py     # Update collector endpoint fixture to alloy:4317 & verify tracer wiring into orchestrator
│   └── test_cli.py                  # Verify cli.main passes otlp_endpoint & timeout to TelemetryManager and preserves exit codes 0-4
├── contract/
│   ├── test_docker_compose_contracts.py    # Pinned tags, mem_limits, healthchecks, profiles, docker.sock:ro only on alloy,
│   │                                       # no core depends_on observability, .env.example <-> Compose <-> Settings parity
│   └── test_observability_stack_contracts.py # Static contract checks on config.alloy (qdrant|keycloak allow-list, api/ingestion excluded),
│                                             # alerts.yml & rag-operational.json metric names matching translated OTel series,
│                                             # datasources.yml bidirectional trace_id correlation, and 168h retention configs
└── integration/
    ├── test_telemetry_flush.py      # Real local OTLP gRPC server receiving flushed traces, metrics, and logs over wire +
    │                                # collector-unreachable bounded timeout (<3s) verification
    └── ...                          # Existing real-Qdrant integration suites unchanged
```

**Structure Decision**: Extends the existing single-repository hexagonal layout (`src/adapters/telemetry/`, `src/orchestration/`, `src/api/`, `src/ingestion/`) without adding new Python packages or layers, and co-locates declarative observability configurations under `docker/observability/<service>/` next to `docker/docker-compose.yml`.

---

## Verification & Quality Gate Strategy (Eliminating Mock Blind Spots)

To prevent configuration drift, silent metric-name mismatches, or mock-only false confidence, implementation MUST pass four explicit verification layers:

1. **Tier 1 — Unit Suite (`tests/unit/`)**:
   - Verifies `_ScrubbingLogFilter` masks credentials (`Bearer`, `password=`, `api_key=`, `?key=`, `x-api-key`) on `LogRecord` objects **before** both `JsonLogFormatter` (stdout) and OTLP `LoggingHandler`.
   - Verifies `QueryOrchestrator` and `run_ingestion_pipeline` produce single-`trace_id` parent-child span trees whose attributes contain **zero** raw query text, bearer tokens, or document chunk text.
   - Verifies `TelemetryManager.flush_and_shutdown()` respects bounded timeouts and never raises unhandled exceptions when the OTLP endpoint refuses connections.
2. **Tier 2 — Contract Suite (`tests/contract/`)**:
   - `test_docker_compose_contracts.py`: asserts all 6 observability services are under `profiles: ["observability"]` with pinned non-`latest` images, explicit `mem_limit`, healthchecks, named persistent volumes, `/var/run/docker.sock:ro` strictly limited to `alloy`, zero `depends_on` from core services to observability services, and full env-var mapping to `APISettings` / `IngestionConfig`.
   - `test_observability_stack_contracts.py`: parses `config.alloy`, `prometheus.yml`, `alerts.yml`, `loki-config.yml`, `tempo-config.yml`, `datasources.yml`, and `rag-operational.json` to assert:
     - Alloy Docker discovery uses an allow-list for `qdrant` and `keycloak` only;
     - `alerts.yml` and `rag-operational.json` reference the exact translated Prometheus series (`api_query_requests_total`, `api_query_errors_total`, `api_query_duration_milliseconds_bucket`, `ingestion_documents_processed_total`, `ingestion_documents_rejected_total`, `ingestion_chunks_created_total`, `up`);
     - Grafana datasources configure bidirectional `trace_id` links (`Loki.derivedFields -> tempo` and `Tempo.tracesToLogsV2 -> loki`) and `GF_AUTH_ANONYMOUS_ENABLED=false`;
     - Loki (`168h`), Tempo (`168h`), and Prometheus (`7d`) retention settings match specification `FR-004`.
3. **Tier 3 — Real-Wire Integration Suite (`tests/integration/test_telemetry_flush.py`)**:
   - Starts an actual in-process gRPC OTLP receiver socket (`grpc.server` implementing OTLP `TraceService`, `MetricsService`, and `LogsService` collectors on an ephemeral localhost port), runs `TelemetryManager` spans, metric increments, and scrubbed error logs, calls `flush_and_shutdown()`, and asserts the actual protobuf payloads arrive over gRPC with correlated `trace_id` and `[REDACTED]` secrets.
   - Verifies flushing against a closed local port completes cleanly within bounded timeout (`< 5s`) without raising.
4. **Tier 4 — Mandatory Live Compose Smoke Gate (Final Implementation Verification)**:
   - Execute `bash scripts/up.sh --ingest`, verify all 9 long-running containers reach `healthy`, execute an authenticated `POST /query`, and query live Prometheus (`/api/v1/query`, `/api/v1/rules`), Alertmanager (`/-/healthy`), Loki (`query_range` by `trace_id` confirming `count == 1` with zero duplicate `api` logs + presence of `qdrant`/`keycloak` labels), Tempo (`/api/traces/<trace_id>`), and Grafana (`/api/datasources` returning `401` anonymous and `200` authenticated + `/api/search` returning `rag-operational-overview`).
   - Execute `bash scripts/up.sh --core-only --ingest` after tearing down observability containers and verify core-only readiness, batch exit code `0`, and `POST /query` `200 OK`.

---

## Complexity Tracking

No constitutional violations exist. Key architectural trade-offs are recorded below for clarity:

| Decision / Pattern | Why Needed | Simpler Alternative Rejected Because |
| :--- | :--- | :--- |
| **Grafana Alloy unified collector + Docker label allow-list** | Collects OTLP (traces/metrics/logs) from Python services and container stdout logs from `qdrant`/`keycloak` in one binary while guaranteeing zero duplicate `api`/`ingestion` logs. | Running standalone OTel Collector leaves `qdrant`/`keycloak` logs uncollected unless a second agent (Promtail) is added; scraping all containers duplicates OTLP app logs. |
| **Hybrid Prometheus remote-write + active `scrape_configs`** | Remote-write captures push metrics from short-lived `ingestion` runs before process exit, while active scraping produces `up` series for `up == 0` availability alerts. | Scrape-only misses ephemeral batch runs; remote-write-only produces no `up` metric for collector/backend health alerts. |
| **Compose `observability` profile enabled by default in `scripts/up.sh`** | Launches the complete stack in one command by default (`ADR 0017`) while letting `--core-only` skip all 6 observability containers cleanly from a single Compose file. | Maintaining two separate Compose files duplicates service definitions and drifts across contract tests. |
