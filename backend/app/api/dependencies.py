"""Server-owned dependencies, reusable by subsequent protected routers."""

from threading import Lock
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request

from app.contracts import ActorContext
from app.modules.access import ActorResolver, require_company_access
from app.modules.companies.repository import CompanyRepository
from app.modules.companies.service import CompanyService
from app.modules.news.feed import NewsFeedService
from app.modules.graph.repository import GraphRepository
from app.modules.graph.service import GraphService
from app.modules.analyses.bank_source import AcceptedBankSource, ConfiguredBankSource
from app.storage.news_runtime import NewsRuntimeRepository


def get_current_actor(
    request: Request,
    actor_id: Annotated[str | None, Header(alias="X-Demo-Actor-Id")] = None,
) -> ActorContext:
    actor = ActorResolver(demo_mode=request.app.state.settings.demo_mode).resolve(actor_id)
    if actor is None:
        raise HTTPException(status_code=401)
    return actor


def get_company_actor(
    company_id: str, actor: Annotated[ActorContext, Depends(get_current_actor)],
) -> ActorContext:
    require_company_access(actor, company_id)
    return actor


def get_company_repository(request: Request) -> CompanyRepository:
    # Lookup only: creating this dependency must never open/query a catalog.
    return request.app.state.company_repository


def get_company_service(
    repository: Annotated[CompanyRepository, Depends(get_company_repository)],
) -> CompanyService:
    return CompanyService(repository)


def get_news_repository(request: Request) -> NewsRuntimeRepository:
    # Lookup only; access/query validation happens before any runtime I/O.
    return request.app.state.news_repository


def get_news_feed_service(
    companies: Annotated[CompanyService, Depends(get_company_service)],
    repository: Annotated[NewsRuntimeRepository, Depends(get_news_repository)],
) -> NewsFeedService:
    return NewsFeedService(companies, repository)


# The lock protects only lazy object construction, never catalog I/O.
_graph_creation_lock = Lock()


def get_graph_repository(request: Request) -> GraphRepository:
    with _graph_creation_lock:
        if not hasattr(request.app.state, "graph_repository"):
            settings = request.app.state.settings
            request.app.state.graph_repository = GraphRepository(
                settings.catalog_db_path, settings.catalog_expected_sha256,
            )
        return request.app.state.graph_repository


def get_graph_service(
    companies: Annotated[CompanyService, Depends(get_company_service)],
    repository: Annotated[GraphRepository, Depends(get_graph_repository)],
) -> GraphService:
    return GraphService(companies, repository)


_bank_creation_lock = Lock()


def build_bank_source(settings) -> ConfiguredBankSource | AcceptedBankSource:
    # Without any BANK-ACCEPT-01 variable the source is exactly the main one.
    if not settings.bank_accepted_requested:
        return ConfiguredBankSource(settings.bank_index_path, settings.bank_index_expected_sha256)
    return AcceptedBankSource(
        settings.bank_index_path, settings.bank_index_expected_sha256,
        settings.bank_accepted_registry_path, settings.bank_accepted_registry_expected_sha256,
        settings.bank_qa_journal_path, settings.bank_qa_journal_expected_sha256,
        settings.bank_pdf_dir)


def get_bank_source(request: Request) -> ConfiguredBankSource | AcceptedBankSource:
    # No file opening or checksum work until an authorized tool invocation.
    with _bank_creation_lock:
        if not hasattr(request.app.state, "bank_source"):
            request.app.state.bank_source = build_bank_source(request.app.state.settings)
        return request.app.state.bank_source
