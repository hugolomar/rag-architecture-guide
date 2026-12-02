"""Dependency injection providers for FastAPI composition root."""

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


@lru_cache
def get_settings() -> APISettings:
    """Provide cached application settings."""
    return APISettings()


def get_token_validator(
    settings: Annotated[APISettings, Depends(get_settings)],
) -> TokenValidatorPort:
    """Wire and provide the OIDC token validator adapter."""
    return OIDCValidatorAdapter(
        public_key=settings.oidc_public_key,
        jwks_url=settings.oidc_jwks_url,
        expected_issuer=settings.oidc_expected_issuer,
        expected_audience=settings.oidc_expected_audience,
    )


def get_qdrant_client(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
) -> QdrantClient:
    """Wire or retrieve singleton Qdrant client connection."""
    client: QdrantClient | None = getattr(request.app.state, "qdrant_client", None)
    if client is not None:
        return client
    if settings.qdrant_in_memory:
        return QdrantClient(":memory:")
    return QdrantClient(host=settings.qdrant_host, port=settings.qdrant_port)


def get_retriever(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
    client: Annotated[QdrantClient, Depends(get_qdrant_client)],
) -> RetrievalPort:
    """Wire or retrieve singleton Qdrant hybrid retrieval adapter."""
    retriever: RetrievalPort | None = getattr(request.app.state, "retriever", None)
    if retriever is not None:
        return retriever
    embedder = getattr(request.app.state, "embedder", None)
    if embedder is None:
        embedder = FastEmbedAdapter(
            dense_model_name=settings.dense_model_name,
            sparse_model_name=settings.sparse_model_name,
        )
    return QdrantRetrievalAdapter(
        client=client,
        embedder=embedder,
        collection_name=settings.qdrant_collection,
    )


def get_generator(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
) -> GenerationPort:
    """Wire or retrieve singleton generation adapter (Mock or LiteLLM)."""
    generator: GenerationPort | None = getattr(request.app.state, "generator", None)
    if generator is not None:
        return generator
    if settings.use_mock_generation:
        return MockGenerationAdapter()
    return LiteLLMGenerationAdapter(
        model_name=settings.llm_model_name,
        timeout=settings.timeout_budget_seconds,
        api_key=settings.gemini_api_key.get_secret_value() or None,
    )


def get_telemetry_manager(
    request: Request,
    settings: Annotated[APISettings, Depends(get_settings)],
) -> TelemetryManager:
    """Retrieve application-scoped TelemetryManager singleton."""
    manager: TelemetryManager | None = getattr(request.app.state, "telemetry_manager", None)
    if manager is None or manager.is_shutdown:
        manager = TelemetryManager(service_name=settings.service_name)
        request.app.state.telemetry_manager = manager
    return manager


def get_orchestrator(
    request: Request,
    token_validator: Annotated[TokenValidatorPort, Depends(get_token_validator)],
    retriever: Annotated[RetrievalPort, Depends(get_retriever)],
    generator: Annotated[GenerationPort, Depends(get_generator)],
) -> QueryOrchestrator:
    """Wire or retrieve the central application query orchestrator."""
    orchestrator: QueryOrchestrator | None = getattr(request.app.state, "orchestrator", None)
    if orchestrator is not None:
        return orchestrator
    return QueryOrchestrator(
        token_validator=token_validator,
        retriever=retriever,
        generator=generator,
    )
