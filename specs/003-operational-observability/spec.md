# Feature Specification: Operational Observability and Telemetry Stack

**Feature Branch**: `003-operational-observability`  
**Created**: 2026-12-09  
**Status**: Draft  
**Input**: User description: "Define the Operational Observability and Telemetry Stack for the Governed RAG system (aligning with Constitution Articles 13 and 14, ADR 0011, amended ADR 0012, and ADR 0017). Cover system and operational observability only (traces, operational metrics, structured logs, dashboards, and operational alerting); explicitly exclude AI-semantic tracing, token/cost analytics, and prompt governance (ADR 0013 / Langfuse), deferred to feature 004. Include end-to-end OTLP telemetry emission for Query API and ephemeral batch ingestion (with guaranteed zero-loss flush/shutdown on both success and failure), infrastructure container stdout/stderr log capture without duplicating application logs, dedicated storage backends for metrics/logs/traces, pre-provisioned visualization dashboards with bidirectional trace_id correlation, operational alerting rules routed to alert management, strict correlation and governed data hygiene, non-blocking resilience when the collector is unavailable, and single-command local startup with observability enabled by default (compatible with --ingest) plus a --core-only lightweight escape."

---

## Clarifications

### Session 2026-12-09

- Q: Should operational traces and logs (Tempo and Loki) also omit raw user query text, recording only operational metadata? → A: Yes. Operational logs and spans must omit raw user query text and record only correlation IDs, opaque `user_id`, `behavior`, latency/status metadata, and non-sensitive document/stage metadata; raw query text is reserved for AI-semantic tracing in `004`.
- Q: How should authentication to the visualization portal (Grafana) be configured for local deployment? → A: Mandatory login using administrator credentials supplied via environment variables (`.env`), with anonymous access disabled and no hardcoded passwords.
- Q: What concrete baseline thresholds should trigger the operational alert rules in Prometheus? → A: HTTP 5xx error rate > 5% for 2m; `/query` P95 latency > 5s (50% of the 10s API timeout budget) for 2m; collector or scraped service unavailable (`up == 0`) for 1m.
- Q: Should Prometheus, Loki, and Tempo persist telemetry data across local stack restarts, and with what retention? → A: Yes, persist telemetry using named Docker volumes with a 7-day local retention window (resettable via `docker compose down -v`).

---

## User Scenarios & Testing *(mandatory)*

### User Story 1 - End-to-End Telemetry Collection and Zero-Loss Batch Delivery (Priority: P1)

As a platform operator, I want the Query API runtime, ephemeral batch ingestion jobs, and supporting infrastructure services to deliver operational telemetry into a unified local collection pipeline, so that every request, batch run, and infrastructure event is captured without loss or duplication.

**Why this priority**: Live operational signals from both long-running and short-lived processes are the foundation of operational observability; without guaranteed delivery and de-duplicated infrastructure log capture, diagnosis remains blind or noisy.

**Independent Test**: Can be tested independently by starting the full local stack, executing both a batch ingestion run (success and failure paths) and authenticated query requests, and verifying that traces, operational metrics, and structured logs arrive in their dedicated backends with zero missing final-stage batch signals and zero duplicated application log records.

**Acceptance Scenarios**:

1. **Given** the full local stack is running,  
   **When** an authenticated user submits a query request,  
   **Then** distributed trace spans (covering identity validation, retrieval, and generation stages), operational request/error/latency metrics, and structured JSON audit logs are exported to the unified collector and persisted in the trace, metric, and log backends while structured JSON stdout output is preserved.

2. **Given** an ephemeral batch ingestion run executes against a document catalog,  
   **When** the run finishes—either successfully or with a non-zero failure exit code—  
   **Then** all pending trace spans, document/chunk progress metrics, and structured logs are explicitly flushed and the exporters are cleanly shut down before process termination, ensuring zero telemetry loss.

3. **Given** supporting infrastructure services (vector store and identity provider) are running alongside application containers,  
   **When** those infrastructure services emit stdout/stderr logs,  
   **Then** the unified collector captures and forwards their logs to the log backend while excluding application containers so application logs delivered via telemetry export are never duplicated.

