"""Contract test verifying docker-compose service configuration integrity.

Enforces that every environment variable declared for services in docker-compose.yml
maps to an existing settings field in the corresponding service configuration model.
"""

from pathlib import Path

import pytest
import yaml

from src.api.config import APISettings
from src.ingestion.config import IngestionConfig

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT / "docker" / "docker-compose.yml"


def test_compose_file_exists() -> None:
    """Verify docker-compose.yml exists."""
    assert COMPOSE_FILE.exists(), f"Missing docker-compose.yml at {COMPOSE_FILE}"


def test_compose_api_env_vars_map_to_api_settings() -> None:
    """Assert all environment variables declared for 'api' map to APISettings fields.

    Prevents silent drift where docker-compose sets a variable (e.g. QDRANT_COLLECTION_NAME)
    that APISettings does not read (which expects qdrant_collection).
    """
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    api_service = compose_data.get("services", {}).get("api", {})
    env_list = api_service.get("environment", [])

    env_keys: list[str] = []
    for item in env_list:
        if isinstance(item, str):
            key = item.split("=")[0].strip()
            env_keys.append(key)
        elif isinstance(item, dict):
            env_keys.extend(item.keys())

    # Valid settings fields in APISettings (case-insensitive in pydantic-settings)
    valid_settings_fields = {field.lower() for field in APISettings.model_fields.keys()}

    unmapped_keys = []
    for k in env_keys:
        k_lower = k.lower()
        if k_lower not in valid_settings_fields:
            unmapped_keys.append(k)

    assert not unmapped_keys, (
        f"docker-compose.yml 'api' service declares environment variables that do not "
        f"map to APISettings fields: {unmapped_keys}. "
        f"Available APISettings fields: {sorted(valid_settings_fields)}"
    )


def test_compose_ingestion_env_vars_map_to_ingestion_config() -> None:
    """Assert all environment variables declared for 'ingestion' map to IngestionConfig fields."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    ingestion_service = compose_data.get("services", {}).get("ingestion", {})
    env_list = ingestion_service.get("environment", [])

    env_keys: list[str] = []
    for item in env_list:
        if isinstance(item, str):
            key = item.split("=")[0].strip()
            env_keys.append(key)
        elif isinstance(item, dict):
            env_keys.extend(item.keys())

    valid_config_fields = {field.lower() for field in IngestionConfig.model_fields.keys()}

    unmapped_keys = []
    for k in env_keys:
        k_lower = k.lower()
        if k_lower not in valid_config_fields:
            unmapped_keys.append(k)

    assert not unmapped_keys, (
        f"docker-compose.yml 'ingestion' service declares environment variables that do not "
        f"map to IngestionConfig fields: {unmapped_keys}. "
        f"Available IngestionConfig fields: {sorted(valid_config_fields)}"
    )


def test_compose_ingestion_and_api_share_collection_and_model() -> None:
    """Assert ingestion and api services target the exact same Qdrant collection and models."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services = compose_data.get("services", {})

    def _env_dict(service_name: str) -> dict[str, str]:
        env_list = services.get(service_name, {}).get("environment", [])
        result: dict[str, str] = {}
        for item in env_list:
            if isinstance(item, str) and "=" in item:
                k, v = item.split("=", 1)
                result[k.strip()] = v.strip()
            elif isinstance(item, dict):
                for k, v in item.items():
                    result[str(k)] = str(v)
        return result

    ing_env = _env_dict("ingestion")
    api_env = _env_dict("api")
    assert ing_env.get("QDRANT_COLLECTION") == api_env.get("QDRANT_COLLECTION")
    assert ing_env.get("DENSE_MODEL_NAME") == api_env.get("DENSE_MODEL_NAME")
    assert ing_env.get("SPARSE_MODEL_NAME") == api_env.get("SPARSE_MODEL_NAME")


def test_ingestion_and_api_settings_share_identical_vector_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Assert IngestionConfig and APISettings resolve identical defaults for shared vector contract."""
    for var in (
        "QDRANT_HOST",
        "QDRANT_PORT",
        "QDRANT_COLLECTION",
        "DENSE_MODEL_NAME",
        "SPARSE_MODEL_NAME",
        "FASTEMBED_CACHE_PATH",
        "LOG_LEVEL",
    ):
        monkeypatch.delenv(var, raising=False)

    ing = IngestionConfig(_env_file=None)
    api = APISettings(_env_file=None)

    assert ing.qdrant_host == api.qdrant_host
    assert ing.qdrant_port == api.qdrant_port
    assert ing.qdrant_collection == api.qdrant_collection == "governed_documents"
    assert ing.dense_model_name == api.dense_model_name == "BAAI/bge-small-en-v1.5"
    assert ing.sparse_model_name == api.sparse_model_name == "Qdrant/bm25"
    assert ing.fastembed_cache_path == api.fastembed_cache_path
    assert ing.log_level == api.log_level == "INFO"

    monkeypatch.setenv("QDRANT_COLLECTION", "shared_custom_collection")
    assert IngestionConfig(_env_file=None).qdrant_collection == "shared_custom_collection"
    assert APISettings(_env_file=None).qdrant_collection == "shared_custom_collection"


def test_compose_api_declares_required_oidc_and_llm_runtime_env() -> None:
    """Assert api service wires OIDC JWKS validation and LLM gateway environment keys."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    api_env_list = compose_data.get("services", {}).get("api", {}).get("environment", [])
    declared_keys = {
        item.split("=", 1)[0].strip() for item in api_env_list if isinstance(item, str)
    }

    required_keys = {
        "OIDC_JWKS_URL",
        "OIDC_EXPECTED_ISSUER",
        "OIDC_EXPECTED_AUDIENCE",
        "GEMINI_API_KEY",
        "LLM_MODEL_NAME",
    }
    missing = required_keys - declared_keys
    assert not missing, f"docker-compose.yml 'api' service missing runtime keys: {sorted(missing)}"


def test_compose_keycloak_imports_realm_without_hardcoded_admin_password() -> None:
    """Assert keycloak mounts the dev realm and injects admin password from environment."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    keycloak = compose_data.get("services", {}).get("keycloak", {})

    command = str(keycloak.get("command", ""))
    assert "--import-realm" in command

    volumes = keycloak.get("volumes", [])
    assert "./keycloak:/opt/keycloak/data/import:ro" in volumes

    env_list = keycloak.get("environment", [])
    admin_pwd_entries = [
        item
        for item in env_list
        if isinstance(item, str) and item.startswith("KEYCLOAK_ADMIN_PASSWORD=")
    ]
    assert len(admin_pwd_entries) == 1
    assert "${KEYCLOAK_ADMIN_PASSWORD" in admin_pwd_entries[0]


def test_model_warmup_sources_models_from_shared_vector_settings() -> None:
    """Assert Dockerfiles, warmup script, and CI workflow source models from SharedVectorSettings."""
    targets = [
        ROOT / "docker" / "Dockerfile.api",
        ROOT / "docker" / "Dockerfile.ingestion",
        ROOT / "scripts" / "warmup_models.sh",
        ROOT / ".github" / "workflows" / "ci.yml",
    ]
    for path in targets:
        content = path.read_text(encoding="utf-8")
        assert "bge-large-en-v1.5" not in content, (
            f"{path.relative_to(ROOT)} still references unused BAAI/bge-large-en-v1.5"
        )
        assert "SharedVectorSettings" in content, (
            f"{path.relative_to(ROOT)} must source model identifiers from SharedVectorSettings"
        )


def test_compose_decouples_ingestion_profile_and_dependencies() -> None:
    """Assert ingestion uses an explicit profile and only depends on Qdrant, while API boots without re-ingesting."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services = compose_data.get("services", {})

    ingestion = services.get("ingestion", {})
    assert "ingestion" in ingestion.get("profiles", []), (
        "docker-compose.yml 'ingestion' service must declare profiles: ['ingestion'] so 'compose up' does not re-ingest on every restart"
    )
    assert set(ingestion.get("depends_on", {}).keys()) == {"qdrant"}, (
        "docker-compose.yml 'ingestion' service must depend only on 'qdrant'"
    )

    api = services.get("api", {})
    assert set(api.get("depends_on", {}).keys()) == {"qdrant", "keycloak"}, (
        "docker-compose.yml 'api' service must depend on 'qdrant' and 'keycloak' without blocking startup on 'ingestion'"
    )


# ==========================================
# OBSERVABILITY STACK COMPOSE CONTRACTS
# ==========================================


def test_compose_observability_services_use_pinned_images_profiles_limits_and_healthchecks() -> (
    None
):
    """Assert all six observability services declare profiles, pinned tags, mem_limit, and healthchecks."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services = compose_data.get("services", {})
    expected_obs = ("alloy", "prometheus", "alertmanager", "loki", "tempo", "grafana")

    for name in expected_obs:
        svc = services.get(name)
        assert svc is not None, f"Missing observability service '{name}' in docker-compose.yml"
        assert "observability" in svc.get("profiles", []), (
            f"Service '{name}' must belong to profiles: ['observability']"
        )
        image = str(svc.get("image", ""))
        assert ":" in image and not image.endswith(":latest"), (
            f"Service '{name}' must use a pinned non-latest image tag, got '{image}'"
        )
        assert svc.get("mem_limit"), f"Service '{name}' must declare an explicit mem_limit"
        assert svc.get("healthcheck"), f"Service '{name}' must declare a healthcheck"


def test_compose_restricts_docker_sock_readonly_strictly_to_alloy() -> None:
    """Assert /var/run/docker.sock is mounted read-only exclusively on alloy."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services = compose_data.get("services", {})

    for name, svc in services.items():
        volumes = [str(v) for v in svc.get("volumes", [])]
        docker_sock_mounts = [v for v in volumes if "/var/run/docker.sock" in v]
        if name == "alloy":
            assert docker_sock_mounts == ["/var/run/docker.sock:/var/run/docker.sock:ro"]
        else:
            assert not docker_sock_mounts, (
                f"Service '{name}' must not mount /var/run/docker.sock: {docker_sock_mounts}"
            )


