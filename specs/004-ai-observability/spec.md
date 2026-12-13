# Feature Specification: AI Observability and Prompt Governance

**Feature Branch**: `004-ai-observability`  
**Created**: 2026-12-11  
**Status**: Draft  
**Input**: User description: "Implement AI Observability and Prompt Governance (004-ai-observability) grounded in ADR 0013, Note 07 (section 2), and Note 08 (section 2): 1. Semantic AI Tracing (behind internal ports): Record one semantic trace per query execution containing caller reference (user_id), correlation IDs (trace_id, request_id), query text (and optional rewrite artifacts if present), retrieved document/chunk IDs and ranking metadata, prompt assembly metadata and prompt version/label, model invocation metadata (provider/model ID, latency, token usage, completion status), and response behavior classification (ground_answer, deny_access, abstain, clarify). Isolate Langfuse behind internal application/domain ports so orchestration does not depend on Langfuse SDK types, with a safe no-op/degraded mode when AI observability is disabled or Langfuse is unavailable. 2. Prompt Governance & Decoupling: Decouple prompt construction and deterministic citation verification from LiteLLMGenerationAdapter (Note 07) into application-level components backed by an internal prompt registry port. Support versioned prompts tagged by environment stage (staging / production) managed in Langfuse and selected via configuration for rollback without API redeploy. Provide a deterministic local fallback prompt if Langfuse is unreachable or times out, without failing or breaching the query latency budget. 3. Security, Redaction & Telemetry Boundary: Never capture secrets, credentials, or raw Authorization headers in AI traces; support configurable redaction for sensitive prompt/response fields. Denied or trimmed chunks remain filtered before reaching the API; AI traces record only audit metadata (doc_id, reason, stage), never restricted chunk text. Enforce strict separation from operational telemetry (ADR 0011/0012): query text and prompt/response artifacts go exclusively to Langfuse, never to Loki or Tempo. Exclude Langfuse container stdout/stderr logs and internal Langfuse OTel spans from the general operational telemetry pipeline (Alloy/Loki/Tempo); monitor Langfuse health via container healthchecks and non-sensitive API-side operational telemetry (export/prompt latency, errors, fallback activation). 4. Local Docker Compose Integration: Add the Langfuse self-hosted stack under a dedicated `ai-observability` Compose profile (independent from `observability` and `--core-only` in scripts/up.sh), with `.env.example` configuration, healthchecks, and bounded resource usage."

---

## Clarifications

### Session 2026-12-11

- Q: Should semantic AI traces in Langfuse omit retrieved chunk body text inside `<evidence>` (recording only `doc_id`/`chunk_id` identifiers, query text, prompt version/metadata, and response), or capture the full assembled prompt including authorized chunk text? → A: Omit/replace retrieved chunk body text in `<evidence>` before exporting to Langfuse; record only query text, `doc_id`/`chunk_id` identifiers, ranking metadata, prompt version/assembly metadata, and final response.
- Q: When starting the local `ai-observability` profile, should Langfuse auto-bootstrap its organization, project, admin user, local API keys, and baseline synthesis prompt (`staging`/`production`) via environment configuration and idempotent seeding, or require manual UI setup? → A: Full automated bootstrap (headless init of organization, project, admin user, and local API keys from `.env` plus idempotent seeding of the baseline synthesis prompt tagged `staging` and `production`) so tracing and prompt resolution work immediately with zero manual UI steps.
- Q: What concrete default thresholds should apply for prompt-registry fetch timeout, in-memory prompt cache TTL, and shutdown trace-flush timeout? → A: Prompt fetch timeout `1.5s`, in-memory prompt cache TTL `60s`, and shutdown trace-flush timeout `3.0s`, all overridable via environment configuration.
- Q: Which redaction rules should be active by default on semantic AI traces prior to export (beyond excluding raw Authorization headers, credentials, and chunk text)? → A: Always scrub secrets/credentials (Bearer tokens, API keys, embedded passwords) and email addresses by default, plus support optional additional custom regex redaction patterns via environment configuration.
- Q: How should `scripts/up.sh` activate and combine the `ai-observability` profile with default startup (`observability`), `--core-only`, and `--ingest`? → A: Default (no profile flag) = core + `observability`; `--core-only` = core only; `--ai-observability` = core + `ai-observability`; `--all` = core + `observability` + `ai-observability` (all modes compatible with `--ingest`, rejecting conflicting mutually exclusive profile flags with a clear usage error).

