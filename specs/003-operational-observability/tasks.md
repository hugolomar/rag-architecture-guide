# Tasks: Operational Observability and Telemetry Stack

**Input**: Design documents from `/specs/003-operational-observability/`  
**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/telemetry-signals.md](contracts/telemetry-signals.md), [quickstart.md](quickstart.md)

**Tests**: Explicitly requested across all 3 automated tiers (`tests/unit/`, `tests/contract/`, `tests/integration/`) plus a mandatory live Docker Compose smoke gate (`quickstart.md`).

**Engineering Standards (apply to every Python and test task)**:
- Strict typing (`mypy --strict`) and Ruff compliance (`ruff check .`, `ruff format --check .`).
- PEP 257 Google-style docstrings on all public modules, classes, and functions.
- Module-level `pytestmark` tier markers (`unit`, `contract`, `integration`), `pytest.raises(..., match=...)`, and metric delta assertions (not existence-only checks).
- Zero legalistic/governance noise (`Constitution Article X`, `FR-XXX`, `USX`, `ADR XXXX`) inside production code, Dockerfiles, or test names/docstrings.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: User story label (`US1`–`US5`, present on user story phases only)

---

## Phase 1: Setup (Dependencies & Container Defaults)

**Purpose**: Lock the OTLP gRPC exporter dependency and align environment/container defaults before modifying application telemetry code.

- [X] T001 Add `opentelemetry-exporter-otlp-proto-grpc>=1.28` to `pyproject.toml` and lock dependencies via `uv lock && uv sync --frozen` (updating `uv.lock`)
- [X] T002 [P] Add `OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4317`, `GRAFANA_ADMIN_USER=admin`, and `GRAFANA_ADMIN_PASSWORD=change-me-grafana-admin` placeholders to `.env.example`
- [X] T003 [P] Align container default `OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4317` in `docker/Dockerfile.api` and fix legacy `:4318` endpoint to `OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4317` in `docker/Dockerfile.ingestion`

---

## Phase 2: Foundational (Settings & Shared Telemetry Core)

**Purpose**: Establish shared settings contracts and upgrade `TelemetryManager` so all user stories build on a single correlated, scrubbed, timeout-bounded OTLP emitter.

**⚠️ CRITICAL**: Must complete before User Story phases begin.

- [X] T004 [P] Update `APISettings` in `src/api/config.py`: set `otel_exporter_otlp_endpoint: str = ""` default and add `otel_export_timeout_seconds: float = Field(default=2.0, ge=0.1, le=10.0)` with `AliasChoices("OTEL_EXPORT_TIMEOUT_SECONDS", "otel_export_timeout_seconds")`
- [X] T005 [P] Update `IngestionConfig` in `src/ingestion/config.py`: replace legacy `"http://localhost:4318"` default on `otel_exporter_otlp_endpoint` with `""` and add `otel_export_timeout_seconds: float = Field(default=2.0, ge=0.1, le=10.0)` with `AliasChoices("OTEL_EXPORT_TIMEOUT_SECONDS", "otel_export_timeout_seconds")`
- [X] T006 Upgrade `TelemetryManager` in `src/adapters/telemetry/otel_emitter.py`: add OTLP gRPC `LoggerProvider` + `BatchLogRecordProcessor` + `OTLPLogExporter` + `LoggingHandler` alongside `_DynamicStdoutHandler` (`JsonLogFormatter`); enforce bounded `export_timeout_seconds: float = 2.0` (`2000 ms`) on OTLP exporters, batch processors, and `force_flush(timeout_millis=...)` across tracer, meter, and logger providers; rename histogram `api.query.duration_ms` to `api.query.duration` (keeping `unit="ms"`); convert `start_stage_span(stage_name)` in-place to `@contextmanager` returning `Generator[trace.Span]` via `start_as_current_span(span_name, record_exception=False)`; and auto-inject active span `trace_id` (32-hex) and `span_id` (16-hex) in `log()` when not already supplied

**Checkpoint**: Shared OTLP traces/metrics/logs core and settings are ready; user story work can proceed.

---

## Phase 3: User Story 1 - End-to-End Telemetry Collection and Zero-Loss Batch Delivery (Priority: P1) 🎯 MVP

**Goal**: Deliver live, correlated OTLP traces, operational metrics, and structured logs from both `api` and ephemeral `ingestion` (with guaranteed flush on exit), plus allow-listed `qdrant`/`keycloak` container stdout logs via Grafana Alloy into Prometheus, Loki, and Tempo with zero duplicate app logs.

