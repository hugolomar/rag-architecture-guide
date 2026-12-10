# Observability telemetry flow

Operational telemetry flow from ADR 0011 and ADR 0012.

Runtime and ingestion both emit OTLP signals to **Grafana Alloy**, which also collects Docker container `stdout`/`stderr` logs for supporting infrastructure (`qdrant`, `keycloak`) while excluding app containers to avoid duplicate logs. Alloy routes metrics to Prometheus, logs to Loki, and traces to Tempo. Prometheus sends firing metric alerts to Alertmanager. Grafana reads from Prometheus, Loki, and Tempo.

```mermaid
graph TD
  API["RAG API<br/>OTel instrumentation"]
  Ingest["Ingestion job<br/>OTel instrumentation"]
  Infra["Infrastructure containers<br/>Qdrant · Keycloak"]
  Alloy["Grafana Alloy<br/>Unified OTLP + Docker log collector"]
  Prom[("Prometheus")]
  Alert["Alertmanager"]
  Loki[("Loki")]
  Tempo[("Tempo")]
  Graf["Grafana"]
  Ops["Ops notification targets"]

  API -- "OTLP traces, metrics, logs" --> Alloy
  Ingest -- "OTLP traces, metrics, logs" --> Alloy
  Infra -- "Container stdout/stderr" --> Alloy
  Alloy -- "Metrics export" --> Prom
  Alloy -- "Logs export" --> Loki
  Alloy -- "Traces export" --> Tempo
  Prom -- "Firing metric alerts" --> Alert
  Alert -- "Routes grouped notifications" --> Ops
  Graf -- "Query metrics" --> Prom
  Graf -- "Query logs" --> Loki
  Graf -- "Query traces" --> Tempo

  style API fill:#1168bd,stroke:#0b4884,color:#ffffff,stroke-width:2px
  style Ingest fill:#229954,stroke:#114d2a,color:#ffffff,stroke-width:2px
  style Infra fill:#666666,stroke:#444444,color:#ffffff,stroke-width:2px
  style Alloy fill:#5b2c6f,stroke:#4a235a,color:#ffffff,stroke-width:2px
  style Prom fill:#f68a1e,stroke:#c46e18,color:#ffffff,stroke-width:2px
  style Alert fill:#c0392b,stroke:#922b21,color:#ffffff,stroke-width:2px
  style Loki fill:#f68a1e,stroke:#c46e18,color:#ffffff,stroke-width:2px
  style Tempo fill:#f68a1e,stroke:#c46e18,color:#ffffff,stroke-width:2px
  style Graf fill:#0e7490,stroke:#155e75,color:#ffffff,stroke-width:2px
  style Ops fill:#999999,stroke:#666666,color:#ffffff,stroke-width:2px
```

Notes:

- Ingestion is ephemeral and must call exporter `force_flush()/shutdown()` before exit.
- Correlation IDs (`trace_id`, `span_id`, `request_id` or `run_id`) are required for joins.
- Grafana Alloy collects Docker `stdout`/`stderr` logs only for supporting infrastructure (`qdrant`, `keycloak`), excluding `api` and `ingestion` containers to avoid duplicating OTLP application logs.