---

### User Story 2 - Cross-Signal Operational Diagnosis and Pre-Provisioned Dashboards (Priority: P1)

As a site reliability engineer, I want pre-provisioned operational dashboards and bidirectional navigation between logs and traces via shared correlation identifiers, so that I can diagnose latency spikes, error bursts, or stalled ingestion runs immediately after startup with zero manual UI setup.

**Why this priority**: Operational value depends on fast cross-signal correlation. Manually configuring data sources or copying timestamps across separate tools defeats the purpose of a unified local observability stack.

**Independent Test**: Can be tested independently by opening the visualization portal immediately after stack startup, confirming all three telemetry data sources and baseline dashboards for Query API and batch ingestion are loaded automatically, and clicking from a query log entry to its corresponding distributed trace and back from the trace to its correlated logs.

**Acceptance Scenarios**:

1. **Given** the stack has just started from a clean state with no manual UI configuration,  
   **When** an operator opens the visualization portal,  
   **Then** the metrics, logs, and trace data sources are pre-configured and baseline operational dashboards display Query API health (request rate, error rate, latency distribution) and batch ingestion progress (documents processed/rejected, chunks created).

2. **Given** a query request has completed and emitted correlated telemetry,  
   **When** an operator inspects its structured log entry in the visualization portal,  
   **Then** the log displays `trace_id`, `span_id`, and `request_id` and provides a direct link to open the full distributed trace; conversely, from the trace view, the operator can jump directly to all log records sharing that `trace_id`.

---

### User Story 3 - Governed Data Hygiene and Privacy Preservation (Priority: P1)

As a security auditor, I want strict data-minimization and scrubbing enforced across all operational telemetry signals, so that credentials, raw authorization tokens, direct personal identifiers, and restricted document body text never leak into logs, traces, metrics, or alerts.

**Why this priority**: The system serves access-governed enterprise knowledge. Allowing restricted document text, bearer tokens, API keys, or personal details into observability backends creates an unacceptable confidentiality and compliance breach.

**Independent Test**: Can be tested independently by executing authorized, unauthorized, and error-inducing requests containing synthetic tokens, credentials, and restricted documents, then asserting across stdout logs, exported trace attributes, metric labels, and alert payloads that zero prohibited content appears.

**Acceptance Scenarios**:

1. **Given** a request arrives with an authorization bearer token and triggers audit logging or an upstream error,  
   **When** telemetry is emitted to stdout and exported to the collector,  
   **Then** raw authorization tokens, API keys, passwords, raw user query text, and direct personal identifiers (names, email addresses) are absent or redacted; audit records contain only the opaque caller subject identifier (`user_id`), resolved group memberships, and outcome behavior.

2. **Given** a query evaluates or filters restricted documents,  
   **When** operational trace spans, logs, and metrics are emitted,  
   **Then** no document body text or chunk content appears in any telemetry payload; only non-sensitive metadata (such as document identifiers, processing stage, and decision reason) is recorded.

---

### User Story 4 - Single-Command Startup with Lightweight Core Escape (Priority: P2)

As a developer working on a local workstation, I want the single startup command to launch the full core and operational observability stack by default (while remaining compatible with existing ingestion flags), and to offer a `--core-only` mode when I need to conserve local resources.

**Why this priority**: Running observability by default ensures every local workflow exercises the real telemetry pipeline, while an explicit lightweight escape preserves developer velocity on resource-constrained machines.

**Independent Test**: Can be tested independently by running the default startup command (confirming both core and observability services pass readiness checks, including with `--ingest`) and running the startup command with `--core-only` (confirming only core services start and the Query API serves requests normally).

**Acceptance Scenarios**:

1. **Given** a developer has configured their local environment file,  
   **When** they execute the single startup command with no extra flags (or with `--ingest`),  
   **Then** the core services and all operational observability services start with explicit memory limits and pinned versions, pass health readiness checks, and support end-to-end telemetry flow.

2. **Given** a developer wants to conserve local memory or CPU,  
   **When** they execute the startup command with `--core-only`,  
   **Then** only the core runtime services start, no observability containers are launched, and the Query API and ingestion workflows continue functioning normally.