**Independent Test**: Run unit tests for CLI/orchestrator/telemetry span correlation and run the real localhost gRPC OTLP receiver integration test in `tests/integration/test_telemetry_flush.py` confirming traces, metric deltas, and logs arrive over gRPC on `flush_and_shutdown()`.

### Implementation for User Story 1

- [X] T007 [P] [US1] Pass `otlp_endpoint=config.otel_exporter_otlp_endpoint` and `export_timeout_seconds=config.otel_export_timeout_seconds` into `TelemetryManager` in `src/ingestion/cli.py` (preserving exit codes `0`–`4` and `try...finally` flush) and in the fallback constructor in `src/ingestion/pipeline.py`
- [X] T008 [P] [US1] Pass `export_timeout_seconds=settings.otel_export_timeout_seconds` in `build_telemetry_manager()` and inject `tracer=telemetry_manager.tracer` into `QueryOrchestrator` in `src/api/dependencies.py`
- [X] T009 [US1] Add optional `tracer: trace.Tracer | None = None` to `QueryOrchestrator.__init__` in `src/orchestration/query_orchestrator.py` and emit child spans `query.identity_validation` (`entitled`, `group_count`), `query.retrieval` (`top_k`, `candidate_count`, `doc_ids`), and `query.generation` (`behavior`, `citation_count`) with `record_exception=False`, setting `span.set_status(Status(StatusCode.ERROR))` on failing child spans before re-raising (without raw exception text) and zero raw query or chunk body text
- [X] T010 [P] [US1] Create `docker/observability/alloy/config.alloy` with `otelcol.receiver.otlp` on `0.0.0.0:4317`, `otelcol.processor.batch`, exporters to Tempo (`tempo:4317`), Prometheus (`otelcol.exporter.prometheus` → `prometheus.remote_write` at `http://prometheus:9090/api/v1/write`), and Loki (`otelcol.exporter.otlphttp` at `http://loki:3100/otlp`), plus `discovery.docker` (`unix:///var/run/docker.sock`) + `discovery.relabel` allow-list keeping only containers where `com.docker.compose.project` matches `^rag-pipeline$` AND `com.docker.compose.service` matches `^(qdrant|keycloak)$` → `loki.source.docker` → `loki.write` (`http://loki:3100/loki/api/v1/push`) labeled with `service_name`
- [X] T011 [P] [US1] Create `docker/observability/loki/loki-config.yml` (Loki 3.x single-node TSDB schema, native `/otlp` ingestion, `limits_config.retention_period: 168h` with compactor retention enabled) and `docker/observability/tempo/tempo-config.yml` (OTLP gRPC `:4317` receiver, local storage `/var/tempo`, `compactor.compaction.block_retention: 168h`)
- [X] T012 [P] [US1] Create `docker/observability/prometheus/prometheus.yml` configuring `alerting.alertmanagers` (`alertmanager:9093`), `rule_files: ["/etc/prometheus/alerts.yml"]`, and 15s `scrape_configs` for `prometheus:9090`, `alloy:12345`, `alertmanager:9093`, `loki:3100`, `tempo:3200`, and `qdrant:6333`

### Tests for User Story 1

- [X] T013 [P] [US1] Update `tests/unit/test_telemetry.py`: convert `test_telemetry_manager_starts_stage_span_with_attributes` to `with mgr.start_stage_span(...) as span:`, assert nested `start_stage_span` blocks share one root `trace_id`, assert `log()` auto-populates `trace_id`/`span_id` inside an active span, and update metric assertion to `api.query.duration` with counter/histogram delta verification
- [X] T014 [P] [US1] Update `tests/unit/test_cli.py` (assert `otlp_endpoint` and `export_timeout_seconds` passed to `TelemetryManager`), `tests/unit/test_api_dependencies.py` (update endpoint fixture to `http://alloy:4317` and assert `tracer` passed to `QueryOrchestrator`), and `tests/unit/test_query_orchestrator.py` (assert `query.identity_validation`, `query.retrieval`, and `query.generation` child spans and metadata-only attributes)
- [X] T015 [US1] Upgrade `tests/integration/test_telemetry_flush.py` (`pytestmark = pytest.mark.integration`) to start a real in-process localhost gRPC OTLP server (`TraceService`, `MetricsService`, `LogsService`) and assert real protobuf trace spans, `api.query.duration`/ingestion metric deltas, and correlated structured logs arrive over gRPC upon `flush_and_shutdown()`