---

## User Scenarios & Testing *(mandatory)*

### User Story 1 - End-to-End Semantic AI Tracing per Query (Priority: P1)

As an AI engineer or domain analyst, I want every governed query execution to produce a complete, correlated semantic AI trace in the dedicated AI observability platform, so that I can inspect retrieval quality, prompt versions, model token usage, latency, and response behavior (`ground_answer`, `deny_access`, `abstain`, `clarify`) without coupling query orchestration to any specific observability vendor.

**Why this priority**: Semantic visibility into retrieval-to-generation behavior, token consumption, and outcome classification is the core purpose of AI observability and the prerequisite for debugging quality regressions and linking future evaluations to prompt versions.

**Independent Test**: Can be tested independently by starting the core and AI observability services, submitting authenticated queries that exercise `ground_answer`, `deny_access`, `abstain`, and `clarify` outcomes, and verifying that each query produces a single semantic trace correlated by `trace_id` and `request_id` with all required metadata fields and zero vendor SDK leakage into orchestration logic.

**Acceptance Scenarios**:

1. **Given** the Query API is running with AI observability enabled and reachable,  
   **When** an authenticated user submits a query that produces a grounded answer (`ground_answer`),  
   **Then** a single semantic AI trace is recorded containing the opaque caller identifier (`user_id`), `trace_id`, `request_id`, query text (and rewrite artifacts when rewriting is active), retrieved document/chunk identifiers with ranking metadata, prompt assembly metadata and resolved prompt version/label, model invocation metadata (provider/model identifier, latency, token counts, completion status), and the `ground_answer` behavior classification.

2. **Given** an authenticated user submits a query that results in `deny_access`, `abstain`, or `clarify`,  
   **When** the query completes,  
   **Then** a semantic AI trace is still recorded with the exact correlation identifiers, caller reference, query text, any non-sensitive retrieval/audit metadata available to the API, and the exact mutually exclusive behavior classification (`deny_access`, `abstain`, or `clarify`).

3. **Given** AI observability is disabled by configuration or the AI observability backend is unreachable,  
   **When** the Query API starts or processes authenticated queries,  
   **Then** the system operates through a safe no-op or degraded mode without failing startup, altering governed HTTP responses, or leaking vendor-specific exceptions into orchestration.

---

### User Story 2 - Governed Prompt Versioning, Environment Rollback, and Local Fallback (Priority: P1)

As a domain specialist or platform operator, I want synthesis prompts to be versioned and tagged by environment stage (`staging` or `production`) in the prompt governance platform—decoupled from the model-gateway transport adapter—so that prompt revisions can be promoted or rolled back by configuration without redeploying the API, while guaranteeing uninterrupted service via a deterministic local fallback if the prompt registry is unavailable.

**Why this priority**: Decoupling prompt policy and citation verification from the model-gateway adapter removes architectural coupling and enables safe, auditable prompt iteration without risking production outages when the external prompt store is down.

**Independent Test**: Can be tested independently by creating two prompt revisions tagged `staging` and `production`, switching the configured environment label to verify runtime selection and rollback without rebuilding the API, and then stopping the prompt registry to confirm seamless fallback to the deterministic local prompt within the query latency budget.

**Acceptance Scenarios**:

1. **Given** distinct prompt versions exist in the prompt registry labeled `staging` and `production`,  
   **When** the Query API runs with the environment label set to `staging` (and subsequently reconfigured to `production`),  
   **Then** each query resolves the prompt version matching the configured label, records that resolved prompt name, version, and label in the semantic trace, and performs deterministic citation verification independently of the model-gateway transport layer.

