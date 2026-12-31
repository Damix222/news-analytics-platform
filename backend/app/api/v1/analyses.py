from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.dependencies import (
    get_bank_source, get_company_service, get_current_actor, get_graph_service, get_news_repository,
)
from app.modules.analyses.bank_source import ConfiguredBankSource
from app.modules.analyses.tools import LiveAnalysisTools
from app.modules.graph.service import GraphService
from app.contracts import ActorContext, AnalysisStatus, CreateAnalysis, ErrorResponse, TraceResponse
from app.modules.access import require_company_access
from app.modules.analyses.service import AnalysisService
from app.modules.companies.service import CompanyService
from app.modules.news.feed import GroupAnalysisNotEnabled
from app.storage.analysis_runtime import AnalysisRuntimeRepository
from app.storage.news_runtime import NewsRuntimeRepository, RuntimeUnavailable

router = APIRouter(tags=["analyses"], responses={
    status: {"model": ErrorResponse} for status in (401, 403, 404, 409, 503)
})


def get_analysis_service(request: Request,
                         news: Annotated[NewsRuntimeRepository, Depends(get_news_repository)],
                         graph: Annotated[GraphService, Depends(get_graph_service)],
                         bank: Annotated[ConfiguredBankSource, Depends(get_bank_source)]) -> AnalysisService:
    return AnalysisService(AnalysisRuntimeRepository(request.app.state.settings.runtime_db_path),
                           news, getattr(request.app.state, "analysis_executor", None),
                           execution_mode=request.app.state.settings.analysis_execution_mode,
                           tools_factory=lambda actor, company: LiveAnalysisTools(
                               actor, company.company_id, graph, bank))


def require_analysis_runtime(request: Request) -> None:
    if not getattr(request.app.state, "analysis_ready", False):
        raise RuntimeUnavailable


@router.post("/analyses", response_model=AnalysisStatus, status_code=202)
def create_analysis(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    body: CreateAnalysis,
    service: Annotated[AnalysisService, Depends(get_analysis_service)],
    companies: Annotated[CompanyService, Depends(get_company_service)],
    request: Request,
) -> AnalysisStatus:
    # Scope/access/profile/news validation stays in the service before persistence.
    # The startup flag is checked after authorization, avoiding data access by strangers.
    if body.scope == "group":
        raise GroupAnalysisNotEnabled
    require_company_access(actor, body.company_id)
    require_analysis_runtime(request)
    return service.create(actor, body, companies)


@router.get("/analyses/{analysis_id}", response_model=AnalysisStatus)
def get_analysis(analysis_id: str, actor: Annotated[ActorContext, Depends(get_current_actor)],
                 service: Annotated[AnalysisService, Depends(get_analysis_service)],
                 request: Request) -> AnalysisStatus:
    require_analysis_runtime(request)
    record = service.repository.get(analysis_id, actor)
    if record is None:
        raise HTTPException(status_code=404)
    return record.state


@router.get("/analyses/{analysis_id}/trace", response_model=TraceResponse)
def get_trace(analysis_id: str, actor: Annotated[ActorContext, Depends(get_current_actor)],
              service: Annotated[AnalysisService, Depends(get_analysis_service)],
              request: Request) -> TraceResponse:
    require_analysis_runtime(request)
    items = service.repository.traces(analysis_id, actor)
    if items is None:
        raise HTTPException(status_code=404)
    return TraceResponse(items=items)
