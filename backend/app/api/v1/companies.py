from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import get_company_actor, get_company_service, get_current_actor
from app.contracts import ActorContext, CompaniesQuery, CompanyPage, CompanyProfile, ErrorResponse
from app.modules.companies.service import CompanyService

router = APIRouter(tags=["companies"], responses={
    401: {"model": ErrorResponse}, 503: {"model": ErrorResponse},
})


@router.get("/companies", response_model=CompanyPage)
def list_companies(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[CompanyService, Depends(get_company_service)],
    query: Annotated[CompaniesQuery, Query()],
) -> CompanyPage:
    return service.list(actor, query)


@router.get("/companies/{company_id}", response_model=CompanyProfile, responses={
    403: {"model": ErrorResponse}, 404: {"model": ErrorResponse},
})
def get_company(
    company_id: str,
    actor: Annotated[ActorContext, Depends(get_company_actor)],
    service: Annotated[CompanyService, Depends(get_company_service)],
) -> CompanyProfile:
    return service.get(actor, company_id)