**Checkpoint**: End-to-end OTLP wire delivery, batch parent-child trace correlation, and collector/backend configs are verified.

---

## Phase 4: User Story 2 - Cross-Signal Operational Diagnosis and Pre-Provisioned Dashboards (Priority: P1)

**Goal**: Auto-provision Grafana with Prometheus, Loki, and Tempo datasources, bidirectional `trace_id` navigation (Loki ↔ Tempo), and a baseline operational dashboard requiring zero manual UI setup.

**Independent Test**: Contract tests validate datasource UIDs, bidirectional `trace_id` link definitions, and exact PromQL metric names in the dashboard JSON; live smoke gate verifies Grafana loads all 3 datasources and `rag-operational-overview` automatically on startup.

- [X] T016 [P] [US2] Create `docker/observability/grafana/provisioning/datasources/datasources.yml` defining `prometheus` (`uid: prometheus`, `isDefault: true`), `loki` (`uid: loki`, `derivedFields` regex `"trace_id"\s*:\s*"([0-9a-f]{32})"` → `datasourceUid: tempo`), and `tempo` (`uid: tempo`, `tracesToLogsV2` → `datasourceUid: loki` querying `${__trace.traceId}`)
- [X] T017 [P] [US2] Create `docker/observability/grafana/provisioning/dashboards/dashboards.yml` (provider loading `/var/lib/grafana/dashboards` into folder `RAG Operational`) and `docker/observability/grafana/dashboards/rag-operational.json` (`uid: rag-operational-overview`) with panels for `api_query_requests_total`, `api_query_errors_total`, `api_query_duration_milliseconds_bucket` (P50/P95), `ingestion_documents_processed_total`, `ingestion_documents_rejected_total`, `ingestion_chunks_created_total`, and `up`

**Checkpoint**: Grafana provisioning artifacts are complete and aligned with translated Prometheus series.

---

## Phase 5: User Story 3 - Governed Data Hygiene and Privacy Preservation (Priority: P1)

**Goal**: Guarantee that credentials, raw bearer tokens, API keys, URL query keys, direct PII, raw user query text, and restricted document body text never leak into stdout logs, OTLP logs, or trace spans.

**Independent Test**: Unit tests assert that synthetic bearer tokens, `password=`, `api_key=`, `?key=`, `x-api-key`, raw query text, and restricted chunk text are redacted or absent across stdout JSON, OTLP `InMemoryLogRecordExporter` records, and span attributes/events.

- [X] T018 [US3] Add `_ScrubbingLogFilter` on `self.logger` and expand `SENSITIVE_PATTERNS` in `src/adapters/telemetry/otel_emitter.py` (covering `?key=...`/`&api_key=...` query params and `x-api-key`/`Authorization` headers) so all `LogRecord` messages and string extra fields are scrubbed before reaching both `JsonLogFormatter` (stdout) and OTLP `LoggingHandler`, and ensure scrubbed span error events across `src/ingestion/cli.py` and `src/api/routes/query.py`
- [X] T019 [P] [US3] Add data-hygiene unit tests in `tests/unit/test_telemetry.py` and `tests/unit/test_query_orchestrator.py` asserting zero raw bearer tokens, `?key=` params, `x-api-key` headers, passwords, raw user query text, or chunk body text appear in stdout JSON, OTLP `InMemoryLogRecordExporter` payloads, or span attributes/events, and extend `tests/contract/test_query_api_telemetry_contract.py` to assert raw user query text exclusion and `api.query.duration` histogram delta at the FastAPI boundary

**Checkpoint**: Defense-in-depth scrubbing and metadata-only operational telemetry are verified across all signal channels.

---

## Phase 6: User Story 4 - Single-Command Startup with Lightweight Core Escape (Priority: P2)

**Goal**: Launch core + full operational observability by default in `bash scripts/up.sh` (preserving `--ingest`), and support `--core-only` to launch only core services with `OTEL_EXPORTER_OTLP_ENDPOINT=""` and no Grafana credential blocker.

**Independent Test**: Contract tests in `tests/contract/test_docker_compose_contracts.py` enforce all Compose topology, security, pinning, and env-parity invariants; live smoke gate verifies both `bash scripts/up.sh --ingest` and `bash scripts/up.sh --core-only --ingest`.

