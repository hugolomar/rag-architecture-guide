# Quickstart Guide: Governed Query API and RAG Runtime

**Feature**: `002-query-api`  
**Date**: 2026-12-02  
**Status**: Ready  

---

## 1. Prerequisites & Environment Setup

Ensure the virtual environment is locked and required dependencies are installed:

```bash
# Verify environment and dependencies
uv sync

# Ensure offline embedding models are cached locally (for host runs & integration tests)
bash scripts/warmup_models.sh
```

---

## 2. Running Local Verification Suites

Execute the test pyramid according to `.agents/rules/testing-standards.md`:

```bash
# 1. Run full Stage A gate (Ruff, mypy --strict, import-linter, unit, contract, suite integrity)
bash scripts/check.sh

# 2. Run integration tests (requires Docker for Qdrant Testcontainers)
uv run pytest tests/integration -m integration

# 3. Run evaluation development suite (20 cases via evals/harness.py)
uv run pytest evals/runners/test_retrieval_dev.py -m dev

# 4. Run PR validation gate suite (6 blocking cases)
uv run pytest evals/runners/test_regression_val.py -m validation

# 5. Run harness self-check (evaluates scoring harness invariants)
uv run pytest evals/test_harness_selfcheck.py

# 6. Optional release gate runner (requires RAG_PROTECTED_SUITE_PATH or hold-out suite; skips locally)
uv run pytest evals/runners/test_release_gate.py
```

---

## 3. Starting the Full Local Stack (Single Command)

Copy `.env.example` to `.env` (gitignored) and set `GEMINI_API_KEY`, `KEYCLOAK_ADMIN_PASSWORD`, and `KEYCLOAK_DEV_USER_PASSWORD`:

```bash
cp .env.example .env
# Edit .env with your Google AI Studio GEMINI_API_KEY and local Keycloak dev passwords

# Start Qdrant, Keycloak (auto-importing enterprise realm), and Query API.
# Runs initial batch ingestion automatically when Qdrant has no indexed points;
# subsequent starts reuse the persisted volume (pass --ingest to force re-indexing).
bash scripts/up.sh
```

Verify the API health probe:
```bash
curl -s http://localhost:8000/healthz
# Expected: {"status":"ok"}
```

---

## 4. Obtaining a Real Keycloak Bearer Token (Local Dev)

Request a JWT access token from Keycloak for any persona in `tests/fixtures/identity/users.json` (for example `jordan.lee`, member of `all-employees` and `engineering-core`):

```bash
set -a
source .env
set +a

TOKEN=$(curl -s -X POST "http://localhost:8080/realms/enterprise/protocol/openid-connect/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "client_id=rag-cli" \
  -d "grant_type=password" \
  -d "username=jordan.lee" \
  -d "password=${KEYCLOAK_DEV_USER_PASSWORD}" | python3 -c "import json,sys; print(json.load(sys.stdin)['access_token'])")
```

*(Optional `.env` overrides shared across ingestion and API: `QDRANT_COLLECTION`, `DENSE_MODEL_NAME`, `SPARSE_MODEL_NAME`, `EMBEDDING_THREADS`, and `LOG_LEVEL`.)*

---

## 5. Testing Endpoints via cURL

### 5.1. Authorized Query (`ground_answer`)

```bash
curl -s -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${TOKEN}" \
  -d '{
    "query": "Which awslogs log options set the CloudWatch region and the log group name?",
    "top_k": 3
  }' | python3 -m json.tool
```

**Expected Response (200 OK):**
```json
{
  "answer": "The awslogs-region option sets the CloudWatch region and the awslogs-group option sets the log group name.",
  "behavior": "ground_answer",
  "citations": [
    {
      "doc_id": "DOC-ENG-001",
      "chunk_id": "DOC-ENG-001#c0"
    }
  ],
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "latency_ms": 312.4
}
```

### 5.2. Unauthorized Query / Restricted Document (`abstain`)

Because retrieval never probes outside the caller's authorized scope, unauthorized matches (such as leadership-restricted compensation policies queried by `jordan.lee`) produce the uniform `abstain` response during synthesis without disclosing whether a restricted document exists:

```bash
curl -s -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${TOKEN}" \
  -d '{
    "query": "What are the confidential executive salary compensation bands?",
    "top_k": 3
  }' | python3 -m json.tool
```

**Expected Response (200 OK):**
```json
{
  "answer": "I do not have sufficient information to answer this inquiry based on verified documentation.",
  "behavior": "abstain",
  "citations": [],
  "trace_id": "6a9e2f3577b34da6a3ce929d0e0e8821",
  "latency_ms": 245.2
}
```

### 5.3. Missing / Invalid Authentication (`401 Unauthorized`)

```bash
curl -i -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -d '{"query": "Hello world"}'
```

**Expected Response (401 Unauthorized):**
```json
{
  "detail": "Missing or invalid authorization token",
  "error_code": "authentication_error"
}
```

---

## 6. OpenAPI Contract Linting

Verify that the OpenAPI specification complies with Spectral linting rules:

```bash
npx @stoplight/spectral-cli lint specs/002-query-api/contracts/openapi.yaml --fail-severity=error
```
