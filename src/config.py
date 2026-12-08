"""Shared infrastructure configuration settings for vector storage and embeddings.

Provides a single source of truth for Qdrant connection parameters, collection
naming, and FastEmbed model identities shared across the Data Plane (ingestion)
and Runtime Plane (Query API).
"""

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SharedVectorSettings(BaseSettings):
    """Base settings defining the shared vector store and embedding contract."""

    # Vector Store Configuration
    qdrant_host: str = Field(
        default="localhost",
        description="Hostname or IP address of the Qdrant vector database.",
        validation_alias=AliasChoices("QDRANT_HOST", "qdrant_host"),
    )
    qdrant_port: int = Field(
        default=6333,
        description="REST/HTTP port for Qdrant service.",
        validation_alias=AliasChoices("QDRANT_PORT", "qdrant_port"),
    )
    qdrant_collection: str = Field(
        default="governed_documents",
        description="Target Qdrant collection name shared between ingestion and retrieval.",
        validation_alias=AliasChoices("QDRANT_COLLECTION", "qdrant_collection"),
    )

    # Embedding Model Configuration (must match between ingestion and query)
    dense_model_name: str = Field(
        default="BAAI/bge-small-en-v1.5",
        description="FastEmbed dense ONNX embedding model identifier.",
        validation_alias=AliasChoices("DENSE_MODEL_NAME", "dense_model_name"),
    )
    sparse_model_name: str = Field(
        default="Qdrant/bm25",
        description="FastEmbed sparse lexical model identifier.",
        validation_alias=AliasChoices("SPARSE_MODEL_NAME", "sparse_model_name"),
    )
    fastembed_cache_path: str | None = Field(
        default=None,
        description="Optional persistent directory path for pre-cached FastEmbed model weights.",
        validation_alias=AliasChoices("FASTEMBED_CACHE_PATH", "fastembed_cache_path"),
    )
    embedding_threads: int | None = Field(
        default=None,
        ge=1,
        le=32,
        description="Optional ONNX CPU thread cap for FastEmbed inference.",
        validation_alias=AliasChoices("EMBEDDING_THREADS", "embedding_threads"),
    )

    # Shared Operational Telemetry
    log_level: str = Field(
        default="INFO",
        description="Structured logging verbosity (DEBUG, INFO, WARNING, ERROR).",
        validation_alias=AliasChoices("LOG_LEVEL", "log_level"),
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )
