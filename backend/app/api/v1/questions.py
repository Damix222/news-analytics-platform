from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.dependencies import get_current_actor
from app.contracts import ActorContext, CreateQuestion, ErrorResponse, QuestionStatus
from app.modules.ai import llm_provider
from app.modules.questions.repository import QuestionRepository
from app.modules.questions.service import QuestionService
from app.storage.analysis_runtime import AnalysisRuntimeRepository
from app.storage.news_runtime import RuntimeUnavailable

router = APIRouter(tags=["questions"], responses={
    status: {"model": ErrorResponse} for status in (401, 403, 404, 409, 503)
})


def get_llm_provider_factory() -> Callable[[], object]:
    """Overridable dependency: tests substitute a fake provider, never a stub mode."""
    return llm_provider.build_provider_from_env


def get_question_service(
    request: Request, provider_factory: Annotated[Callable[[], object], Depends(get_llm_provider_factory)],
) -> QuestionService:
    path = request.app.state.settings.runtime_db_path
    return QuestionService(QuestionRepository(path), AnalysisRuntimeRepository(path),
                           getattr(request.app.state, "analysis_executor", None),
                           execution_mode=request.app.state.settings.analysis_execution_mode,
                           provider_factory=provider_factory)


def require_runtime(request: Request) -> None:
    if not getattr(request.app.state, "analysis_ready", False):
        raise RuntimeUnavailable


@router.post("/analyses/{analysis_id}/questions", response_model=QuestionStatus, status_code=202)
def create_question(analysis_id: str, body: CreateQuestion,
                    actor: Annotated[ActorContext, Depends(get_current_actor)],
                    service: Annotated[QuestionService, Depends(get_question_service)],
                    request: Request) -> QuestionStatus:
    require_runtime(request)
    return service.create(actor, analysis_id, body)


@router.get("/analyses/{analysis_id}/questions/{question_id}", response_model=QuestionStatus)
def get_question(analysis_id: str, question_id: str,
                 actor: Annotated[ActorContext, Depends(get_current_actor)],
                 service: Annotated[QuestionService, Depends(get_question_service)],
                 request: Request) -> QuestionStatus:
    require_runtime(request)
    state = service.repository.get(analysis_id, question_id, actor)
    if state is None:
        raise HTTPException(status_code=404)
    return state
