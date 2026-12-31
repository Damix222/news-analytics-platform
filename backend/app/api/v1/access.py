from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.dependencies import get_current_actor
from app.contracts import ActorContext, ErrorResponse

router = APIRouter(tags=["access"])


@router.get("/me", response_model=ActorContext, responses={401: {"model": ErrorResponse}})
def get_me(actor: Annotated[ActorContext, Depends(get_current_actor)]) -> ActorContext:
    return actor