2. **Given** the prompt registry is unreachable, returns an error, or exceeds its bounded fetch timeout,  
   **When** an authenticated user submits a query,  
   **Then** prompt resolution falls back deterministically to the built-in local synthesis prompt (recording the fallback source in telemetry), completes the governed response within the API's operational latency budget, and preserves all citation verification and prompt-injection isolation rules.

---

### User Story 3 - Governed Data Hygiene, Redaction, and Operational Telemetry Isolation (Priority: P1)

As a security auditor, I want strict confidentiality and separation boundaries enforced between the AI observability plane and the operational telemetry plane, so that credentials and restricted document content never leak into AI traces, and query text, prompts, or responses never leak into operational logs or system traces—including via the AI observability platform's own container logs.

**Why this priority**: The system serves access-governed enterprise documents. Any cross-plane leak (such as restricted chunk text entering AI traces, or raw prompts leaking into shared operational logs via container stdout) constitutes a confidentiality and governance violation.

**Independent Test**: Can be tested independently by executing queries containing synthetic credentials, configurable sensitive patterns, and restricted documents, then asserting that: (a) AI traces contain zero secrets, raw authorization headers, or restricted chunk text (recording only audit metadata such as `doc_id`, reason, and stage), (b) operational logs and system traces contain zero query text, prompts, or responses, and (c) AI observability container stdout/stderr logs and internal traces are excluded from the operational telemetry collector.

**Acceptance Scenarios**:

1. **Given** a query request includes an authorization header and synthetic secret patterns or triggers configurable redaction rules,  
   **When** semantic AI telemetry is captured,  
   **Then** raw authorization headers, API keys, credentials, and configured sensitive fields are scrubbed or omitted before export, while preserving trace structure and correlation IDs.

2. **Given** a caller lacks group access to restricted documents that exist in the knowledge base,  
   **When** the caller executes a query,  
   **Then** denied or trimmed chunks remain filtered before reaching the API and their text never appears in AI traces; traces record only non-sensitive audit metadata available to the API (`doc_id`, reason, stage) and never allow an observer to infer unauthorized document contents.

3. **Given** both the operational observability stack and the AI observability stack are running simultaneously,  
   **When** queries are processed or the AI observability backend encounters errors,  
   **Then** user query text, prompt templates, and model responses appear exclusively in the AI observability plane and never in operational logs or system traces; the AI observability platform's own container logs and internal traces are excluded from the operational telemetry pipeline, while the API emits non-sensitive operational telemetry (export/prompt latency, error counts, and fallback activation) to monitor AI observability health.

---

### User Story 4 - Isolated Local AI Observability Stack Profile (Priority: P2)

As a developer working on a local workstation, I want the self-hosted AI observability platform to run under a dedicated `ai-observability` deployment profile—independent from the existing `observability` profile and `--core-only` mode—with declarative environment configuration, health checks, and bounded resource limits, so that I can opt into full AI tracing and prompt governance locally without overloading workstation memory during routine development.

**Why this priority**: A self-hosted AI observability stack introduces multiple backing storage services with a significant memory footprint; isolating it behind a dedicated profile preserves fast default local workflows while enabling full end-to-end local verification on demand.

**Independent Test**: Can be tested independently by starting the local stack in three modes—default (core + operational observability), `--core-only`, and with the `ai-observability` profile enabled—and verifying that AI observability containers start only when explicitly requested, pass readiness health checks with explicit memory limits, and require no hardcoded secrets.

**Acceptance Scenarios**:

1. **Given** a developer has configured the required AI observability variables from `.env.example` in their local environment file,  
   **When** they launch the local stack with the `ai-observability` profile enabled,  
   **Then** all AI observability services start with pinned container versions, explicit memory limits, and health readiness checks, and the Query API connects to the platform to export traces and resolve governed prompts.

