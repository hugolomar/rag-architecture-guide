# Operational & Interface Contracts: Operational Observability Stack

**Feature**: `003-operational-observability`  
**Date**: 2026-12-10

> **HTTP API Note**: The public Query API HTTP contract (`specs/002-query-api/contracts/openapi.yaml`) is **unchanged** (`POST /query` already returns `trace_id` and `latency_ms`, and `GET /healthz` remains process liveness only). This contract governs the telemetry transport, Compose topology, Grafana provisioning, alert rules, and CLI startup interfaces introduced in `003`.

---

## 1. Docker Compose Observability Service Contract (`docker/docker-compose.yml`)

All six observability services MUST belong to `profiles: ["observability"]`, specify an explicit pinned image tag (no `latest`), declare an explicit `mem_limit`, and expose a deterministic `healthcheck`.

| Service | Pinned Image | Container Name | Host → Container Ports | `mem_limit` | Persistent Volume (7d Retention) | Healthcheck Probe |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `alloy` | `grafana/alloy:v1.5.1` | `rag-alloy` | `4317:4317` (OTLP gRPC), `12345:12345` (UI/metrics) | `512m` | *(stateless collector; mounts `/var/run/docker.sock:/var/run/docker.sock:ro`)* | `/-/ready` on `:12345` |
| `prometheus` | `prom/prometheus:v2.55.1` | `rag-prometheus` | `9090:9090` | `512m` | `prometheus_data:/prometheus` | `/-/healthy` on `:9090` |
| `alertmanager` | `prom/alertmanager:v0.27.0` | `rag-alertmanager` | `9093:9093` | `128m` | *(stateless local router)* | `/-/healthy` on `:9093` |
| `loki` | `grafana/loki:3.3.2` | `rag-loki` | `3100:3100` | `512m` | `loki_data:/loki` | `/ready` on `:3100` |
| `tempo` | `grafana/tempo:2.6.1` | `rag-tempo` | `3200:3200` *(internal `:4317` from Alloy only)* | `512m` | `tempo_data:/var/tempo` | `/ready` on `:3200` |
| `grafana` | `grafana/grafana:11.4.0` | `rag-grafana` | `3000:3000` | `512m` | `grafana_data:/var/lib/grafana` | `/api/health` on `:3000` |

### Container Security & Topology Invariants
1. **Docker Socket Restriction**: `/var/run/docker.sock` MUST appear **only** on `alloy` and MUST carry `:ro` (read-only). No other service in `docker/docker-compose.yml` may mount the Docker socket.
2. **Core Independence (`--core-only`)**: Neither `api` nor `ingestion` may declare `depends_on` referencing any `observability`-profile service, so core services start cleanly when `observability` is disabled.
3. **Application OTLP Wiring**: Both `api` and `ingestion` declare `OTEL_EXPORTER_OTLP_ENDPOINT=${OTEL_EXPORTER_OTLP_ENDPOINT-http://alloy:4317}` (single `-`, preserving an explicit empty `""` passed by `--core-only` to prevent periodic DNS noise against `alloy:4317`) and `OTEL_SERVICE_NAME` (`rag-query-api` / `rag-ingestion`), mapping 1:1 to `APISettings` and `IngestionConfig` fields.
4. **Grafana Mandatory Authentication**: `grafana` sets `GF_AUTH_ANONYMOUS_ENABLED=false`, `GF_SECURITY_ADMIN_USER=${GRAFANA_ADMIN_USER:-admin}`, and `GF_SECURITY_ADMIN_PASSWORD=${GRAFANA_ADMIN_PASSWORD:-}` (no hardcoded default password and no `:?` operator in Compose that would break `--core-only` interpolation when Grafana credentials are unset); `scripts/up.sh` enforces that `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` are non-empty whenever `CORE_ONLY=false`.

---

## 2. Grafana Alloy Routing & De-Duplication Contract (`docker/observability/alloy/config.alloy`)

