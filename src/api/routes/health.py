"""Health and readiness check endpoints."""

from fastapi import APIRouter

from src.api.schemas import HealthResponse

router = APIRouter(tags=["Health"])


@router.get(
    "/healthz",
    summary="Liveness and readiness probe",
    operation_id="healthcheck",
    response_model=HealthResponse,
)
def healthcheck() -> HealthResponse:
    """Return service health status."""
    return HealthResponse(status="ok")
