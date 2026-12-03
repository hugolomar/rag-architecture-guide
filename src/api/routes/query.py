"""Query route handler orchestrating authenticated knowledge inquiries."""

import asyncio
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.api.config import APISettings
from src.api.dependencies import get_orchestrator, get_settings, get_telemetry_manager
from src.api.schemas import ErrorResponse, QueryRequest, QueryResponse
from src.domain.exceptions import (
    AuthenticationError,
    GenerationProviderError,
    RetrievalProviderError,
)
from src.orchestration.query_orchestrator import QueryOrchestrator

router = APIRouter(tags=["Query"])


class BearerAuth(HTTPBearer):
    """Authoritative OpenAPI Bearer security scheme."""

    def __init__(self) -> None:
        super().__init__(
            auto_error=False,
            description="OIDC signed JWT bearer token containing user_id (sub) and authorized groups claim.",
        )
        self.scheme_name = "BearerAuth"


bearer_scheme = BearerAuth()


@router.post(
    "/query",
    summary="Execute governed knowledge query",
    description="Authenticates caller via Bearer token, executes pre-inference security-trimmed hybrid retrieval, and synthesizes evidence-grounded answers.",
    operation_id="execute_query",
    response_model=QueryResponse,
    status_code=status.HTTP_200_OK,
    responses={
        401: {
            "model": ErrorResponse,
            "description": "Missing, forged, or expired authentication token.",
        },
        502: {"model": ErrorResponse, "description": "Upstream dependency failure."},
        504: {"model": ErrorResponse, "description": "Endpoint timeout budget exceeded."},
    },
)
async def execute_query(
    request: Request,
    payload: QueryRequest,
    orchestrator: Annotated[QueryOrchestrator, Depends(get_orchestrator)],
    settings: Annotated[APISettings, Depends(get_settings)],
    telemetry_manager: Annotated[TelemetryManager, Depends(get_telemetry_manager)],
    auth_credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
    raw_auth_header: Annotated[
        str | None, Header(alias="Authorization", include_in_schema=False)
    ] = None,
) -> QueryResponse:
    """Execute governed query and return synthesis, behavior, citations, and telemetry."""
    token = auth_credentials.credentials if auth_credentials else raw_auth_header
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization token",
        )

    # Strip optional "Bearer " prefix if present in raw header
    if token.startswith("Bearer "):
        token = token[len("Bearer ") :].strip()

    request_id = str(getattr(request.state, "request_id", ""))
    start_time = time.perf_counter()

    with telemetry_manager.tracer.start_as_current_span("api.query") as span:
        ctx = span.get_span_context()
        trace_id = format(ctx.trace_id, "032x")
        span_id = format(ctx.span_id, "016x")
        span.set_attribute("request_id", request_id)
        span.set_attribute("top_k", payload.top_k)

        try:
            # Enforce strict request timeout budget per FR-012 / SC-004
            async with asyncio.timeout(settings.timeout_budget_seconds):
                result, caller_context = await asyncio.to_thread(
                    orchestrator.execute_with_context,
                    query=payload.query,
                    bearer_token=token,
                    top_k=payload.top_k,
                )
        except TimeoutError as exc:
            budget = (
                int(settings.timeout_budget_seconds)
                if settings.timeout_budget_seconds.is_integer()
                else settings.timeout_budget_seconds
            )
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=f"Execution timeout budget exceeded ({budget} seconds)",
            ) from exc
        except AuthenticationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid authorization token",
            ) from exc
        except (RetrievalProviderError, GenerationProviderError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Upstream provider failure",
            ) from exc

        duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
        groups = sorted(g.value if hasattr(g, "value") else str(g) for g in caller_context.groups)

        span.set_attribute("user_id", caller_context.user_id)
        span.set_attribute("behavior", result.behavior.value)
        span.set_attribute("latency_ms", duration_ms)
        span.set_attribute("citation_count", len(result.citations))

        telemetry_manager.log_audit(
            trace_id=trace_id,
            span_id=span_id,
            request_id=request_id,
            user_id=caller_context.user_id,
            groups=groups,
            behavior=result.behavior.value,
            latency_ms=duration_ms,
        )

    return QueryResponse(
        answer=result.answer,
        behavior=result.behavior,
        citations=result.citations,
        trace_id=trace_id,
        latency_ms=duration_ms,
    )
