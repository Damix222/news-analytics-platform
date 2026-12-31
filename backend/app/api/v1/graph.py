from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from app.api.dependencies import get_company_actor, get_graph_service
from app.api.errors import error_response
from app.contracts import ActorContext, ErrorResponse, GraphQuery, GraphResponse
from app.modules.graph.service import GraphOverlayNotEnabled, GraphService

router = APIRouter(tags=["graph"], responses={
    status: {"model": ErrorResponse} for status in (401, 403, 404, 409, 503)
})


def get_graph_query(
    actor: Annotated[ActorContext, Depends(get_company_actor)],
    query: Annotated[GraphQuery, Query()],
) -> GraphQuery:
    return query


@router.get("/companies/{company_id}/graph", response_model=GraphResponse)
def get_graph(
    company_id: str,
    actor: Annotated[ActorContext, Depends(get_company_actor)],
    query: Annotated[GraphQuery, Depends(get_graph_query)],
    service: Annotated[GraphService, Depends(get_graph_service)],
) -> GraphResponse | JSONResponse:
    try:
        return service.get(actor, company_id, query)
    except GraphOverlayNotEnabled:
        return error_response(
            409, "graph_analysis_overlay_not_enabled",
            "Подсветка графа по результатам анализа пока недоступна",
        )
