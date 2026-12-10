# Technical Research & Decisions: Operational Observability and Telemetry Stack

**Feature**: `003-operational-observability`  
**Date**: 2026-12-10  
**Related Governance**: Constitution Articles 13 & 14, ADR 0011, ADR 0012 (Amended 2026-12-09), ADR 0017

---

## 1. Unified OTLP Transport Protocol and Endpoint Resolution

- **Decision**: Standardize all application OTLP telemetry export (traces, metrics, and logs) on **OTLP/gRPC (`:4317`)** targeting `http://alloy:4317` inside Docker Compose, using `opentelemetry-exporter-otlp-proto-grpc>=1.28` (matching the locked `opentelemetry-sdk` 1.45.x series). Set the Python settings default (`APISettings.otel_exporter_otlp_endpoint` and `IngestionConfig.otel_exporter_otlp_endpoint`) to `""` (in-process disabled unless configured via environment), while setting `OTEL_EXPORTER_OTLP_ENDPOINT=http://alloy:4317` in `Dockerfile.api`, `Dockerfile.ingestion`, `docker/docker-compose.yml`, and `.env.example` (or `http://localhost:4317` for host-local overrides).
- **Rationale**:
  1. Resolves the existing port/protocol mismatch where `Dockerfile.ingestion` and `IngestionConfig` defaulted to `:4318` (HTTP) while `src/adapters/telemetry/otel_emitter.py` imported `.proto.grpc` exporters (`:4317`), and fixes the omission in `src/ingestion/cli.py` where `otlp_endpoint` was not passed to `TelemetryManager`.
  2. Defaulting the Python `BaseSettings` field to `""` ensures unit and HTTP contract tests running in-process without environment overrides never dial `localhost:4317` or stall on gRPC connection timeouts, while container runtimes always inject `http://alloy:4317`.
  3. OTLP/gRPC provides lower serialization overhead and multiplexed streaming across traces, metrics, and logs over a single port (`4317`).
- **Alternatives considered**:
  - *OTLP/HTTP (`:4318`)*: Requires switching existing gRPC importer code in `otel_emitter.py` without functional advantage inside a local container network. Rejected.
  - *Keeping `default="http://localhost:4317"` in Python settings*: Once `opentelemetry-exporter-otlp-proto-grpc` is installed, every unit test constructing `APISettings()` or `IngestionConfig()` without overriding the endpoint would spin up background gRPC export threads targeting an absent local port. Rejected.

---

## 2. OpenTelemetry Logs Export Alongside Stdout JSON

- **Decision**: Extend `TelemetryManager` (`src/adapters/telemetry/otel_emitter.py`) with an OpenTelemetry `LoggerProvider` (`opentelemetry.sdk._logs`), `BatchLogRecordProcessor`, `OTLPLogExporter` (`opentelemetry.exporter.otlp.proto.grpc._log_exporter`), and `LoggingHandler` attached to `self.logger` alongside the existing `_DynamicStdoutHandler` (`JsonLogFormatter`). Attach a `logging.Filter` (`_ScrubbingLogFilter`) directly on `self.logger` before record dispatch so every `LogRecord` message and string extra attribute passes through `mask_sensitive_data()` **before** reaching either stdout or the OTLP `LoggingHandler`.
- **Rationale**:
  1. Preserves newline-delimited JSON on `stdout` (Constitution Article 13) while shipping structured log records with OTel `TraceId`/`SpanId` context and resource attributes (`service.name`, `run_id`) directly over OTLP to Grafana Alloy → Loki.
  2. Filtering at the `Logger` boundary guarantees identical scrubbing for both stdout and OTLP logs, eliminating the risk where `JsonLogFormatter` scrubbed stdout while `LoggingHandler` exported raw `record.msg` or exception strings unscrubbed.
  3. Automatically enriches `TelemetryManager.log()` calls with active span `trace_id` and `span_id` when a span is active in `contextvars`, so both `api` audit logs and `ingestion` stage logs correlate to traces in Tempo.
- **Alternatives considered**:
  - *Scraping `api` and `ingestion` container stdout from Docker*: Vulnerable to losing final log lines from short-lived `ingestion` containers on exit and forces text re-parsing instead of native OTLP log attributes. Rejected.

---

## 3. Parent-Child Span Hierarchy & Exception Scrubbing Across API and Ingestion

- **Decision**:
  1. **Batch Ingestion (`src/ingestion/pipeline.py` & `otel_emitter.py`)**: Fix `TelemetryManager.start_stage_span(stage_name)` directly by converting it into a `@contextmanager` (`Generator[trace.Span]`) backed by `self.tracer.start_as_current_span(span_name, record_exception=False)` instead of introducing a duplicate method. All 6 call sites in `run_ingestion_pipeline` (`ingestion.run` plus its five child stages: `manifest.validate`, `document.parse`, `document.chunk`, `embeddings.compute`, `storage.upsert`) and `tests/integration/test_telemetry_flush.py` already use `with ...start_stage_span(...)`; only the single non-context-manager call in `tests/unit/test_telemetry.py` (`test_telemetry_manager_starts_stage_span_with_attributes`) is updated to `with mgr.start_stage_span(...) as span:`. This binds all stages and logs under a single root `trace_id` with zero API duplication.
  2. **Query API (`src/orchestration/query_orchestrator.py` & `src/api/dependencies.py`)**: Pass an optional `tracer: trace.Tracer | None = None` to `QueryOrchestrator` (defaulting to `trace.get_tracer("rag-query-api")` so `evals/` and existing unit tests require zero changes). Emit child spans under `api.query` for `query.identity_validation`, `query.retrieval`, and `query.generation` with `record_exception=False` and metadata-only attributes (`entitled`, `group_count`, `top_k`, `candidate_count`, `doc_ids`, `behavior`, `citation_count`) — **never** recording raw user query text, bearer tokens, PII, or chunk body text.
  3. **Exception Hygiene**: Expand `SENSITIVE_PATTERNS` in `otel_emitter.py` to scrub URL query-string keys (`?key=...`, `&api_key=...`) and authorization/API-key headers (`x-api-key`, `Authorization`), and disable automatic unscrubbed `record_exception=True` on all spans, recording scrubbed `exception.message` via `mask_sensitive_data(str(exc))` instead.
- **Rationale**:
  - Previously, `start_span()` in `pipeline.py` did not activate spans in `contextvars`, producing 6 disconnected traces per ingestion run.
  - Python's `asyncio.to_thread` propagates `contextvars.Context` automatically into the worker thread running `QueryOrchestrator.execute_with_context`, so child spans created inside `QueryOrchestrator` attach cleanly to the parent `api.query` span.
  - `.importlinter` allows `opentelemetry.trace` (vendor-neutral API) in `src.orchestration` while keeping `src.domain` 100% pure.
- **Alternatives considered**:
  - *Instrumenting concrete adapters directly instead of `QueryOrchestrator`*: Duplicates span logic across real and mock adapters (e.g., `LiteLLMGenerationAdapter` vs `MockGenerationAdapter`) and misses short-circuited `deny_access` paths. Rejected.

---

## 4. Non-Blocking Collector Resilience and Bounded Flush Timeouts

