from fastapi import APIRouter

from app.contracts.health import HealthResponse

router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health() -> HealthResponse:
    """Process liveness only; no database, network or provider checks."""
    return HealthResponse()
