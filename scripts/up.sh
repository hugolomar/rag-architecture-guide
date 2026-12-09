#!/usr/bin/env bash
set -euo pipefail

FORCE_INGEST=false
for arg in "$@"; do
  case "${arg}" in
    --ingest)
      FORCE_INGEST=true
      ;;
    -h|--help)
      echo "Usage: bash scripts/up.sh [--ingest]"
      echo "  --ingest  Force re-running the batch ingestion container even if Qdrant already has indexed points."
      exit 0
      ;;
    *)
      echo "Unknown option: ${arg}"
      echo "Usage: bash scripts/up.sh [--ingest]"
      exit 1
      ;;
  esac
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ROOT_DIR}/.env"
COMPOSE_FILE="${ROOT_DIR}/docker/docker-compose.yml"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "Missing ${ENV_FILE}. Copy .env.example to .env and fill GEMINI_API_KEY and Keycloak passwords first:"
  echo "  cp .env.example .env"
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

for required_var in GEMINI_API_KEY KEYCLOAK_ADMIN KEYCLOAK_ADMIN_PASSWORD KEYCLOAK_DEV_USER_PASSWORD; do
  if [[ -z "${!required_var:-}" ]]; then
    echo "Missing required variable '${required_var}' in ${ENV_FILE}"
    exit 1
  fi
done

COLLECTION="${QDRANT_COLLECTION:-governed_documents}"

echo "Starting Governed RAG runtime stack (Qdrant, Keycloak, API)..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d --build --wait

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

echo "Local stack ready:"
echo "  API:      http://localhost:8000 (docs: http://localhost:8000/docs)"
echo "  Keycloak: http://localhost:8080 (realm: ${KEYCLOAK_REALM:-enterprise})"
echo "  Qdrant:   http://localhost:6333"