2. **Given** a developer runs the default local startup command or `--core-only`,  
   **When** the stack starts without the `ai-observability` profile,  
   **Then** no AI observability containers are started, and the Query API operates cleanly in its non-blocking degraded/local-fallback mode without startup failures or degraded query behavior.

---

### Edge Cases

- **AI observability backend unreachable at startup or mid-request**: Query API startup must succeed without hanging, prompt resolution must fall back deterministically to the local prompt within its bounded timeout, and trace export failures must be non-blocking so the 10-second query timeout budget and HTTP contract remain intact.
- **Prompt version missing or deleted for configured stage**: If the configured environment label (e.g., `staging` or `production`) does not exist in the prompt registry, the system must fall back deterministically to the local prompt and emit a non-fatal operational warning rather than failing user queries.
- **Malformed remote prompt template**: If a prompt retrieved from the registry is missing required placeholder variables or fails structural validation, the system must reject the malformed remote prompt, fall back to the verified local prompt, and record an operational warning without breaking prompt-injection `<evidence>` delimiters.
- **Short-lived or graceful API shutdown**: Pending buffered AI traces must be flushed with a bounded timeout during application shutdown so recently completed queries are not silently dropped on clean restart.
- **Secrets embedded inside user queries or upstream error messages**: Synthetic credentials, API keys, or bearer tokens present in exception text or configured redaction targets must be redacted before leaving the API process, and SDK debug logging must remain disabled by default so raw payloads are never printed to stdout.
- **Invalid or missing local AI observability credentials**: When the `ai-observability` profile is not active or credentials are absent, AI observability must default cleanly to disabled/no-op mode; when explicitly enabled with invalid credentials, authentication failures must be logged as non-sensitive operational warnings (without printing keys) and trigger local prompt fallback.
- **Combining startup flags**: Running `scripts/up.sh` with `--ingest` MUST work seamlessly with every startup mode (default, `--core-only`, `--ai-observability`, and `--all`). Passing conflicting mutually exclusive mode flags (e.g., `--core-only` together with `--ai-observability` or `--all`, or `--ai-observability` together with `--all`) MUST fail fast with a clear usage error without leaving partial or orphaned containers.

---

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The Query API MUST record one semantic AI trace per authenticated query execution containing at minimum: opaque caller reference (`user_id`), request correlation identifiers (`trace_id`, `request_id`), query text (and optional rewrite artifacts when query rewriting is enabled), retrieved document/chunk identifiers with ranking metadata, prompt assembly metadata and resolved prompt version/label, model invocation metadata (provider/model identifier, latency, token usage, completion status), and the mutually exclusive response behavior classification (`ground_answer`, `deny_access`, `abstain`, `clarify`).
- **FR-002**: Semantic AI tracing and prompt registry access MUST be isolated behind internal domain/application port contracts so that query orchestration, domain logic, and core retrieval/generation port contracts have zero dependencies on any AI observability vendor SDK types.
- **FR-003**: Prompt assembly (including prompt-injection evidence boundary delimiters, tag sanitization, and behavior instructions) and deterministic citation verification against authorized chunks MUST be moved out of the model-gateway transport adapter into domain/orchestration components coordinated by the query orchestrator via the internal prompt registry contract, leaving the generation adapter focused strictly on model-gateway invocation and structured response parsing.
- **FR-004**: Prompt resolution MUST follow a deterministic precedence order:
  1. Validated prompt version matching the configured prompt name and environment stage label (`staging` or `production`) from the prompt registry (or its bounded in-memory cache, default TTL `60s`, overridable via environment configuration).
  2. Deterministic built-in local fallback prompt whenever AI observability is disabled, the prompt registry is unreachable or exceeds its fetch timeout (default `1.5s`, overridable via environment configuration), the configured label is missing, or the remote prompt fails template validation.
  The resolved source (`remote`, `cache`, or `fallback`) and version metadata MUST be recorded in telemetry.
