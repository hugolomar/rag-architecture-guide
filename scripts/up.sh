#!/usr/bin/env bash
set -euo pipefail

FORCE_INGEST=false
MODE=""
MODE_COUNT=0

print_usage() {
  echo "Usage: bash scripts/up.sh [--ingest] [--core-only | --ai-observability | --all]"
  echo "  --ingest            Force re-running the batch ingestion container even if Qdrant already has indexed points."
  echo "  --core-only         Start only the core stack (Qdrant, Keycloak, API) without observability containers."
  echo "  --ai-observability  Start core + AI observability (Langfuse) without operational observability containers."
  echo "  --all               Start core + operational observability + AI observability (Langfuse)."
  echo "  (default)           Start core + operational observability."
}

for arg in "$@"; do
  case "${arg}" in
    --ingest)
      FORCE_INGEST=true
      ;;
    --core-only)
      MODE="core-only"
      MODE_COUNT=$((MODE_COUNT + 1))
      ;;
    --ai-observability)
      MODE="ai-observability"
      MODE_COUNT=$((MODE_COUNT + 1))
      ;;
    --all)
      MODE="all"
      MODE_COUNT=$((MODE_COUNT + 1))
      ;;
    -h|--help)
      print_usage
      exit 0
      ;;
    *)
      echo "Unknown option: ${arg}" >&2
      print_usage >&2
      exit 1
      ;;
  esac
done

if [[ "${MODE_COUNT}" -gt 1 ]]; then
  echo "Error: --core-only, --ai-observability, and --all are mutually exclusive." >&2
  print_usage >&2
  exit 1
fi

if [[ -z "${MODE}" ]]; then
  MODE="default"
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ROOT_DIR}/.env"
COMPOSE_FILE="${ROOT_DIR}/docker/docker-compose.yml"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "Missing ${ENV_FILE}. Copy .env.example to .env and fill required credentials first:" >&2
  echo "  cp .env.example .env" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

ENABLE_OBS=false
ENABLE_AI_OBS=false
case "${MODE}" in
  default)
    ENABLE_OBS=true
    ;;
  core-only)
    ;;
  ai-observability)
    ENABLE_AI_OBS=true
    ;;
  all)
    ENABLE_OBS=true
    ENABLE_AI_OBS=true
    ;;
esac

REQUIRED_VARS=(GEMINI_API_KEY KEYCLOAK_ADMIN KEYCLOAK_ADMIN_PASSWORD KEYCLOAK_DEV_USER_PASSWORD)
if [[ "${ENABLE_OBS}" == "true" ]]; then
  REQUIRED_VARS+=(GRAFANA_ADMIN_USER GRAFANA_ADMIN_PASSWORD)
fi
if [[ "${ENABLE_AI_OBS}" == "true" ]]; then
  REQUIRED_VARS+=(
    LANGFUSE_NEXTAUTH_SECRET
    LANGFUSE_SALT
    LANGFUSE_ENCRYPTION_KEY
    LANGFUSE_POSTGRES_PASSWORD
    LANGFUSE_CLICKHOUSE_PASSWORD
    LANGFUSE_REDIS_PASSWORD
    LANGFUSE_MINIO_ROOT_PASSWORD
    LANGFUSE_INIT_USER_EMAIL
    LANGFUSE_INIT_USER_PASSWORD
    LANGFUSE_PUBLIC_KEY
    LANGFUSE_SECRET_KEY
  )
fi

for required_var in "${REQUIRED_VARS[@]}"; do
  if [[ -z "${!required_var:-}" ]]; then
    echo "Missing required variable '${required_var}' in ${ENV_FILE}" >&2
    exit 1
  fi
done