---

### User Story 5 - Operational Alerting and Non-Blocking Resilience (Priority: P2)

As a platform operator, I want automated operational alert rules to evaluate service health and route firing alerts to an alert-management service, while guaranteeing that collector outages never disrupt core query or ingestion behavior.

**Why this priority**: Proactive alerting surfaces sustained degradation automatically, while non-blocking resilience guarantees that observability remains strictly supportive and can never become a single point of failure for governed user queries.

**Independent Test**: Can be tested independently by verifying that baseline alert rules load cleanly and route to alert management under simulated threshold breaches, and by stopping the collector while running queries and batch ingestion to confirm zero startup failures, bounded export timeouts, and unchanged governed responses.

**Acceptance Scenarios**:

1. **Given** the metrics and alert-management services are running,  
   **When** operational metrics breach a configured threshold (such as sustained API error rate, elevated latency, or collector/service unavailability),  
   **Then** the alert rule evaluates as firing and dispatches the alert to the alert-management service for grouping and routing.

2. **Given** the telemetry collector is stopped, unreachable, or disabled (`--core-only`),  
   **When** the Query API starts, handles user queries, or batch ingestion executes,  
   **Then** each service emits a non-fatal warning, respects bounded export timeouts, and completes its governed workflow without crashing or altering response behavior.

---

### Edge Cases

- **Collector unreachable at startup or mid-request**: Application startup must not hang or abort, and in-flight query requests must stay within their operational timeout budget without changing HTTP status codes or governed answers.
- **Batch ingestion failure mid-run**: Even when manifest validation, parsing, embedding, or vector storage fails, the exporter flush and shutdown sequence must still execute prior to returning the non-zero exit code.
- **Sensitive data inside third-party exception messages**: Upstream client or gateway errors that embed API keys, passwords, or bearer tokens in exception text must be scrubbed before appearing in stdout logs or exported telemetry.
- **Flag combinations on startup**: Running `--core-only` together with `--ingest` must run core services and force re-indexing without starting observability containers.
- **Container log de-duplication**: Restarting application containers must never cause the collector to begin scraping application stdout logs alongside OTLP log export.
- **No hardcoded credentials**: All observability service credentials (such as visualization portal admin credentials) and endpoints must be supplied via environment configuration rather than committed secrets.

---

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The Query API runtime and batch ingestion process MUST export distributed traces, operational metrics (API rate/error/duration metrics and ingestion document/chunk counters), and structured logs to the unified telemetry collector via standard OTLP protocols while preserving structured JSON output on stdout.
- **FR-002**: The batch ingestion process MUST flush all pending trace spans, metrics, and log records and cleanly shut down telemetry exporters before process exit on both successful and failed runs.
- **FR-003**: A single unified telemetry collector MUST receive OTLP signals from application processes and collect container stdout/stderr logs from supporting infrastructure services (vector store and identity provider), explicitly excluding application containers so application logs are not duplicated.
- **FR-004**: The unified collector MUST route operational metrics to the metrics backend, structured and infrastructure logs to the log backend, and distributed traces to the trace backend; all three telemetry backends MUST persist data across local stack restarts via named storage volumes with a 7-day retention window.
- **FR-005**: Every emitted operational signal MUST carry consistent correlation identifiers: `run_id` for batch ingestion; `trace_id`, `span_id`, and `request_id` for runtime queries; and the opaque `user_id` subject identifier when caller identity is resolved.
- **FR-006**: All telemetry signals (stdout logs, exported logs, trace attributes, metric labels, and alert payloads) MUST exclude or scrub credentials, API keys, raw authorization tokens, raw user query text, direct personal identifiers (names, email addresses), and restricted document body text, recording only correlation identifiers, opaque `user_id`, `behavior`, latency/status fields, and non-sensitive document/stage metadata.
- **FR-007**: The visualization portal MUST be pre-provisioned as code with connections to the metrics, logs, and trace backends, bidirectional `trace_id` correlation between logs and traces, and baseline operational dashboards covering both Query API and batch ingestion health with zero manual UI setup.
- **FR-008**: The metrics backend MUST load validated baseline operational alert rules with concrete thresholds—HTTP 5xx error rate > 5% sustained for 2 minutes, query P95 latency > 5 seconds sustained for 2 minutes, and collector/service unavailability sustained for 1 minute—and route firing alerts to the alert-management backend.
- **FR-009**: The single-command local startup workflow MUST launch both the core stack and the full operational observability stack by default, MUST remain compatible with forced re-indexing (`--ingest`), and MUST support a `--core-only` flag to launch only the core services without observability.
- **FR-010**: All observability services MUST use pinned container image versions, explicit memory limits, health readiness checks, and environment-based configuration without hardcoded secrets; the visualization portal MUST enforce authenticated login using administrator credentials supplied via environment variables (with anonymous access disabled), and any host container-runtime socket access required for infrastructure log collection MUST be read-only and restricted solely to the unified collector service.
- **FR-011**: Application services MUST degrade gracefully when the telemetry collector is unavailable or disabled: startup MUST succeed, export attempts MUST respect bounded timeouts, a non-fatal warning MUST be recorded, and governed query responses or ingestion exit semantics MUST remain unchanged.

