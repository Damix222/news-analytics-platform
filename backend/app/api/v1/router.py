from fastapi import APIRouter

from app.api.v1.health import router as health_router
from app.api.v1.access import router as access_router
from app.api.v1.capabilities import router as capabilities_router
from app.api.v1.companies import router as companies_router
from app.api.v1.ready import router as ready_router
from app.api.v1.news import router as news_router
from app.api.v1.analyses import router as analyses_router
from app.api.v1.graph import router as graph_router
from app.api.v1.questions import router as questions_router
from app.api.v1.bank import router as bank_router

router = APIRouter(prefix="/api/v1")
router.include_router(health_router)
router.include_router(access_router)
router.include_router(capabilities_router)
router.include_router(companies_router)
router.include_router(ready_router)
router.include_router(news_router)
router.include_router(analyses_router)
router.include_router(graph_router)
router.include_router(questions_router)
router.include_router(bank_router)
