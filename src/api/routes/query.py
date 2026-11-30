"""Query route handler orchestrating authenticated knowledge inquiries."""

import asyncio
import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from opentelemetry import trace

from src.api.dependencies import get_orchestrator
from src.api.schemas import ErrorResponse, QueryRequest, QueryResponse
from src.domain.exceptions import (
    AuthenticationError,
    GenerationProviderError,
    RetrievalProviderError,
)
from src.orchestration.query_orchestrator import QueryOrchestrator

router = APIRouter(tags=["Query"])
tracer = trace.get_tracer(__name__)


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
    payload: QueryRequest,
    orchestrator: Annotated[QueryOrchestrator, Depends(get_orchestrator)],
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

    start_time = time.perf_counter()
    span = trace.get_current_span()
    ctx = span.get_span_context()
    trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else uuid.uuid4().hex

    try:
        # Enforce strict 10.0-second end-to-end request budget per FR-012 / SC-004
        async with asyncio.timeout(10.0):
            result = await asyncio.to_thread(
                orchestrator.execute,
                query=payload.query,
                bearer_token=token,
                top_k=payload.top_k,
            )
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Execution timeout budget exceeded (10 seconds)",
        ) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    except (RetrievalProviderError, GenerationProviderError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Upstream provider failure",
        ) from exc

    duration_ms = round((time.perf_counter() - start_time) * 1000, 2)

    return QueryResponse(
        answer=result.answer,
        behavior=result.behavior,
        citations=result.citations,
        trace_id=trace_id,
        latency_ms=duration_ms,
    )