- **FR-005**: Switching the active prompt version between `staging` and `production` (or rolling back a prompt revision within a stage) MUST take effect via configuration and prompt registry labels without requiring an API code redeploy.
- **FR-006**: Prompt fetching (default timeout `1.5s`), background trace export, and graceful-shutdown trace flushing (default timeout `3.0s`) MUST be strictly non-blocking and time-bounded (with all defaults overridable via environment configuration) so that AI observability outages, slow responses, or authentication errors NEVER fail API startup, NEVER alter governed HTTP status codes or behavior outcomes, and NEVER cause a query to exceed the established 10-second API operational timeout budget (ADR 0007).
- **FR-007**: AI traces MUST NEVER contain secrets, credentials, API keys, or raw `Authorization` headers. By default, the redaction pipeline applied prior to export MUST scrub secrets/credentials (Bearer tokens, API keys, passwords in URLs or key-value strings) and direct email addresses, and MUST support optional additional custom regex redaction patterns supplied via environment configuration for sensitive prompt and response fields.
- **FR-008**: Security trimming MUST remain strictly deterministic prior to the API boundary: denied or trimmed chunks MUST NOT reach the API or appear as text in AI traces; furthermore, retrieved chunk body text inside `<evidence>` blocks—even for chunks authorized for the caller—MUST be omitted or replaced with identifier placeholders before exporting to Langfuse. AI traces MUST record only non-sensitive retrieval/audit identifiers and metadata (`doc_id`, `chunk_id`, ranking, reason, stage), query text, prompt version/assembly metadata, and final response, and MUST NOT replicate governed document body text or allow inference of unauthorized document existence.
- **FR-009**: Strict cross-plane data separation MUST be enforced between operational telemetry (ADR 0011/0012) and AI telemetry (ADR 0013): user query text, assembled prompts, and model responses MUST be captured exclusively in the AI observability platform and MUST NEVER be emitted to operational logs, system traces, or metrics.
- **FR-010**: The AI observability platform's own container `stdout`/`stderr` logs and internal server traces MUST be excluded from the general operational telemetry pipeline (operational log collector, log store, and trace store) to prevent accidental payload leakage; container log verbosity MUST default to non-debug structured logging (`info` or `warn`, JSON format, SDK debug disabled).
- **FR-011**: The Query API MUST emit non-sensitive operational telemetry (structured logs, metrics, and operational spans without query/prompt text) tracking AI observability client health—including prompt resolution latency, trace export failures, and local fallback activation—correlated by `trace_id` and `request_id`.
- **FR-012**: The local container deployment MUST provide the self-hosted AI observability stack under a dedicated `ai-observability` profile, independent from both the operational `observability` profile and `--core-only` mode, with pinned container image versions, explicit memory limits, health readiness checks, persistent local volumes, headless initial bootstrap (organization, project, admin user, and local API keys supplied via environment variables declared in `.env.example` without hardcoded credentials), and idempotent seeding of the baseline synthesis prompt labeled `staging` and `production` so semantic tracing and prompt resolution work immediately after startup with zero manual UI setup.
- **FR-013**: The local startup script (`scripts/up.sh`) MUST support four deterministic startup modes, all compatible with `--ingest`:
  1. Default (no mode flag): core + operational `observability`.
  2. `--core-only`: core services only.
  3. `--ai-observability`: core + `ai-observability` profile (without operational observability).
  4. `--all`: core + operational `observability` + `ai-observability` profiles.
  Passing more than one mutually exclusive mode flag (`--core-only`, `--ai-observability`, `--all`) MUST exit immediately with a clear usage error.

### Key Entities

