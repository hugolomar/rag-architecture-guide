# Quickstart & Validation Guide: Operational Observability Stack

**Feature**: `003-operational-observability`  
**Related Artifacts**: [spec.md](spec.md) · [data-model.md](data-model.md) · [contracts/telemetry-signals.md](contracts/telemetry-signals.md)

---

## 1. Prerequisites & Environment Setup

1. Docker Engine + Docker Compose v2 and Python 3.14 (`uv`) installed locally.
2. Copy `.env.example` to `.env` (if not already present) and ensure all required credentials are set:
   - `GEMINI_API_KEY`
   - `KEYCLOAK_ADMIN`, `KEYCLOAK_ADMIN_PASSWORD`, `KEYCLOAK_DEV_USER_PASSWORD`
   - `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD`

---

## 2. Start the Full Stack (Core + Operational Observability)

Launch core services, all six observability services, conditional batch ingestion, and Keycloak user seeding with a single command:

```bash
bash scripts/up.sh --ingest
```

Expected endpoints once healthy:
- **Query API**: `http://localhost:8000` (`/healthz`, `/docs`)
- **Grafana**: `http://localhost:3000` (login required with `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD`)
- **Prometheus**: `http://localhost:9090`
- **Alertmanager**: `http://localhost:9093`
- **Grafana Alloy UI**: `http://localhost:12345`
- **Loki Readiness**: `http://localhost:3100/ready`
- **Tempo Readiness**: `http://localhost:3200/ready`

---

## 3. End-to-End Live Telemetry Verification

### 3.1 Execute an Authenticated Query & Capture `trace_id`
Obtain a dev user bearer token from Keycloak (`http://localhost:8080/realms/enterprise/protocol/openid-connect/token`, see [002 quickstart](../002-query-api/quickstart.md)) and send a `POST /query` request to `http://localhost:8000/query`. Record the returned 32-character `trace_id`.

### 3.2 Verify Metrics & Alert Rules in Prometheus
1. Query translated application metrics (wait up to 15s for batch export):
   - `curl -fsS 'http://localhost:9090/api/v1/query?query=api_query_requests_total'`
   - `curl -fsS 'http://localhost:9090/api/v1/query?query=api_query_duration_milliseconds_count'`
   - `curl -fsS 'http://localhost:9090/api/v1/query?query=ingestion_chunks_created_total'`
2. Verify all 3 baseline alert rules loaded with `health: "ok"`:
   - `curl -fsS 'http://localhost:9090/api/v1/rules'`
3. Verify Alertmanager readiness:
   - `curl -fsS 'http://localhost:9093/-/healthy'`

### 3.3 Verify Logs & Zero Duplication in Loki
1. Query Loki for the `trace_id` returned by `POST /query`:
   - `curl -fsS -G 'http://localhost:3100/loki/api/v1/query_range' --data-urlencode 'query={service_name="rag-query-api"} |= "<TRACE_ID>"'`
   - **Expected**: Exactly one `query.audit` record per query (zero duplicate stdout-scraped copies), containing `trace_id`, `span_id`, `request_id`, `user_id`, and `behavior`, and **zero** raw bearer tokens, raw user query text, or chunk body text.
2. Query Loki for infrastructure logs (`qdrant`, `keycloak`):
   - `curl -fsS 'http://localhost:3100/loki/api/v1/label/service_name/values'`
   - **Expected**: Includes `rag-query-api`, `rag-ingestion`, `qdrant`, and `keycloak`.

### 3.4 Verify Distributed Trace Hierarchy in Tempo
1. Retrieve the trace directly by `<TRACE_ID>`:
   - `curl -fsS "http://localhost:3200/api/traces/<TRACE_ID>"`
   - **Expected**: Root span `api.query` with child spans (`query.identity_validation`, `query.retrieval`, `query.generation`) and metadata-only attributes (no query text or document body text).

### 3.5 Verify Grafana Provisioning & Bidirectional Navigation
1. Verify anonymous access is rejected (`401`) and authenticated access succeeds (`200`):
   - `curl -s -o /dev/null -w "%{http_code}\n" http://localhost:3000/api/datasources` → `401`
   - `curl -fsS -u "${GRAFANA_ADMIN_USER}:${GRAFANA_ADMIN_PASSWORD}" http://localhost:3000/api/datasources` → lists `Prometheus`, `Loki`, and `Tempo`.
2. Open `http://localhost:3000`, sign in, open **Dashboards → RAG Operational**, confirm panels render data, open a `rag-query-api` log line in Explore (Loki), click the **Tempo** link on `trace_id` to inspect the waterfall trace, and click **Logs for this span** to navigate back to Loki.

---

## 4. Verify Lightweight Escape (`--core-only`) & Collector Resilience

```bash
docker compose --env-file .env -f docker/docker-compose.yml --profile observability down
bash scripts/up.sh --core-only --ingest
```

- **Expected**:
  - Only `rag-qdrant`, `rag-keycloak`, and `rag-query-api` remain running (no observability containers), with `OTEL_EXPORTER_OTLP_ENDPOINT=""` preventing periodic DNS noise against `alloy:4317`.
  - Batch `ingestion` completes with exit code `0`.
  - `POST /query` continues returning governed answers within its timeout budget.
- **Collector-outage resilience check (optional)**: While running the default observability stack, stop `rag-alloy` (`docker stop rag-alloy`), send a `POST /query` and run `ingestion`; confirm both succeed within bounded flush timeout (`<= 2s`) with non-fatal warnings and zero unhandled exceptions.

---

## 5. Automated Quality Gates

```bash
# Static checks + unit + architectural/Compose/observability contract suites
bash scripts/check.sh

# Integration tests (including real OTLP gRPC export & zero-loss flush verification)
uv run pytest tests/integration
```
