from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.dependencies import get_current_actor
from app.contracts import ActorContext, Capabilities, ErrorResponse

router = APIRouter(tags=["access"])


@router.get(
    "/capabilities", response_model=Capabilities, responses={401: {"model": ErrorResponse}},
    description="Server analysis mode from Settings, so the UI can label mock before a run.",
)
def get_capabilities(
    request: Request, _actor: Annotated[ActorContext, Depends(get_current_actor)],
) -> Capabilities:
    return Capabilities(analysis_execution_mode=request.app.state.settings.analysis_execution_mode)
