"""FastAPI application factory, lifespan management, and global middlewares."""

import os
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.adapters.generation.litellm_adapter import LiteLLMGenerationAdapter
from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.api.config import APISettings
from src.api.dependencies import (
    build_ai_observer,
    build_embedder,
    build_generator,
    build_prompt_registry,
    build_qdrant_client,
    build_retriever,
    build_telemetry_manager,
    build_token_validator,
)
from src.api.routes import health, query
from src.api.schemas import ErrorResponse
from src.domain.ports.ai_observability import AIObservabilityPort
from src.domain.ports.prompt_registry import PromptRegistryPort
from src.orchestration.query_orchestrator import QueryOrchestrator

_HTTP_ERROR_CODES: dict[int, str] = {
    status.HTTP_401_UNAUTHORIZED: "authentication_error",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "internal_error",
    status.HTTP_502_BAD_GATEWAY: "upstream_provider_error",
    status.HTTP_504_GATEWAY_TIMEOUT: "timeout_exceeded",
}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Manage application startup and graceful shutdown with telemetry flush."""
    settings = APISettings()
    os.environ.setdefault(
        "LITELLM_LOCAL_MODEL_COST_MAP",
        "true" if settings.litellm_local_model_cost_map else "false",
    )
    telemetry_manager: TelemetryManager | None = getattr(app.state, "telemetry_manager", None)
    if telemetry_manager is None or telemetry_manager.is_shutdown:
        telemetry_manager = build_telemetry_manager(settings)
        app.state.telemetry_manager = telemetry_manager

    ai_observer: AIObservabilityPort | None = getattr(app.state, "ai_observer", None)
    if ai_observer is None:
        ai_observer = build_ai_observer(settings, telemetry_manager=telemetry_manager)
        app.state.ai_observer = ai_observer

    prompt_registry: PromptRegistryPort | None = getattr(app.state, "prompt_registry", None)
    if prompt_registry is None:
        prompt_registry = build_prompt_registry(settings, telemetry_manager=telemetry_manager)
        app.state.prompt_registry = prompt_registry

    try:
        # Initialize singletons on startup to prevent per-request reloading
        qdrant_client = build_qdrant_client(settings)
        app.state.qdrant_client = qdrant_client

        embedder = build_embedder(settings)
        if not settings.qdrant_in_memory:
            embedder.warmup()
        app.state.embedder = embedder

        retriever = build_retriever(settings, client=qdrant_client, embedder=embedder)
        if not settings.qdrant_in_memory and qdrant_client.collection_exists(
            settings.qdrant_collection
        ):
            retriever.verify_collection_compatibility()
        app.state.retriever = retriever

        generator = build_generator(settings)
        if not settings.qdrant_in_memory and isinstance(generator, LiteLLMGenerationAdapter):
            generator.warmup()
        app.state.generator = generator

        token_validator = build_token_validator(settings)
        app.state.token_validator = token_validator

        app.state.orchestrator = QueryOrchestrator(
            token_validator=token_validator,
            retriever=retriever,
            generator=generator,
            tracer=telemetry_manager.tracer,
            ai_observer=ai_observer,
            prompt_registry=prompt_registry,
            prompt_name=settings.langfuse_prompt_name,
            prompt_stage=settings.langfuse_prompt_stage,
        )

        yield
    finally:
        # Guaranteed flush during server shutdown or unhandled startup/runtime faults
        ai_observer.flush_and_shutdown()
        telemetry_manager.flush_and_shutdown()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    app = FastAPI(
        title="Governed Query API and RAG Runtime",
        description="Contract-First HTTP specification for enterprise governed knowledge retrieval and grounded generation.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.telemetry_manager = build_telemetry_manager(APISettings())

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

    # Enforce OpenAPI ErrorResponse contract on all HTTP exceptions
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Serialize HTTP exceptions using the governed ErrorResponse contract."""
        error_code = _HTTP_ERROR_CODES.get(exc.status_code, f"http_{exc.status_code}")
        payload = ErrorResponse(detail=str(exc.detail), error_code=error_code)
        return JSONResponse(
            status_code=exc.status_code,
            content=payload.model_dump(),
            headers=exc.headers,
        )

    # Custom exception handler for 422 validation errors matching OpenAPI schema
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": jsonable_encoder(exc.errors())},
        )

    # Catch-all handler so unexpected internal failures return governed ErrorResponse JSON
    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        payload = ErrorResponse(detail="Internal server error", error_code="internal_error")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=payload.model_dump(),
        )

    return app


app = create_app()