- [X] T020 [US4] Update `docker/docker-compose.yml` (depends on `T010`–`T012`, `T016`–`T017`, `T023`): wire `OTEL_EXPORTER_OTLP_ENDPOINT=${OTEL_EXPORTER_OTLP_ENDPOINT-http://alloy:4317}` (single `-`, preserving `""`) and `OTEL_SERVICE_NAME` on `api` and `ingestion` (with no `depends_on` referencing observability services); add the 6 pinned services under `profiles: ["observability"]` (`grafana/alloy:v1.5.1`, `prom/prometheus:v2.55.1` with `--web.enable-remote-write-receiver` and `--storage.tsdb.retention.time=7d`, `prom/alertmanager:v0.27.0`, `grafana/loki:3.3.2`, `grafana/tempo:2.6.1`, `grafana/grafana:11.4.0`) with exact ports, `mem_limit`, healthchecks, named volumes (`prometheus_data`, `loki_data`, `tempo_data`, `grafana_data`), `/var/run/docker.sock:/var/run/docker.sock:ro` strictly on `alloy`, and Grafana auth (`GF_AUTH_ANONYMOUS_ENABLED=false`, `GF_SECURITY_ADMIN_USER=${GRAFANA_ADMIN_USER:-admin}`, `GF_SECURITY_ADMIN_PASSWORD=${GRAFANA_ADMIN_PASSWORD:-}`)
- [X] T021 [US4] Update `scripts/up.sh` to start `--profile observability` by default (validating `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` when `CORE_ONLY=false`), add `--core-only` (omitting `--profile observability`, exporting `OTEL_EXPORTER_OTLP_ENDPOINT=""`, compatible with `--ingest`), and print active observability endpoints on completion
- [X] T022 [P] [US4] Extend `tests/contract/test_docker_compose_contracts.py` (`pytestmark = pytest.mark.contract`) to assert pinned non-`latest` image tags, explicit `mem_limit`, healthchecks, `profiles: ["observability"]`, `/var/run/docker.sock:ro` restricted strictly to `alloy`, zero `depends_on` from `api`/`ingestion` to observability services, `GF_AUTH_ANONYMOUS_ENABLED=false` with no hardcoded Grafana password, single-`-` OTLP endpoint interpolation, and `.env.example` ↔ Compose ↔ `APISettings`/`IngestionConfig` parity

**Checkpoint**: Single-command default startup and `--core-only` lightweight escape are wired and contract-tested.

---

## Phase 7: User Story 5 - Operational Alerting and Non-Blocking Resilience (Priority: P2)

**Goal**: Load concrete Prometheus alert rules routed to Alertmanager (`5xx > 5% / 2m`, `P95 > 5s / 2m`, `up == 0 / 1m`) and prove collector outages never crash or stall application processes beyond bounded 2s timeouts.

**Independent Test**: Static contract tests validate alert rules, PromQL series names, retention configs, and Alloy allow-list; unit and integration tests prove flushing against a closed local OTLP port completes in `< 5s` with a non-fatal warning and zero unhandled exceptions.

- [X] T023 [P] [US5] Create `docker/observability/prometheus/alerts.yml` (`QueryApiHigh5xxErrorRate` > 5% for `2m`, `QueryApiHighP95Latency` > 5000ms on `api_query_duration_milliseconds_bucket` for `2m`, `ObservabilityOrInfraTargetDown` `up == 0` for `1m`) and `docker/observability/alertmanager/alertmanager.yml` with local grouping/routing
- [X] T024 [P] [US5] Create `tests/contract/test_observability_stack_contracts.py` (`pytestmark = pytest.mark.contract`) validating `docker/observability/alloy/config.alloy` (`^(qdrant|keycloak)$` allow-list excluding `api`/`ingestion`), `alerts.yml` and `rag-operational.json` metric series parity against `TelemetryManager` instruments, `datasources.yml` bidirectional `trace_id` correlation, and 7-day (`7d`/`168h`) retention across Prometheus, Loki, and Tempo
- [X] T025 [P] [US5] Add collector-unreachable non-blocking resilience tests in `tests/unit/test_telemetry.py` and `tests/integration/test_telemetry_flush.py` verifying that exporting and calling `flush_and_shutdown()` against an unreachable closed local OTLP port emits a non-fatal warning to `stderr` and finishes within bounded timeout (`< 5s`) without raising unhandled exceptions

**Checkpoint**: Alerting rules, stack configuration contracts, and non-blocking resilience are verified.

---

