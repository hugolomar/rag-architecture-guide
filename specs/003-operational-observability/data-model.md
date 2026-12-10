# Data Model & Telemetry Schemas: Operational Observability and Telemetry Stack

**Feature**: `003-operational-observability`  
**Date**: 2026-12-10  
**Scope**: Configuration models, OpenTelemetry resource/correlation schemas, span hierarchy, metric catalog, structured log contract, and alert rule definitions. *(Pure domain models in `src/domain/` remain untouched.)*

---

## 1. Runtime & Batch Configuration Models

### `APISettings` (`src/api/config.py`)
Extends `SharedVectorSettings`. Updated telemetry fields:

| Field | Type | Python Default | Container / `.env` Value | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `otel_exporter_otlp_endpoint` | `str` | `""` | `http://alloy:4317` | OTLP gRPC collector endpoint (`""` disables network export in isolated unit/contract tests). |
| `otel_service_name` | `str` | `"rag-query-api"` | `rag-query-api` | OpenTelemetry `service.name` resource attribute. |
| `otel_export_timeout_seconds` | `float` | `2.0` (`ge=0.1, le=10.0`) | `2.0` | Bounded export and `force_flush()` timeout per telemetry provider. |

### `IngestionConfig` (`src/ingestion/config.py`)
Extends `SharedVectorSettings`. Updated telemetry fields:

| Field | Type | Python Default | Container / `.env` Value | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `otel_exporter_otlp_endpoint` | `str` | `""` | `http://alloy:4317` | OTLP gRPC collector endpoint (`""` disables network export in isolated unit tests; replaces legacy `:4318` default). |
| `otel_service_name` | `str` | `"rag-ingestion"` | `rag-ingestion` | OpenTelemetry `service.name` resource attribute. |
| `otel_export_timeout_seconds` | `float` | `2.0` (`ge=0.1, le=10.0`) | `2.0` | Bounded export and `force_flush()` timeout on batch termination. |

---

## 2. OpenTelemetry Resource & Correlation Contract

Every signal (trace span, metric stream, OTLP log record) emitted by `TelemetryManager` carries:

### Resource Attributes
- `service.name`: `"rag-query-api"` | `"rag-ingestion"` (mapped to `service_name` in Loki and `job` / `service_name` in Prometheus)
- `service.version`: `"0.1.0"`
- `run_id`: `"run-<8-hex>"` (unique batch run ID for ingestion; service instance ID for API)

### Signal Correlation Identifiers
| Identifier | Format | Emitted By | Presence Rule |
| :--- | :--- | :--- | :--- |
| `trace_id` | 32-char lowercase hex (`[0-9a-f]{32}`) | `api`, `ingestion` | Mandatory on all spans, audit logs, and logs emitted inside an active span. |
| `span_id` | 16-char lowercase hex (`[0-9a-f]{16}`) | `api`, `ingestion` | Mandatory on all spans, audit logs, and logs emitted inside an active span. |
| `request_id` | Non-empty string (`X-Request-ID` or generated UUID) | `api` | Mandatory on `api.query` root span and all `query.audit` log records. |
| `run_id` | `run-<hex>` | `api`, `ingestion` | Mandatory on all JSON logs, ingestion spans, and ingestion counter data points. |
| `user_id` | Opaque subject identifier (`sub` claim) | `api` | Present on `api.query` span and `query.audit` log **only** after successful OIDC token validation. |

---

## 3. Distributed Trace Span Hierarchy & Attribute Allow-List

All spans set `record_exception=False` so third-party exceptions never dump raw unscrubbed text; errors record `Status(StatusCode.ERROR, detail)` plus a scrubbed `"exception"` event (`exception.type`, `exception.message` passed through `mask_sensitive_data()`).

### Runtime Plane (`service.name = "rag-query-api"`)
1. **`api.query`** (Root span per `POST /query`)
   - Allowed attributes: `request_id` (`str`), `top_k` (`int`), `http.status_code` (`int`), `user_id` (`str`, post-auth), `behavior` (`str`, on 200), `citation_count` (`int`, on 200), `error_code` (`str`, on error), `latency_ms` (`float`).
2. **`query.identity_validation`** (Child span)
   - Allowed attributes: `entitled` (`bool`), `group_count` (`int`).
3. **`query.retrieval`** (Child span — skipped when `deny_access` short-circuits)
   - Allowed attributes: `top_k` (`int`), `candidate_count` (`int`), `doc_ids` (`list[str]`).
