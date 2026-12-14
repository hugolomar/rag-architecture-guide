# Note 08: Security Considerations (Local vs. Production Trade-offs)

**Date:** 2026-12-09 · **Status:** living document

This note tracks conscious security trade-offs accepted **strictly for the local Docker Compose workflow** (ADR 0017) alongside the required hardening path for production deployments.

---

## 1. Docker Socket Access in Grafana Alloy (ADR 0012)

- **Local Compose trade-off:** `alloy` mounts `/var/run/docker.sock:ro` to collect `stdout`/`stderr` logs from supporting infrastructure containers (`qdrant`, `keycloak`), explicitly excluding `api` and `ingestion` (which emit logs via OTLP).
- **Technical limitation of `:ro`:** On Linux, mounting a Unix domain socket read-only prevents altering the socket file on disk, **not** issuing HTTP `POST`/`DELETE` calls against the Docker Engine API if the container process has permission to connect to it. Therefore, `:ro` is defense-in-depth hygiene, not an enforceable privilege boundary.
- **Why accepted locally:** Preserves **dev/prod observability parity** (identical OTLP contract, correlation IDs, redaction rules, dashboards, and alert rules locally as in production) with single-command startup on an isolated developer workstation, using a pinned official Grafana Alloy image and restricting the mount exclusively to the `alloy` service. Only the infrastructure log-transport layer changes in production.
- **Production requirement:** Never mount `/var/run/docker.sock` into collector containers in production.
  - **Kubernetes:** Run Alloy as a DaemonSet reading flat node log files (`/var/log/pods` or `/var/log/containers`) read-only, where `:ro` enforces true read-only access.
  - **Hardened Docker:** Interpose a filtered proxy (e.g., `docker-socket-proxy` allowing only `GET` on `CONTAINERS` and `EVENTS`) so the collector never touches the raw socket.

---

## 2. Langfuse Container Logs & AI-Plane Isolation (ADR 0013)

- **Local Compose & simple deployments (Option A):** Langfuse services (`langfuse-web`, `langfuse-worker`, and backing stores) are intentionally excluded from Alloy's `loki.source.docker` allow-list (`qdrant`, `keycloak`), and Langfuse internal OTel export is disabled. Even with `LANGFUSE_LOG_LEVEL=warn` (or `info`), `LANGFUSE_LOG_FORMAT=json`, and `LANGFUSE_DEBUG=false`, third-party error/validation handlers can emit ingestion payload fragments to `stdout`; keeping them out of Loki enforces the ADR 0013 operational/AI data boundary by construction.
- **Monitoring posture:** Operational visibility relies on container healthchecks, API-side OTel telemetry (trace export latency, failure rates, prompt fallback counters), and `docker compose logs` for on-demand infrastructure debugging.
- **Enterprise production alternative (Option B):** If centralized log aggregation of Langfuse containers is required by compliance or operations, route those logs exclusively to a dedicated, access-controlled AI-plane log tenant/index rather than the shared operational Loki store.
