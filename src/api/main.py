"""FastAPI application factory, lifespan management, and global middlewares."""

import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from qdrant_client import QdrantClient

from src.adapters.auth.oidc_validator import OIDCValidatorAdapter
from src.adapters.embeddings.fastembed_adapter import FastEmbedAdapter
from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter
from src.adapters.generation.mock_adapter import MockGenerationAdapter
from src.adapters.retrieval.qdrant_retrieval import QdrantRetrievalAdapter
from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.api.config import APISettings
from src.api.routes import health, query
from src.domain.ports.generation import GenerationPort
from src.orchestration.query_orchestrator import QueryOrchestrator


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Manage application startup and graceful shutdown with telemetry flush."""
    settings = APISettings()
    telemetry_manager: TelemetryManager | None = getattr(app.state, "telemetry_manager", None)
    if telemetry_manager is None or telemetry_manager.is_shutdown:
        telemetry_manager = TelemetryManager(service_name=settings.service_name)
        app.state.telemetry_manager = telemetry_manager

    # Initialize singletons on startup to prevent per-request reloading
    if settings.qdrant_in_memory:
        qdrant_client = QdrantClient(":memory:")
    else:
        qdrant_client = QdrantClient(host=settings.qdrant_host, port=settings.qdrant_port)
    app.state.qdrant_client = qdrant_client

    embedder = FastEmbedAdapter(
        dense_model_name=settings.dense_model_name,
        sparse_model_name=settings.sparse_model_name,
    )
    if not settings.qdrant_in_memory:
        embedder.warmup()
    app.state.embedder = embedder

    retriever = QdrantRetrievalAdapter(
        client=qdrant_client,
        embedder=embedder,
        collection_name=settings.qdrant_collection,
    )
    if not settings.qdrant_in_memory and qdrant_client.collection_exists(
        settings.qdrant_collection
    ):
        retriever.verify_collection_compatibility()
    app.state.retriever = retriever

    generator: GenerationPort
    if settings.use_mock_generation:
        generator = MockGenerationAdapter()
    else:
        generator = LiteLLMGenerationAdapter(
            model_name=settings.llm_model_name,
            timeout=settings.timeout_budget_seconds,
            api_key=settings.gemini_api_key.get_secret_value() or None,
        )
    app.state.generator = generator

    token_validator = OIDCValidatorAdapter(
        public_key=settings.oidc_public_key,
        jwks_url=settings.oidc_jwks_url,
        expected_issuer=settings.oidc_expected_issuer,
        expected_audience=settings.oidc_expected_audience,
    )
    app.state.token_validator = token_validator

    app.state.orchestrator = QueryOrchestrator(
        token_validator=token_validator,
        retriever=retriever,
        generator=generator,
    )

    try:
        yield
    finally:
        # Guaranteed flush during server shutdown or unhandled runtime faults
        telemetry_manager.flush_and_shutdown()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    app = FastAPI(
        title="Governed Query API and RAG Runtime",
        description="Contract-First HTTP specification for enterprise governed knowledge retrieval and grounded generation.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.telemetry_manager = TelemetryManager(service_name=APISettings().service_name)

    @app.middleware("http")
    async def correlation_and_scrubbing_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Propagate X-Request-ID and ensure credential scrubbing headers."""
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    # Attach routers
    app.include_router(health.router)
    app.include_router(query.router)

    # Custom exception handler for 422 validation errors matching OpenAPI schema
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": exc.errors()},
        )

    return app


app = create_app()
