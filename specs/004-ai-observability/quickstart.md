# Quickstart & End-to-End Validation Guide: `004-ai-observability`

**Branch**: `004-ai-observability` | **Spec**: [spec.md](spec.md) | **Data Model**: [data-model.md](data-model.md) | **Contracts**: [contracts/ai-observability-ports-and-deployment.md](contracts/ai-observability-ports-and-deployment.md)

This guide defines the runnable verification scenarios proving that semantic AI tracing, governed prompt versioning/rollback, local fallback resilience, pre-export redaction, and cross-plane data isolation work end-to-end.

---

## 1. Prerequisites

1. Docker Engine + Docker Compose v2 running on a host with at least **12–16 GB RAM** available when launching `--ai-observability` or `--all`.
2. `uv` installed locally with locked dependencies synced:
   ```bash
   uv sync --frozen
   ```
3. Local `.env` populated from `.env.example` (including `GEMINI_API_KEY`, Keycloak admin/dev user passwords, Grafana admin credentials, and the new Langfuse local bootstrap variables: `LANGFUSE_NEXTAUTH_SECRET`, `LANGFUSE_SALT`, `LANGFUSE_ENCRYPTION_KEY`, `LANGFUSE_POSTGRES_PASSWORD`, `LANGFUSE_CLICKHOUSE_PASSWORD`, `LANGFUSE_REDIS_PASSWORD`, `LANGFUSE_MINIO_ROOT_PASSWORD`, `LANGFUSE_INIT_USER_EMAIL`, `LANGFUSE_INIT_USER_PASSWORD`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`).

---

## 2. Automated Quality Gates (Offline Verification)

Run the repository quality suite before starting live containers:

```bash
bash scripts/check.sh
```

**Expected outcome**:
- `ruff check` and `ruff format --check` pass with zero warnings.
- `mypy --strict` passes across `src/`, `tests/`, and `evals/` on Python 3.14.
- `lint-imports` (`import-linter`) passes all boundary contracts, confirming zero `langfuse` or `src.adapters.ai_observability` imports in `src.domain`, `src.orchestration`, or `src.api.routes`.
- `pytest -m unit` and `pytest -m contract` pass 100%, verifying:
  - Nominal `abc.ABC` inheritance for `PromptRegistryPort` and `AIObservabilityPort`.
  - Dual `<evidence>` rendering in `PromptBuilder` (`[CHUNK_TEXT_OMITTED]` in trace-bound prompts).
  - Default credential + email scrubbing and custom regex redaction in `AITraceRedactor`.
  - `60s` TTL prompt cache, `1.5s` timeout fallback, and malformed-template rejection.
  - Compose service contracts (pinned tags, `mem_limit`, healthchecks, `3001:3000` port mapping, Alloy allow-list excluding `langfuse-*`).

---

## 3. Startup Mode Matrix Validation (`FR-012`, `FR-013`, `SC-006`)

### 3.1 Conflicting Flags Rejection
```bash
bash scripts/up.sh --core-only --ai-observability
```
**Expected outcome**: Exits immediately with status `1` and a usage message; zero containers mutated.

### 3.2 Core + AI Observability Only (`--ai-observability`)
```bash
bash scripts/up.sh --ai-observability
```
**Expected outcome**:
- Starts `qdrant`, `keycloak`, `api`, and the 6 `ai-observability` services (`langfuse-postgres`, `langfuse-clickhouse`, `langfuse-redis`, `langfuse-minio`, `langfuse-worker`, `langfuse-web`), all reaching `healthy` state.
- Does **not** start `alloy`, `prometheus`, `alertmanager`, `loki`, `tempo`, or `grafana`.
- Automatically executes idempotent prompt seeding (`scripts/seed_langfuse_prompts.py`), ensuring `rag-synthesis` v1 exists with `staging` and `production` labels.
- Langfuse UI is reachable at `http://localhost:3001`.

### 3.3 Full Dual-Plane Stack (`--all`)
```bash
bash scripts/up.sh --all
```
**Expected outcome**:
- Both operational observability (`Grafana` on `http://localhost:3000`) and AI observability (`Langfuse` on `http://localhost:3001`) run side-by-side with zero port conflicts.

---

## 4. End-to-End Semantic Tracing & Cross-Plane Isolation (`SC-001`, `SC-004`)

1. Acquire a Keycloak JWT bearer token for a seeded dev user (e.g., engineering user) from `http://localhost:8080/realms/enterprise/protocol/openid-connect/token`.
2. Execute an authenticated `POST http://localhost:8000/query` request containing a synthetic email and token fragment in the query text (e.g., `"What options configure awslogs? Contact alice@example.com or Bearer secret123"`).
3. Record the `trace_id` returned in the `QueryResponse` JSON and `X-Request-ID` response header.

**Expected outcomes**:
- **In Langfuse (`http://localhost:3001` or Public API `GET /api/public/traces/{trace_id}`)**:
  - Trace appears within 15 seconds under the exact `trace_id`, tagged with `behavior:ground_answer` and `prompt_stage:production`.
  - `user_id` matches the opaque JWT `sub` claim; `metadata.request_id` matches `X-Request-ID`.
  - `alice@example.com` is scrubbed to `[REDACTED_EMAIL]` and `Bearer secret123` is scrubbed to `Bearer [REDACTED]`.
  - Child `rag.retrieval` span lists `doc_id`, `chunk_id`, `rank`, and `score` with **zero chunk text**.
  - Child `rag.generation` observation records model ID, latency, token counts, prompt version, and `input` where `<evidence>` blocks contain `[CHUNK_TEXT_OMITTED]`—**zero document body text**.
- **In Operational Backends (Loki `http://localhost:3100` & Tempo `http://localhost:3200`)**:
  - Searching Loki and Tempo for `trace_id` returns the operational audit log and `api.query` / `query.*` operational spans, including `query.prompt_resolution` (`prompt.source="remote"` or `"cache"`).
  - Searching Loki across `{job=~".+"}` for `"awslogs"`, `"alice@example.com"`, or `service_name=~"langfuse.*"` returns **0 matches** (`FR-009`, `FR-010`).

---

## 5. Zero-Redeploy Prompt Promotion / Rollback (`SC-002`)

1. In Langfuse (`http://localhost:3001`), create **version 2** of `rag-synthesis` (keeping `{{query}}` and `{{evidence}}` placeholders) and assign it only the `staging` label (keeping `production` on version 1).
2. Restart or reconfigure `api` with `LANGFUSE_PROMPT_STAGE=staging` (no image rebuild or code change) and submit a query.
3. Move the `staging` label back to version 1 in Langfuse UI, wait `60s` for TTL expiry, and submit a second query.

**Expected outcome**:
- First query trace records `prompt_version=2`, `prompt_stage="staging"`, `prompt_source="remote"`.
- Second query trace automatically rolls back to `prompt_version=1` with zero container restarts or code changes.

---

## 6. Outage Resilience & Deterministic Local Fallback (`SC-003`)

1. Stop `langfuse-web` while keeping core + operational observability running:
   ```bash
   docker compose --env-file .env -f docker/docker-compose.yml stop langfuse-web
   ```
2. Wait `60s` for the in-memory prompt cache TTL to expire (or restart `api` cold while `langfuse-web` is down) and execute `POST http://localhost:8000/query`.

**Expected outcome**:
- `api` starts and responds `200 OK` well within the `10.0s` timeout budget (prompt fetch aborts cleanly at `<= 1.5s`).
- Query returns the exact governed answer using the deterministic built-in local fallback prompt.
- Prometheus (`http://localhost:9090`) increments `ai_observability_prompt_fallback_total{stage="production"}` and Loki records a scrubbed `WARNING` at `stage="ai_observability.fallback"`.

---

## 7. Teardown

```bash
docker compose --env-file .env -f docker/docker-compose.yml --profile observability --profile ai-observability down
```
*(Append `-v` only when you want to wipe persisted Qdrant, Prometheus/Loki/Tempo/Grafana, and Langfuse volumes.)*
