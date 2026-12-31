from fastapi import APIRouter, HTTPException, Request

from app.contracts import ErrorResponse
from app.modules.companies.sqlite_repository import SqliteCompanyRepository

router = APIRouter(tags=["health"])


@router.get(
    "/ready", response_model=None, responses={503: {"model": ErrorResponse}},
    description=("Checks the configured catalog and owned runtime schema/write access. "
                 "Synthetic demo validates its runtime seed without a catalog. "
                 "Liveness is available at /health; no LLM calls are made."),
)
def get_ready(request: Request) -> None:
    state = request.app.state
    # Lifespan must hold the single-process lease and finish startup recovery.
    # A path or an injected test repository alone cannot prove readiness.
    if not (getattr(state, "runtime_owned", False)
            and getattr(state, "analysis_ready", False)):
        raise HTTPException(status_code=503)
    settings = state.settings
    if not (settings.demo_mode and settings.synthetic_demo_mode):
        catalog = state.company_repository
        if not isinstance(catalog, SqliteCompanyRepository):
            raise HTTPException(status_code=503)
        # Reuses cached SHA/schema verification and the per-request change guard.
        catalog.verify()
    # BEGIN IMMEDIATE proves current writer access; no snapshot or business row
    # is written. The existing validator also checks the full synthetic seed.
    state.news_repository.check_available()
