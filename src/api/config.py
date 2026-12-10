"""Application settings and configuration for the Runtime Plane."""

from pydantic import AliasChoices, Field, SecretStr

from src.config import SharedVectorSettings


class APISettings(SharedVectorSettings):
    """FastAPI runtime configuration loaded from environment variables.

    Inherits shared Qdrant and embedding model settings from SharedVectorSettings
    to ensure identical vectorization and collection contracts with ingestion.
    """

    # OIDC Configuration
    oidc_public_key: str = ""
    oidc_jwks_url: str = ""
    oidc_expected_issuer: str = "http://localhost:8080/realms/enterprise"
    oidc_expected_audience: str = "rag-query-api"

    # Qdrant Configuration
    qdrant_in_memory: bool = False

    # Generation Model Configuration
    llm_model_name: str = "gemini/gemini-3.8-flash"
    gemini_api_key: SecretStr = SecretStr("")
    litellm_local_model_cost_map: bool = True
    use_mock_generation: bool = False

    # Operational Limits & Telemetry
    timeout_budget_seconds: float = 10.0
    otel_exporter_otlp_endpoint: str = Field(
        default="",
        description="OpenTelemetry OTLP gRPC receiver endpoint (empty disables network export).",
        validation_alias=AliasChoices(
            "OTEL_EXPORTER_OTLP_ENDPOINT",
            "otel_exporter_otlp_endpoint",
        ),
    )
    otel_service_name: str = Field(
        default="rag-query-api",
        description="Service name reported in OpenTelemetry traces, metrics, and logs.",
        validation_alias=AliasChoices(
            "OTEL_SERVICE_NAME",
            "otel_service_name",
        ),
    )
    otel_export_timeout_seconds: float = Field(
        default=2.0,
        ge=0.1,
        le=10.0,
        description="Bounded timeout in seconds for OTLP export and shutdown flush.",
        validation_alias=AliasChoices(
            "OTEL_EXPORT_TIMEOUT_SECONDS",
            "otel_export_timeout_seconds",
        ),
    )
