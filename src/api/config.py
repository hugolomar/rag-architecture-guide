"""Application settings and configuration for the Runtime Plane."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class APISettings(BaseSettings):
    """FastAPI runtime configuration loaded from environment variables."""

    # OIDC Configuration
    oidc_public_key: str = ""
    oidc_jwks_url: str = ""
    oidc_expected_issuer: str = "http://localhost:8080/realms/enterprise"
    oidc_expected_audience: str = "rag-query-api"

    # Qdrant Configuration
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333
    qdrant_collection: str = "governed_documents"
    qdrant_in_memory: bool = False

    # Embedding Model Configuration
    dense_model_name: str = "BAAI/bge-small-en-v1.5"
    sparse_model_name: str = "Qdrant/bm25"

    # Generation Model Configuration
    llm_model_name: str = "gemini/gemini-3.8-flash"
    gemini_api_key: SecretStr = SecretStr("")
    litellm_local_model_cost_map: bool = True
    use_mock_generation: bool = False

    # Operational Limits & Telemetry
    timeout_budget_seconds: float = 10.0
    otlp_endpoint: str = "http://localhost:4317"
    service_name: str = "rag-query-api"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )
