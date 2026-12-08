#!/usr/bin/env bash
set -euo pipefail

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

echo "Starting Governed RAG local stack (Qdrant, Keycloak, Ingestion, API)..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d --build --wait

echo "Seeding local Keycloak dev user passwords from ${ENV_FILE}..."
python3 "${ROOT_DIR}/scripts/seed_keycloak_users.py"

echo "Local stack ready:"
echo "  API:      http://localhost:8000 (docs: http://localhost:8000/docs)"
echo "  Keycloak: http://localhost:8080 (realm: ${KEYCLOAK_REALM:-enterprise})"
echo "  Qdrant:   http://localhost:6333"
