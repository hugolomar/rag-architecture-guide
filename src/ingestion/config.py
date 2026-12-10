"""Pipeline and environment configuration model for batch ingestion.

Container definitions and batch processes are environment-agnostic; all runtime
configuration is injected exclusively via environment variables.
"""

from pathlib import Path

from pydantic import AliasChoices, Field

from src.config import SharedVectorSettings


class IngestionConfig(SharedVectorSettings):
    """Runtime configuration for the governed document ingestion pipeline.

    Inherits shared Qdrant and embedding model settings from SharedVectorSettings
    so batch indexing and online retrieval share identical defaults.
    """

    rag_data_dir: Path = Field(
        default=Path("data/raw"),
        description="Path to the directory containing raw Markdown documents.",
        validation_alias=AliasChoices("RAG_DATA_DIR", "rag_data_dir"),
    )
    rag_manifest_path: Path = Field(
        default=Path("data/manifest.json"),
        description="Path to the corpus governance manifest JSON file.",
        validation_alias=AliasChoices("RAG_MANIFEST_PATH", "rag_manifest_path"),
    )
    # Default batch size of 32 bounds peak process memory below 1.2 GB and prevents
    # CPU cache thrashing on transformer inference (FastEmbed default 256 spikes >13 GB).
    embedding_batch_size: int = Field(
        default=32,
        ge=1,
        le=256,
        description="Batch size for generating embeddings (32 is optimal for CPU inference).",
        validation_alias=AliasChoices("EMBEDDING_BATCH_SIZE", "embedding_batch_size"),
    )
    otel_exporter_otlp_endpoint: str = Field(
        default="",
        description="OpenTelemetry OTLP gRPC receiver endpoint (empty disables network export).",
        validation_alias=AliasChoices("OTEL_EXPORTER_OTLP_ENDPOINT", "otel_exporter_otlp_endpoint"),
    )
    otel_service_name: str = Field(
        default="rag-ingestion",
        description="Service name reported in OpenTelemetry traces, metrics, and logs.",
        validation_alias=AliasChoices("OTEL_SERVICE_NAME", "otel_service_name"),
    )
    otel_export_timeout_seconds: float = Field(
        default=2.0,
        ge=0.1,
        le=10.0,
        description="Bounded timeout in seconds for OTLP export and shutdown flush.",
        validation_alias=AliasChoices("OTEL_EXPORT_TIMEOUT_SECONDS", "otel_export_timeout_seconds"),
    )