### Key Entities

- **Operational Telemetry Signal**: A trace span, operational metric point, or structured log entry emitted by a runtime or batch process, correlated by `trace_id`/`span_id`/`request_id` or `run_id` and scrubbed of sensitive data.
- **Unified Telemetry Collector**: Single ingestion and routing component that receives OTLP telemetry from application processes and scrapes stdout/stderr logs from supporting infrastructure containers, dispatching each signal type to its respective storage backend.
- **Pre-Provisioned Operational Dashboard**: Declarative visualization artifact loaded automatically at startup that surfaces Query API health, batch ingestion progress, and cross-signal `trace_id` navigation.
- **Operational Alert Rule**: Declarative threshold condition evaluated continuously over operational metrics that transitions to firing state and routes grouped notifications to the alert-management service.

---

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of authenticated query requests executed against the default local stack produce correlated trace spans, operational metrics, and structured log entries searchable by `trace_id` within 15 seconds of request completion, with zero duplicate application log records.
- **SC-002**: 100% of ephemeral batch ingestion runs (both successful and failing exits) deliver their complete stage spans, document/chunk counters, and structured logs to the telemetry backends before process exit, with zero lost final-stage signals.
- **SC-003**: Automated contract and integration checks confirm that 0% of emitted logs, trace attributes, metric labels, or alert payloads contain raw bearer tokens, credentials, raw user query text, direct personal identifiers, or restricted document body text.
- **SC-004**: Starting the stack with the single default command brings all core and observability services to healthy readiness with zero manual UI configuration, and starting with `--core-only` brings only core services to healthy readiness while preserving full Query API functionality.
- **SC-005**: Operators can navigate bidirectionally between a query log entry and its full distributed trace via `trace_id` immediately upon startup, and 100% of baseline operational alert rules load with zero syntax or validation errors and route firing alerts to the alert-management service.
- **SC-006**: When the telemetry collector is unavailable, 100% of Query API requests continue returning identical governed responses within their timeout budget and 100% of batch ingestion runs exit with their expected status codes without unhandled telemetry exceptions.

---

## Assumptions

- **AI Observability Boundary**: Semantic AI tracing, prompt version governance, and LLM token/cost analytics (`ADR 0013` / Langfuse) are explicitly out of scope for this feature and deferred to `004-ai-observability-langfuse`.
- **Governance & ADR Alignment**: This specification implements the operational observability baseline defined in Constitution Articles 13 and 14, `ADR 0011`, the 2026-12-09 amendment to `ADR 0012` (Grafana Alloy as single unified collector + Prometheus, Alertmanager, Loki, Tempo, Grafana), and `ADR 0017`.
- **No Alert Notification External SaaS Required Locally**: In local development, Alertmanager receives, groups, and displays firing alerts cleanly (e.g., via a default local/null or webhook receiver) without requiring external Slack/PagerDuty/SMTP credentials.
- **Local Resource Envelope**: All new observability services will define explicit memory limits sized so the combined core + observability stack remains operable on a standard developer workstation, with `--core-only` available when memory is tight.