def test_compose_wires_otlp_single_dash_and_grafana_env_auth_without_hardcoded_password() -> None:
    """Assert OTLP single-dash interpolation on api/ingestion and mandatory Grafana auth via env."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services = compose_data.get("services", {})

    for svc_name in ("api", "ingestion"):
        env_list = [str(item) for item in services[svc_name].get("environment", [])]
        assert (
            "OTEL_EXPORTER_OTLP_ENDPOINT=${OTEL_EXPORTER_OTLP_ENDPOINT-http://alloy:4317}"
            in env_list
        )

    grafana_env = [str(item) for item in services["grafana"].get("environment", [])]
    assert "GF_AUTH_ANONYMOUS_ENABLED=false" in grafana_env
    assert "GF_SECURITY_ADMIN_USER=${GRAFANA_ADMIN_USER:-admin}" in grafana_env
    assert "GF_SECURITY_ADMIN_PASSWORD=${GRAFANA_ADMIN_PASSWORD:-}" in grafana_env

    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("OTEL_EXPORTER_OTLP_ENDPOINT=", "GRAFANA_ADMIN_USER=", "GRAFANA_ADMIN_PASSWORD="):
        assert key in env_example, f".env.example missing required observability key '{key}'"


# ==========================================
# AI OBSERVABILITY STACK COMPOSE CONTRACTS
# ==========================================


def test_compose_ai_observability_services_use_pinned_images_profiles_limits_and_healthchecks() -> (
    None
):
    """Assert all six ai-observability services declare profiles, pinned tags, mem_limit, and healthchecks."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services = compose_data.get("services", {})
    expected_ai = (
        "langfuse-postgres",
        "langfuse-clickhouse",
        "langfuse-redis",
        "langfuse-minio",
        "langfuse-worker",
        "langfuse-web",
    )

    for name in expected_ai:
        svc = services.get(name)
        assert svc is not None, f"Missing ai-observability service '{name}' in docker-compose.yml"
        assert "ai-observability" in svc.get("profiles", []), (
            f"Service '{name}' must belong to profiles: ['ai-observability']"
        )
        image = str(svc.get("image", ""))
        assert ":" in image and not image.endswith(":latest"), (
            f"Service '{name}' must use a pinned non-latest image tag, got '{image}'"
        )
        assert svc.get("mem_limit"), f"Service '{name}' must declare an explicit mem_limit"
        assert svc.get("healthcheck"), f"Service '{name}' must declare a healthcheck"

        ports = svc.get("ports", [])
        if name == "langfuse-web":
            assert ports == ["3001:3000"]
        else:
            assert not ports, f"Service '{name}' must not expose host ports: {ports}"


def test_compose_langfuse_isolation_logging_and_headless_init_env() -> None:
    """Assert Langfuse services enforce non-debug JSON logs, no OTel export, and env-based init."""
    compose_data = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services = compose_data.get("services", {})

    for name in ("langfuse-web", "langfuse-worker"):
        env_list = [str(item) for item in services[name].get("environment", [])]
        assert "LANGFUSE_LOG_LEVEL=warn" in env_list
        assert "LANGFUSE_LOG_FORMAT=json" in env_list
        assert "TELEMETRY_ENABLED=false" in env_list
        assert not any(item.startswith("OTEL_EXPORTER_OTLP_ENDPOINT=") for item in env_list)

    web_env = [str(item) for item in services["langfuse-web"].get("environment", [])]
    assert "NEXTAUTH_URL=http://localhost:3001" in web_env
    for init_key in (
        "LANGFUSE_INIT_ORG_ID=${LANGFUSE_INIT_ORG_ID",
        "LANGFUSE_INIT_PROJECT_ID=${LANGFUSE_INIT_PROJECT_ID",
        "LANGFUSE_INIT_PROJECT_PUBLIC_KEY=${LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_INIT_PROJECT_SECRET_KEY=${LANGFUSE_SECRET_KEY",
        "LANGFUSE_INIT_USER_EMAIL=${LANGFUSE_INIT_USER_EMAIL",
        "LANGFUSE_INIT_USER_PASSWORD=${LANGFUSE_INIT_USER_PASSWORD",
    ):
        assert any(item.startswith(init_key) for item in web_env), (
            f"langfuse-web missing env-sourced '{init_key}'"
        )

    volumes = compose_data.get("volumes", {})
    for vol_name in (
        "langfuse_postgres_data",
        "langfuse_clickhouse_data",
        "langfuse_redis_data",
        "langfuse_minio_data",
    ):
        assert vol_name in volumes, f"Missing named volume '{vol_name}'"
