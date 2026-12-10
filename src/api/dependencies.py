"""Dependency injection providers and component factories for FastAPI composition root."""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from qdrant_client import QdrantClient

from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
from src.adapters.embeddings.fastembed_adapter import FastEmbedAdapter
from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter
from src.adapters.generation.mock_adapter import MockGenerationAdapter
from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.api.config import APISettings
from src.domain.ports.generation import GenerationPort
from src.domain.ports.identity import TokenValidatorPort
from src.domain.ports.retrieval import RetrievalPort
from src.orchestration.query_orchestrator import QueryOrchestrator


def build_qdrant_client(settings: APISettings) -> QdrantClient:
    """Construct a QdrantClient from runtime settings."""
    if settings.qdrant_in_memory:
        return QdrantClient(":memory:")
    return QdrantClient(
        host=settings.qdrant_host,
        port=settings.qdrant_port,
        timeout=max(1, int(settings.timeout_budget_seconds)),
    )


def build_embedder(settings: APISettings) -> FastEmbedAdapter:
    """Construct the FastEmbed vectorization adapter from runtime settings."""
    return FastEmbedAdapter(
        dense_model_name=settings.dense_model_name,
        sparse_model_name=settings.sparse_model_name,
        cache_dir=settings.fastembed_cache_path,
        threads=settings.embedding_threads,
    )


def build_retriever(
    settings: APISettings,
    client: QdrantClient,
    embedder: FastEmbedAdapter,
) -> QdrantRetrievalAdapter:
    """Construct the Qdrant hybrid retrieval adapter from runtime settings."""
    return QdrantRetrievalAdapter(
        client=client,
        embedder=embedder,
        collection_name=settings.qdrant_collection,
    )


def build_generator(settings: APISettings) -> GenerationPort:
    """Construct the configured generation adapter (Mock or LiteLLM)."""
    if settings.use_mock_generation:
        return MockGenerationAdapter()
    return LiteLLMGenerationAdapter(
        model_name=settings.llm_model_name,
        timeout=settings.timeout_budget_seconds,
        api_key=settings.gemini_api_key.get_secret_value() or None,
    )


def build_token_validator(settings: APISettings) -> TokenValidatorPort:
    """Construct the OIDC JWT token validator adapter from runtime settings."""
    return OIDCValidatorAdapter(
        public_key=settings.oidc_public_key,
        jwks_url=settings.oidc_jwks_url,
        expected_issuer=settings.oidc_expected_issuer,
        expected_audience=settings.oidc_expected_audience,
    )


def build_telemetry_manager(settings: APISettings) -> TelemetryManager:
    """Construct the OpenTelemetry manager from runtime settings."""
    return TelemetryManager(
        service_name=settings.otel_service_name,
        log_level=settings.log_level,
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
        export_timeout_seconds=settings.otel_export_timeout_seconds,
    )


@lru_cache
def get_settings() -> APISettings:
    """Provide cached application settings."""
    return APISettings()


def get_token_validator(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
) -> TokenValidatorPort:
    """Wire or retrieve singleton OIDC token validator adapter."""
    validator: TokenValidatorPort | None = getattr(request.app.state, "token_validator", None)
    if validator is None:
        validator = build_token_validator(settings)
        request.app.state.token_validator = validator
    return validator


def get_qdrant_client(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
) -> QdrantClient:
    """Wire or retrieve singleton Qdrant client connection."""
    client: QdrantClient | None = getattr(request.app.state, "qdrant_client", None)
    if client is None:
        client = build_qdrant_client(settings)
        request.app.state.qdrant_client = client
    return client


def get_retriever(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
    client: Annotated[QdrantClient, Depends(get_qdrant_client)],
) -> RetrievalPort:
    """Wire or retrieve singleton Qdrant hybrid retrieval adapter."""
    retriever: RetrievalPort | None = getattr(request.app.state, "retriever", None)
    if retriever is None:
        embedder: FastEmbedAdapter | None = getattr(request.app.state, "embedder", None)
        if embedder is None:
            embedder = build_embedder(settings)
            request.app.state.embedder = embedder
        retriever = build_retriever(settings, client=client, embedder=embedder)
        request.app.state.retriever = retriever
    return retriever


def get_generator(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
) -> GenerationPort:
    """Wire or retrieve singleton generation adapter (Mock or LiteLLM)."""
    generator: GenerationPort | None = getattr(request.app.state, "generator", None)
    if generator is None:
        generator = build_generator(settings)
        request.app.state.generator = generator
    return generator


def get_telemetry_manager(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
) -> TelemetryManager:
    """Retrieve application-scoped TelemetryManager singleton."""
    manager: TelemetryManager | None = getattr(request.app.state, "telemetry_manager", None)
    if manager is None or manager.is_shutdown:
        manager = build_telemetry_manager(settings)
        request.app.state.telemetry_manager = manager
    return manager


def get_orchestrator(
    request: Request,
    token_validator: Annotated[TokenValidatorPort, Depends(get_token_validator)],
    retriever: Annotated[RetrievalPort, Depends(get_retriever)],
    generator: Annotated[GenerationPort, Depends(get_generator)],
    telemetry_manager: Annotated[TelemetryManager, Depends(get_telemetry_manager)],
) -> QueryOrchestrator:
    """Wire or retrieve the central application query orchestrator."""
    orchestrator: QueryOrchestrator | None = getattr(request.app.state, "orchestrator", None)
    if orchestrator is None:
        orchestrator = QueryOrchestrator(
            token_validator=token_validator,
            retriever=retriever,
            generator=generator,
            tracer=telemetry_manager.tracer,
        )
        request.app.state.orchestrator = orchestrator
    return orchestrator