- **Decision**: Configure explicit bounded timeouts (`export_timeout_seconds: float = 2.0`, i.e., `2000 ms`) on `OTLPSpanExporter`, `OTLPMetricExporter`, `OTLPLogExporter`, batch processors, and `force_flush(timeout_millis=2000)` inside `TelemetryManager.flush_and_shutdown()`. When `force_flush` returns `False` or an exporter raises a transport error because the collector is unreachable (such as in `--core-only` mode or collector restarts), `TelemetryManager` emits a non-fatal warning to `sys.stderr` and completes shutdown without raising unhandled exceptions or blocking `api` requests beyond their 10s budget. Preserve `src/ingestion/cli.py`'s outer `except Exception` → exit code `4` contract for unexpected catastrophic telemetry errors.
- **Rationale**: Default OpenTelemetry Python `force_flush()` timeout is `30,000 ms` per provider (up to 90s across tracer, meter, and logger providers), which would stall container teardown, test suites, and `--core-only --ingest` runs when Alloy is offline. A 2-second bounded timeout guarantees deterministic fast exit while giving local Alloy ample time (<50 ms typical) to drain batches when running.
- **Alternatives considered**:
  - *Failing `ingestion` with exit code `4` whenever Alloy is absent*: Breaks `bash scripts/up.sh --core-only --ingest` (`FR-009`, `FR-011`, `SC-006`). Rejected.

---

## 5. Grafana Alloy Unified Pipeline & Allow-List Infrastructure Log Collection

- **Decision**: Deploy **Grafana Alloy (`grafana/alloy:v1.5.1`)** configured via `docker/observability/alloy/config.alloy` to perform two strictly bounded tasks:
  1. **OTLP Receiver (`otelcol.receiver.otlp`)**: Listen on `0.0.0.0:4317` (gRPC), batch via `otelcol.processor.batch`, and forward:
     - Traces → Tempo (`otelcol.exporter.otlp` → `tempo:4317`)
     - Metrics → Prometheus (`otelcol.exporter.prometheus` → `prometheus.remote_write` → `http://prometheus:9090/api/v1/write`)
     - Logs → Loki (`otelcol.exporter.otlphttp` → `http://loki:3100/otlp`)
  2. **Docker Infrastructure Log Scraper (`discovery.docker` + `discovery.relabel` + `loki.source.docker`)**: Read `/var/run/docker.sock` (`:ro`, mounted **only** on `alloy`) and apply a strict **allow-list** relabel rule keeping only containers in project Compose network whose `com.docker.compose.service` label matches `^(qdrant|keycloak)$`, labeling them with `service_name` (`qdrant` / `keycloak`) and forwarding to `loki.write` (`http://loki:3100/loki/api/v1/push`).
- **Rationale**:
  - An allow-list (`^(qdrant|keycloak)$`) guarantees `api` and `ingestion` containers are never scraped (zero duplicate application logs) and prevents Alloy from feedback-looping its own logs or observability backend stdout logs into Loki.
  - Using Loki 3.x native `/otlp` ingestion preserves structured attributes (`trace_id`, `span_id`, `request_id`, `run_id`, `stage`, `service_name`) without double-JSON wrapping.
- **Alternatives considered**:
  - *Deny-list excluding `api` and `ingestion`*: Ingests noisy logs from `grafana`, `prometheus`, `loki`, `tempo`, and `alloy` itself into Loki. Rejected in favor of strict allow-list.

---

## 6. Hybrid Push + Scrape Metrics in Prometheus & Exact Series Translation

- **Decision**: Deploy **Prometheus (`prom/prometheus:v2.55.1`)** with `--web.enable-remote-write-receiver` and `--storage.tsdb.retention.time=7d`. Combine:
  1. **Remote-Write Push (via Alloy)**: Receives OTLP metrics from `api` and ephemeral `ingestion` runs so short-lived batch counters are never missed between scrape intervals.
  2. **Active Scrape (`scrape_configs` every 15s)**: Scrapes `/metrics` on `alloy:12345`, `prometheus:9090`, `alertmanager:9093`, `loki:3100`, `tempo:3200`, and `qdrant:6333`, producing authoritative `up` time series for collector and service availability alerting (`up == 0` for `1m`).
  - **Verified OTel → Prometheus Series Mapping** (with standard OTel Prometheus translation `add_metric_suffixes = true`, renaming `api.query.duration_ms` → `api.query.duration` with `unit="ms"` per OTel semantic conventions to avoid duplicating the unit in the instrument name):
    - `api.query.requests` (`Counter`, unit `"1"`) → `api_query_requests_total`
    - `api.query.errors` (`Counter`, unit `"1"`) → `api_query_errors_total`
    - `api.query.duration` (`Histogram`, unit `"ms"`) → `api_query_duration_milliseconds_bucket`, `_sum`, `_count`
    - `ingestion.documents.processed` (`Counter`, unit `"1"`) → `ingestion_documents_processed_total`
    - `ingestion.documents.rejected` (`Counter`, unit `"1"`) → `ingestion_documents_rejected_total`
    - `ingestion.chunks.created` (`Counter`, unit `"1"`) → `ingestion_chunks_created_total`