if [[ "${ENABLE_AI_OBS}" == "true" ]]; then
  if [[ ! "${LANGFUSE_ENCRYPTION_KEY}" =~ ^[0-9a-fA-F]{64}$ ]]; then
    echo "Invalid LANGFUSE_ENCRYPTION_KEY in ${ENV_FILE}: must be exactly 64 hex characters (openssl rand -hex 32)." >&2
    exit 1
  fi
  if [[ ! "${LANGFUSE_PUBLIC_KEY}" =~ ^pk-lf- ]]; then
    echo "Invalid LANGFUSE_PUBLIC_KEY in ${ENV_FILE}: must start with 'pk-lf-'." >&2
    exit 1
  fi
  if [[ ! "${LANGFUSE_SECRET_KEY}" =~ ^sk-lf- ]]; then
    echo "Invalid LANGFUSE_SECRET_KEY in ${ENV_FILE}: must start with 'sk-lf-'." >&2
    exit 1
  fi
fi

COLLECTION="${QDRANT_COLLECTION:-governed_documents}"
COMPOSE_PROFILES_ARGS=()

if [[ "${ENABLE_OBS}" == "true" ]]; then
  COMPOSE_PROFILES_ARGS+=(--profile observability)
else
  export OTEL_EXPORTER_OTLP_ENDPOINT=""
fi

if [[ "${ENABLE_AI_OBS}" == "true" ]]; then
  COMPOSE_PROFILES_ARGS+=(--profile ai-observability)
  export LANGFUSE_ENABLED=true
else
  export LANGFUSE_ENABLED=false
fi

case "${MODE}" in
  default)
    echo "Starting Governed RAG stack (Core + Operational Observability)..."
    ;;
  core-only)
    echo "Starting Governed RAG core stack only (Qdrant, Keycloak, API)..."
    ;;
  ai-observability)
    echo "Starting Governed RAG stack (Core + AI Observability / Langfuse)..."
    ;;
  all)
    echo "Starting Governed RAG stack (Core + Operational Observability + AI Observability)..."
    ;;
esac

docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" "${COMPOSE_PROFILES_ARGS[@]}" up -d --build --wait

EXISTING_POINTS="$(python3 - "${COLLECTION}" <<'PY'
import json
import sys
import urllib.error
import urllib.request

collection = sys.argv[1]
url = f"http://localhost:6333/collections/{collection}"
try:
    with urllib.request.urlopen(url, timeout=5) as resp:
        data = json.load(resp)
    print(int(data.get("result", {}).get("points_count") or 0))
except urllib.error.HTTPError as exc:
    if exc.code == 404:
        print(0)
    else:
        raise
PY
)"

if [[ "${FORCE_INGEST}" == "true" || "${EXISTING_POINTS}" -eq 0 ]]; then
  echo "Running batch ingestion into Qdrant collection '${COLLECTION}'..."
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" --profile ingestion build ingestion
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" run --rm ingestion
else
  echo "Qdrant collection '${COLLECTION}' already contains ${EXISTING_POINTS} points; skipping ingestion (pass --ingest to re-index)."
fi

echo "Seeding local Keycloak dev user passwords from ${ENV_FILE}..."
python3 "${ROOT_DIR}/scripts/seed_keycloak_users.py"

if [[ "${ENABLE_AI_OBS}" == "true" ]]; then
  echo "Seeding baseline synthesis prompt into Langfuse..."
  LANGFUSE_URL="http://localhost:3001" python3 "${ROOT_DIR}/scripts/seed_langfuse_prompts.py"
fi

echo "Local stack ready:"
echo "  API:      http://localhost:8000 (docs: http://localhost:8000/docs)"
echo "  Keycloak: http://localhost:8080 (realm: ${KEYCLOAK_REALM:-enterprise})"
echo "  Qdrant:   http://localhost:6333"
if [[ "${ENABLE_OBS}" == "true" ]]; then
  echo "  Grafana:      http://localhost:3000 (user: ${GRAFANA_ADMIN_USER})"
  echo "  Prometheus:   http://localhost:9090"
  echo "  Alertmanager: http://localhost:9093"
  echo "  Alloy UI:     http://localhost:12345"
  echo "  Loki:         http://localhost:3100/ready"
  echo "  Tempo:        http://localhost:3200/ready"
fi
if [[ "${ENABLE_AI_OBS}" == "true" ]]; then
  echo "  Langfuse:     http://localhost:3001 (user: ${LANGFUSE_INIT_USER_EMAIL})"
fi