1. **Application Telemetry (OTLP gRPC `:4317`)**:
   - Receives traces, metrics, and logs from `api` (`rag-query-api`) and `ingestion` (`rag-ingestion`).
   - Exports traces via OTLP gRPC to `tempo:4317`.
   - Exports metrics via `otelcol.exporter.prometheus` → `prometheus.remote_write` to `http://prometheus:9090/api/v1/write`.
   - Exports logs via `otelcol.exporter.otlphttp` to `http://loki:3100/otlp`.
2. **Infrastructure Container Logs (Allow-List Only)**:
   - Discovers Docker containers via `unix:///var/run/docker.sock`.
   - Keeps **only** containers where `__meta_docker_container_label_com_docker_compose_service` matches `^(qdrant|keycloak)$`.
   - Excludes `api`, `ingestion`, and all observability containers so OTLP application logs are never duplicated and collector feedback loops cannot occur.
   - Pushes kept logs to `http://loki:3100/loki/api/v1/push` with label `service_name` (`qdrant` | `keycloak`).

---

## 3. Grafana Provisioning & Cross-Signal Correlation Contract

### Datasource Stable UIDs (`docker/observability/grafana/provisioning/datasources/datasources.yml`)
- **Prometheus**: `uid: prometheus`, `url: http://prometheus:9090`, `isDefault: true`
- **Loki**: `uid: loki`, `url: http://loki:3100`
  - **Loki → Tempo (`derivedFields`)**: Extracts 32-char hex `trace_id` (`"trace_id"\s*:\s*"([0-9a-f]{32})"`) and links directly to `datasourceUid: tempo`.
- **Tempo**: `uid: tempo`, `url: http://tempo:3200`
  - **Tempo → Loki (`tracesToLogsV2`)**: Links to `datasourceUid: loki` with `customQuery: true` filtering Loki streams for the active `${__trace.traceId}` across `rag-query-api` and `rag-ingestion`.

### Baseline Operational Dashboard (`docker/observability/grafana/dashboards/rag-operational.json`)
- Auto-loaded into folder `RAG Operational` (`uid: rag-operational-overview`).
- Panels MUST reference the exact translated Prometheus series defined in [data-model.md](../data-model.md):
  - Query API Request Rate (`api_query_requests_total`)
  - Query API Error Rate (`api_query_errors_total`)
  - Query API P50 / P95 Latency (`api_query_duration_milliseconds_bucket`)
  - Batch Ingestion Totals (`ingestion_documents_processed_total`, `ingestion_documents_rejected_total`, `ingestion_chunks_created_total`)
  - Collector & Target Health (`up`)

---

## 4. Startup Script CLI Contract (`scripts/up.sh`)

```text
Usage: bash scripts/up.sh [--ingest] [--core-only]
```

| Invocation | Services Started | Ingestion Behavior | Required `.env` Variables |
| :--- | :--- | :--- | :--- |
| `bash scripts/up.sh` | Core (`qdrant`, `keycloak`, `api`) + Observability (`alloy`, `prometheus`, `alertmanager`, `loki`, `tempo`, `grafana`) | Runs `ingestion` only if Qdrant collection has `0` points | `GEMINI_API_KEY`, `KEYCLOAK_ADMIN`, `KEYCLOAK_ADMIN_PASSWORD`, `KEYCLOAK_DEV_USER_PASSWORD`, `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD` |
| `bash scripts/up.sh --ingest` | Core + Observability | Forces batch `ingestion` run (flushing telemetry to `alloy`) | Same as default |
| `bash scripts/up.sh --core-only` | Core only (`qdrant`, `keycloak`, `api`) with `OTEL_EXPORTER_OTLP_ENDPOINT=""` | Runs `ingestion` only if Qdrant collection has `0` points | Core variables (`GEMINI_API_KEY`, Keycloak vars; Grafana vars not required) |
| `bash scripts/up.sh --core-only --ingest` | Core only with `OTEL_EXPORTER_OTLP_ENDPOINT=""` | Forces batch `ingestion` run (cleanly disables OTLP export; non-blocking 2s resilience still guards live Alloy outages) | Core variables |