4. **`query.generation`** (Child span — skipped when `deny_access` or empty-evidence `abstain` short-circuits)
   - Allowed attributes: `behavior` (`str`), `citation_count` (`int`).

### Data Plane (`service.name = "rag-ingestion"`)
1. **`ingestion.run`** (Root span per batch CLI invocation)
   - Child spans (sharing `trace_id` with `ingestion.run`):
     - **`ingestion.manifest.validate`**: `run_id`, `stage="manifest.validate"`, `total_records`, `active_records`, `archived_records`
     - **`ingestion.document.parse`**: `run_id`, `stage="document.parse"`, `parsed_count`
     - **`ingestion.document.chunk`**: `run_id`, `stage="document.chunk"`, `chunks_count`
     - **`ingestion.embeddings.compute`**: `run_id`, `stage="embeddings.compute"`, `vectorized_count`
     - **`ingestion.storage.upsert`**: `run_id`, `stage="storage.upsert"`, `points_upserted`

### Strictly Prohibited Attributes (Zero-Leak Invariant)
- Raw `Authorization` / `Bearer` tokens, API keys, passwords, client secrets
- Raw user `query` text or synthesized `answer` text
- Direct personal identifiers (names, email addresses)
- Document body text or chunk text excerpts

---

## 4. Operational Metrics Catalog & Prometheus Mapping

| OTel Instrument Name | Type | Unit | Attributes / Labels | Translated Prometheus Series |
| :--- | :--- | :--- | :--- | :--- |
| `api.query.requests` | Counter | `"1"` | `status_code`, `behavior` (opt), `error_code` (opt) | `api_query_requests_total` |
| `api.query.errors` | Counter | `"1"` | `status_code`, `error_code` (opt) | `api_query_errors_total` |
| `api.query.duration` | Histogram | `"ms"` | `status_code`, `behavior` (opt), `error_code` (opt) | `api_query_duration_milliseconds_bucket`, `_sum`, `_count` |
| `ingestion.documents.processed` | Counter | `"1"` | `run_id` | `ingestion_documents_processed_total` |
| `ingestion.documents.rejected` | Counter | `"1"` | `run_id` | `ingestion_documents_rejected_total` |
| `ingestion.chunks.created` | Counter | `"1"` | `run_id` | `ingestion_chunks_created_total` |
| `up` *(Prometheus native scrape)* | Gauge | — | `job`, `instance` | `up` |

---

## 5. Structured Log Record Schema (Stdout JSON & OTLP Logs)

Every application log event contains:
- Mandatory fields: `timestamp` (UTC ISO-8601), `level` (`INFO` | `WARNING` | `ERROR` | `DEBUG`), `run_id`, `stage`, `message` (scrubbed via `mask_sensitive_data()`).
- Optional correlation & operational metadata fields (when present): `trace_id`, `span_id`, `request_id`, `user_id` (opaque `sub`), `groups` (`list[str]`), `behavior`, `latency_ms`, `status_code`, `error_code`, `doc_count`, `chunks_indexed`, `active_count`, `archived_count`.
- Infrastructure container logs (`qdrant`, `keycloak`) collected via Grafana Alloy carry stream labels `service_name` (`"qdrant"` | `"keycloak"`) and `container` (`"rag-qdrant"` | `"rag-keycloak"`).

---

## 6. Operational Alert Rules Model (`docker/observability/prometheus/alerts.yml`)

| Alert Name | Expression (PromQL) | `for` Window | Severity | Meaning |
| :--- | :--- | :--- | :--- | :--- |
| `QueryApiHigh5xxErrorRate` | `(sum(rate(api_query_errors_total{status_code=~"5.."}[5m])) or vector(0)) / clamp_min(sum(rate(api_query_requests_total[5m])), 1e-9) > 0.05 and sum(rate(api_query_requests_total[5m])) > 0` | `2m` | `critical` | HTTP 5xx error rate exceeds 5% sustained for 2 minutes. |
| `QueryApiHighP95Latency` | `histogram_quantile(0.95, sum by (le) (rate(api_query_duration_milliseconds_bucket[5m]))) > 5000` | `2m` | `warning` | `/query` P95 latency exceeds 5,000 ms (50% of 10s budget) sustained for 2 minutes. |
| `ObservabilityOrInfraTargetDown` | `up == 0` | `1m` | `critical` | A scraped operational or infrastructure target (`alloy`, `loki`, `tempo`, `alertmanager`, `prometheus`, `qdrant`) is unreachable for 1 minute. |
