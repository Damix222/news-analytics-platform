"""Composition root. Run with: python -m uvicorn app.main:app."""

from fastapi import FastAPI

from app.api.errors import ERROR_RESPONSES, register_error_handlers
from app.api.v1.router import router
from app.config import Settings, load_settings
from app.demo.companies import SyntheticCompanyRepository
from app.demo.graph import DemoGraphRepository
from app.demo.news import validate_demo_set
from app.modules.analyses.lifecycle import analysis_lifespan
from app.modules.companies.repository import UnavailableCompanyRepository
from app.modules.companies.sqlite_repository import SqliteCompanyRepository
from app.storage.news_runtime import NewsRuntimeRepository


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else load_settings()
    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        debug=False,
        docs_url=None,
        redoc_url=None,
        responses=ERROR_RESPONSES,
        lifespan=analysis_lifespan,
    )
    application.state.settings = settings
    if settings.demo_mode and settings.synthetic_demo_mode:
        application.state.company_repository = SyntheticCompanyRepository()
        if settings.analysis_execution_mode == 'mock':
            application.state.graph_repository = DemoGraphRepository()
    elif (not settings.synthetic_demo_mode and settings.catalog_db_path is not None
          and settings.catalog_expected_sha256 is not None):
        application.state.company_repository = SqliteCompanyRepository(
            settings.catalog_db_path, settings.catalog_expected_sha256,
        )
    else:
        application.state.company_repository = UnavailableCompanyRepository()
    application.state.news_repository = NewsRuntimeRepository(
        settings.runtime_db_path,
        validate_read=validate_demo_set if settings.demo_mode and settings.synthetic_demo_mode else None,
        runtime_access=lambda: getattr(application.state, "runtime_owned", False),
    )
    register_error_handlers(application)
    application.include_router(router)
    return application


app = create_app()