- **Semantic AI Trace**: A per-query analytical record capturing correlation IDs (`trace_id`, `request_id`), opaque caller identity (`user_id`), query text, optional rewrite artifacts, retrieved document/chunk IDs and ranking scores, prompt version metadata, model invocation metrics (provider/model, latency, tokens, status), and outcome behavior (`ground_answer`, `deny_access`, `abstain`, `clarify`).
- **Governed Prompt Template**: A versioned, immutable synthesis instruction artifact identified by name, version number, and environment stage label (`staging` or `production`), validated for required placeholder variables before use and paired with a deterministic local fallback.
- **Redaction Policy**: A configurable set of scrubbing rules applied at the AI observability boundary to strip credentials, authorization headers, and sensitive patterns from prompt and response artifacts before export.
- **AI Observability Health Signal**: Non-sensitive operational telemetry emitted by the Query API to the operational stack (latency histograms, error counters, fallback activation counters, and non-fatal warnings) indicating the runtime status of prompt resolution and trace export.

---

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of authenticated queries executed when the `ai-observability` profile is active produce a correlated semantic AI trace searchable by `trace_id` and `request_id` within 15 seconds of completion, containing all required semantic fields and exact behavior classification (`ground_answer`, `deny_access`, `abstain`, `clarify`).
- **SC-002**: Promoting or rolling back a prompt revision between `staging` and `production` labels takes effect on subsequent queries with zero API code changes or container rebuilds, and the active prompt version is reflected accurately in 100% of subsequent semantic traces.
- **SC-003**: When the AI observability platform is stopped, unreachable, or timing out, 100% of authenticated queries continue returning identical governed responses using the deterministic local fallback prompt within the 10-second operational timeout budget, with zero unhandled exceptions and 100% of fallback events recorded in operational telemetry.
- **SC-004**: Automated unit, contract, and integration checks confirm that 0% of AI traces contain raw authorization headers, credentials, API keys, unredacted email addresses, custom-configured redaction targets, or retrieved document chunk body text (whether denied or authorized), and 0% of operational logs, system traces, or metrics contain user query text, prompt text, model responses, or AI observability container stdout logs.
- **SC-005**: Architectural import and contract verification confirms 100% isolation of AI observability vendor SDKs behind internal port boundaries, zero vendor imports in domain or orchestration layers, pure model-gateway transport separation in the generation adapter, and 100% behavioral parity across existing HTTP and evaluation contracts.
- **SC-006**: Starting the local stack with the `ai-observability` profile brings all AI observability services to healthy readiness via a single command with explicit memory limits, zero hardcoded secrets, and zero manual UI setup (tracing and `staging`/`production` prompt resolution work immediately upon startup), while default startup and `--core-only` start zero AI observability containers and preserve existing startup behavior.

---

## Assumptions

- **Opt-In Local Profile Default**: Because a self-hosted AI observability stack requires multiple backing services (web, worker, relational store, analytical store, cache/queue, object storage) with a substantial RAM footprint, `ai-observability` is opt-in via an explicit startup flag rather than enabled by default in `scripts/up.sh`. Default startup remains core + operational `observability`, and `--core-only` remains core only.
- **Existing Operational & HTTP Contracts Preserved**: This feature does not modify runtime authorization logic, Qdrant security trimming filters, HTTP request/response schemas, or the 10-second API timeout budget defined in ADRs 0006, 0007, 0009, and Spec `002-query-api`.
- **Operational Telemetry Boundary Preserved**: Operational telemetry pipelines (`003-operational-observability`, ADRs 0011–0012) remain unchanged in their data hygiene rules; per ADR 0013 and Note 08 (Section 2), Langfuse container logs are intentionally kept out of Alloy/Loki in local and standard deployments (Option A).
- **Query Rewriting Forward Compatibility**: Query rewriting is deferred to a later feature (Note 04); semantic trace models support optional rewrite artifact fields so future pipeline stages can populate them without breaking trace schemas.
- **Evaluation Linking Deferred to Feature 005**: Linking prompt versions directly to automated RAGAS evaluation runs and CI quality gates (ADRs 0014–0016) is out of scope for `004-ai-observability` and will build on the prompt version metadata established here.
- **Local Persistence**: AI observability backing stores in local Docker Compose use named volumes so traces and prompt revisions survive local restarts (and can be wiped cleanly via `docker compose down -v`).