- **Rationale**: Renaming the histogram instrument to `api.query.duration` (with `unit="ms"`) produces clean Prometheus series (`api_query_duration_milliseconds_bucket` instead of `_ms_milliseconds_bucket`), prevents metric naming drift across `alerts.yml` and Grafana dashboard JSON, and ensures `up == 0` alert rules evaluate real scrape targets.
- **Alternatives considered**:
  - *Remote-write only (no `scrape_configs`)*: `up` metric would only exist for `prometheus` itself, making collector/service unavailability alerts (`up == 0`) blind to Alloy, Loki, Tempo, Alertmanager, or Qdrant outages. Rejected.

---

## 7. Storage Persistence (7-Day Retention), Grafana Auth, and Compose Profile Ergonomics

- **Decision**:
  - **Pinned Images & 7-Day Named Volumes**:
    - `prom/prometheus:v2.55.1` → `prometheus_data` (`--storage.tsdb.retention.time=7d`)
    - `grafana/loki:3.3.2` → `loki_data` (`limits_config.retention_period: 168h` + compactor retention enabled)
    - `grafana/tempo:2.6.1` → `tempo_data` (`compactor.compaction.block_retention: 168h`)
    - `prom/alertmanager:v0.27.0` → local grouping/routing configuration (no external SaaS secrets required)
    - `grafana/grafana:11.4.0` → `grafana_data`, mandatory login via `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` from `.env` (`GF_AUTH_ANONYMOUS_ENABLED=false`, validated in `scripts/up.sh` when observability is active, and wired in Compose as `${GRAFANA_ADMIN_PASSWORD:-}` rather than `:?` so `--core-only` never fails Compose interpolation if Grafana credentials are omitted)
  - **Compose Profiles & `scripts/up.sh`**:
    - Assign `profiles: ["observability"]` to `alloy`, `prometheus`, `alertmanager`, `loki`, `tempo`, and `grafana` in `docker/docker-compose.yml`; keep `qdrant`, `keycloak`, and `api` profile-free (core), and keep `ingestion` under `profiles: ["ingestion"]`. Do **not** add `depends_on: alloy` to `api` or `ingestion` so core services start cleanly when `observability` profile is inactive.
    - On `api` and `ingestion`, declare `OTEL_EXPORTER_OTLP_ENDPOINT=${OTEL_EXPORTER_OTLP_ENDPOINT-http://alloy:4317}` (single `-`, not `:-`) so an explicit empty string `""` is preserved.
    - Update `scripts/up.sh` to enable `--profile observability` **by default** (validating `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` when `CORE_ONLY=false`), and add `--core-only` to omit `--profile observability` and pass `OTEL_EXPORTER_OTLP_ENDPOINT=""` to `docker compose` (supporting `--core-only --ingest`). This prevents periodic DNS resolution noise against `alloy:4317` in `--core-only` while preserving non-blocking 2s timeout resilience when Alloy crashes or stops during an observability-enabled run.
- **Rationale**: Satisfies ADR 0017 single-command default startup with full observability while providing a clean, zero-duplication `--core-only` escape hatch in a single `docker-compose.yml`.
- **Alternatives considered**:
  - *Separate `docker-compose.observability.yml` override file*: Splits contract testing across two Compose files and risks drift. Using native Compose `profiles` inside `docker/docker-compose.yml` keeps a single declarative topology.
