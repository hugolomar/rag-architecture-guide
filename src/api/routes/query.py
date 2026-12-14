"""Query route handler orchestrating authenticated knowledge inquiries."""

import asyncio
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from opentelemetry.trace import Span, Status, StatusCode

from src.adapters.telemetry.otel_emitter import TelemetryManager, mask_sensitive_data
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


def _record_query_error(
    *,
    telemetry_manager: TelemetryManager,
    span: Span,
    trace_id: str,
    span_id: str,
    request_id: str,
    start_time: float,
    status_code: int,
    error_code: str,
    detail: str,
    exc: Exception | None = None,
) -> None:
    """Record span error status, RED error metrics, and scrubbed audit telemetry."""
    duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
    span.set_status(Status(StatusCode.ERROR, detail))
    span.set_attribute("http.status_code", status_code)
    span.set_attribute("error_code", error_code)
    span.set_attribute("latency_ms", duration_ms)
    if exc is not None:
        span.add_event(
            "exception",
            {
                "exception.type": type(exc).__name__,
                "exception.message": mask_sensitive_data(str(exc)),
            },
        )

    telemetry_manager.record_query_metrics(
        status_code=status_code,
        behavior=None,
        error_code=error_code,
        latency_ms=duration_ms,
    )
    telemetry_manager.log_audit(
        trace_id=trace_id,
        span_id=span_id,
        request_id=request_id,
        status_code=status_code,
        error_code=error_code,
        latency_ms=duration_ms,
        level="WARNING" if status_code == status.HTTP_401_UNAUTHORIZED else "ERROR",
    )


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
    request_id = str(getattr(request.state, "request_id", ""))
    start_time = time.perf_counter()

    with telemetry_manager.tracer.start_as_current_span(
        "api.query", record_exception=False
    ) as span:
        ctx = span.get_span_context()
        trace_id = format(ctx.trace_id, "032x")
        span_id = format(ctx.span_id, "016x")
        span.set_attribute("request_id", request_id)
        span.set_attribute("top_k", payload.top_k)

        token = auth_credentials.credentials if auth_credentials else raw_auth_header
        if not token:
            detail = "Missing or invalid authorization token"
            _record_query_error(
                telemetry_manager=telemetry_manager,
                span=span,
                trace_id=trace_id,
                span_id=span_id,
                request_id=request_id,
                start_time=start_time,
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="authentication_error",
                detail=detail,
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=detail,
            )

        # Strip optional "Bearer " prefix if present in raw header
        if token.lower().startswith("bearer "):
            token = token[len("Bearer ") :].strip()

        try:
            # Enforce strict request timeout budget with zero route-level retries
            async with asyncio.timeout(settings.timeout_budget_seconds):
                result, caller_context = await asyncio.to_thread(
                    orchestrator.execute_with_context,
                    query=payload.query,
                    bearer_token=token,
                    top_k=payload.top_k,
                    trace_id=trace_id,
                    request_id=request_id,
                )
        except TimeoutError as exc:
            budget = (
                int(settings.timeout_budget_seconds)
                if settings.timeout_budget_seconds.is_integer()
                else settings.timeout_budget_seconds
            )
            detail = f"Execution timeout budget exceeded ({budget} seconds)"
            _record_query_error(
                telemetry_manager=telemetry_manager,
                span=span,
                trace_id=trace_id,
                span_id=span_id,
                request_id=request_id,
                start_time=start_time,
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                error_code="timeout_exceeded",
                detail=detail,
                exc=exc,
            )
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=detail,
            ) from exc
        except AuthenticationError as exc:
            detail = "Missing or invalid authorization token"
            _record_query_error(
                telemetry_manager=telemetry_manager,
                span=span,
                trace_id=trace_id,
                span_id=span_id,
                request_id=request_id,
                start_time=start_time,
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="authentication_error",
                detail=detail,
                exc=exc,
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=detail,
            ) from exc
        except (RetrievalProviderError, GenerationProviderError) as exc:
            detail = "Upstream provider failure"
            _record_query_error(
                telemetry_manager=telemetry_manager,
                span=span,
                trace_id=trace_id,
                span_id=span_id,
                request_id=request_id,
                start_time=start_time,
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="upstream_provider_error",
                detail=detail,
                exc=exc,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=detail,
            ) from exc
        except Exception as exc:
            detail = "Internal server error"
            _record_query_error(
                telemetry_manager=telemetry_manager,
                span=span,
                trace_id=trace_id,
                span_id=span_id,
                request_id=request_id,
                start_time=start_time,
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="internal_error",
                detail=detail,
                exc=exc,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=detail,
            ) from exc

        duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
        groups = sorted(g.value if hasattr(g, "value") else str(g) for g in caller_context.groups)

        span.set_attribute("http.status_code", status.HTTP_200_OK)
        span.set_attribute("user_id", caller_context.user_id)
        span.set_attribute("behavior", result.behavior.value)
        span.set_attribute("latency_ms", duration_ms)
        span.set_attribute("citation_count", len(result.citations))

        telemetry_manager.record_query_metrics(
            status_code=status.HTTP_200_OK,
            behavior=result.behavior.value,
            error_code=None,
            latency_ms=duration_ms,
        )
        telemetry_manager.log_audit(
            trace_id=trace_id,
            span_id=span_id,
            request_id=request_id,
            user_id=caller_context.user_id,
            groups=groups,
            behavior=result.behavior.value,
            status_code=status.HTTP_200_OK,
            latency_ms=duration_ms,
        )

    return QueryResponse(
        answer=result.answer,
        behavior=result.behavior,
        citations=result.citations,
        trace_id=trace_id,
        latency_ms=duration_ms,
    )