## Phase 8: Polish, Documentation & Mandatory Verification Gate

**Purpose**: Synchronize top-level docs and execute all automated quality gates plus the mandatory live Docker Compose smoke gate from `quickstart.md`.

- [X] T026 [P] Update `README.md` to mark ADR 0011 and ADR 0012 (Grafana Alloy + Prometheus/Alertmanager/Loki/Tempo/Grafana) as implemented, keep ADR 0013 / Langfuse as deferred to `004`, and document `bash scripts/up.sh --core-only`
- [X] T027 Run full automated quality gates (`bash scripts/check.sh` covering `ruff`, `mypy --strict`, `lint-imports`, unit/contract/suite-integrity tests, plus `uv run pytest tests/integration`) and resolve any failures or typing/lint diagnostics
- [X] T028 Execute mandatory live Compose smoke verification from `specs/003-operational-observability/quickstart.md`: run `bash scripts/up.sh --ingest`, verify all 9 long-running containers reach `healthy`, send an authenticated `POST /query`, validate live Prometheus series (`api_query_requests_total`, `api_query_duration_milliseconds_count`, `ingestion_chunks_created_total`) and `/api/v1/rules` (`health: ok`), Alertmanager `/-/healthy`, Loki `trace_id` log (`count == 1`, zero duplicate `api` logs, plus `qdrant`/`keycloak` labels), Tempo `/api/traces/<trace_id>` child spans, and Grafana (`401` anonymous, `200` authenticated, `rag-operational-overview` loaded); then tear down observability containers and verify `bash scripts/up.sh --core-only --ingest` reaches core-only readiness with ingestion exit code `0` and `POST /query` `200 OK`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup)**: No dependencies — start immediately (`T001` first, `T002`/`T003` parallel).
- **Phase 2 (Foundational)**: Depends on `T001` — `T004`/`T005` parallel, then `T006` (`TelemetryManager`). **Blocks all User Stories.**
- **Phase 3 (US1 — P1 MVP)**, **Phase 4 (US2 — P1)**, **Phase 5 (US3 — P1)**: Depend on Phase 2 completion. Config files (`T010`–`T012`, `T016`–`T017`) can be authored in parallel with Python wiring (`T007`–`T009`, `T018`).
- **Phase 6 (US4 — P2)** & **Phase 7 (US5 — P2)**: `T020` (Compose) depends on config files (`T010`–`T012`, `T016`–`T017`, `T023`); `T021` (`scripts/up.sh`) depends on `T020`; contract tests (`T022`, `T024`) depend on their target YAML/JSON/Alloy files.
- **Phase 8 (Polish & Verification Gate)**: Depends on all prior phases (`T027` automated gates → `T028` live Compose smoke gate).

### Parallel Opportunities

- **Setup**: `T002` (`.env.example`) and `T003` (`Dockerfile.api` + `Dockerfile.ingestion`) in parallel.
- **Foundational**: `T004` (`src/api/config.py`) and `T005` (`src/ingestion/config.py`) in parallel.
- **Observability Configs (US1/US2/US5)**: `T010` (`config.alloy`), `T011` (`loki`/`tempo`), `T012` (`prometheus.yml`), `T016` (`datasources.yml`), `T017` (`dashboards`), and `T023` (`alerts.yml`/`alertmanager.yml`) touch completely separate files and can be written in parallel.
- **Unit & Contract Tests**: `T013`, `T014`, `T019`, `T022`, `T024`, and `T025` can be parallelized once their target files exist.

---

## Implementation Strategy

1. **MVP Increment (Phases 1–3)**: Complete dependencies, settings, `TelemetryManager` OTLP gRPC core, API/ingestion span correlation, Alloy/Loki/Tempo/Prometheus configs, and the real-wire gRPC integration test (`T001`–`T015`).
2. **Full P1 Visibility & Hygiene (Phases 4–5)**: Add Grafana provisioning/dashboard (`T016`–`T017`) and `_ScrubbingLogFilter` + expanded secret patterns (`T018`–`T019`).
3. **P2 Operational Readiness (Phases 6–7)**: Wire Compose profiles, `scripts/up.sh` (`--core-only`), Prometheus alert rules, Alertmanager, contract suites, and collector-down resilience tests (`T020`–`T025`).
4. **Final Verification Gate (Phase 8)**: Sync `README.md`, pass `scripts/check.sh` + `tests/integration`, and execute the live Compose smoke gate (`T026`–`T028`).
