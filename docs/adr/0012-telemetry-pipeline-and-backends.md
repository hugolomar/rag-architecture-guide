# ADR 0012: Telemetry Pipeline and Backends

- Status: Accepted (Amended 2026-12-09)
- Date: 2026-10-23 (Amended: 2026-12-09)

## Context

ADR 0011 defines a vendor-neutral observability baseline and telemetry contract. The project now
needs a concrete backend stack for system observability in local/dev environments and CI-oriented
diagnosis.

Requirements from current architecture:

- OpenTelemetry signals from FastAPI runtime and ephemeral ingestion jobs.
- Correlation across logs, metrics, and traces by `trace_id` and related identifiers.
- Low operational overhead for Docker Compose workflows.
- Safe defaults for governed content (metadata-first logging, no restricted text dumps).

## Decision

Use a Grafana-oriented OSS stack for system telemetry with **Grafana Alloy** as the single unified collector:

- **Grafana Alloy** as the unified ingestion/processing entrypoint for both application OTLP telemetry (`api`, `ingestion`) and Docker container `stdout`/`stderr` logs for supporting infrastructure services (`qdrant`, `keycloak`).
- **Prometheus** for metrics storage, scraping/remote-write ingestion, and alert evaluation.
- **Alertmanager** for metric-alert routing, grouping, and notification dispatch.
- **Loki** for structured log storage.
- **Tempo** for distributed tracing storage.
- **Grafana** for unified dashboards and cross-signal correlation.

Signal flow:

1. Runtime (`api`) and ephemeral batch (`ingestion`) emit OpenTelemetry traces, metrics, and logs via OTLP to **Grafana Alloy**.
2. **Grafana Alloy** also scrapes Docker container `stdout`/`stderr` logs for supporting infrastructure (`qdrant`, `keycloak`), explicitly excluding `api` and `ingestion` containers so OTLP application logs are never duplicated.
3. Grafana Alloy exports:
   - metrics to Prometheus,
   - logs to Loki,
   - traces to Tempo.
4. Prometheus evaluates metric alert rules and sends firing alerts to Alertmanager.
5. Grafana reads from Prometheus, Loki, and Tempo with cross-signal `trace_id` correlation.

Ingestion is an ephemeral job, so each run must call telemetry exporter
`force_flush()/shutdown()` before process exit (as required by ADR 0011). In local Docker Compose, mounting `/var/run/docker.sock` (read-only) is restricted strictly to the `alloy` service.

## Rationale

- **Grafana Alloy** centralizes OTLP routing and container log collection in a single lightweight collector, eliminating the need to run both a standalone OpenTelemetry Collector and a separate log-scraping agent (such as Promtail) in local Compose.
- Loki + Tempo + Prometheus + Grafana is a common, lightweight local stack for correlated
  operational diagnosis.
- Alertmanager keeps alert routing/grouping separate from application code and runtime services.
- Loki's label-based indexing and compressed log chunks fit local Compose constraints better than a
  full-text-first log stack.
- Tempo integrates cleanly with `trace_id` navigation from logs and dashboards.

## Alternatives Considered

1. **Direct-to-backend exporters from each service**
   - Pros: fewer components.
   - Cons: repeated exporter logic and tighter backend coupling in app code.
   - Rejected.

2. **ELK/OpenSearch-centric stack for logs and traces**
   - Pros: strong full-text search ecosystem.
   - Cons: higher resource footprint for a system that does not need large-scale text analytics.
   - Rejected.

3. **Standalone OpenTelemetry Collector + separate log agent (original 2026-10-23 choice)**
   - Pros: vendor-neutral collector binary; avoids `/var/run/docker.sock` if infrastructure logs are omitted.
   - Cons: either leaves infrastructure container logs (`qdrant`, `keycloak`) uncollected in Loki, or requires running a second collector container alongside OTel Collector.
   - Superseded on 2026-12-09 in favor of **Grafana Alloy** as a single unified collector.

## Consequences

- **Positive:** clear, implementable telemetry path from runtime/ingestion to dashboards.
- **Positive:** unified correlation across traces, logs, and metrics.
- **Negative:** additional operational components in local stack (collector + 5 platform services).
- **Negative:** requires dashboard/alert maintenance discipline as features evolve.
- **Negative:** requires mounting `/var/run/docker.sock` (read-only) on the `alloy` container in local Compose to collect `qdrant` and `keycloak` container logs.
- **Boundary:** this ADR does not define AI-semantic trace schema, prompt registry workflows, or
  model-cost analytics workflows.
- **Follow-up:** ADR 0013 defines AI observability, prompt-governance workflows, and the semantic
  tracing platform choice.
