"""One error envelope for FastAPI, Starlette and unhandled exceptions."""

import logging
from collections.abc import Mapping
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.contracts.errors import ErrorDetail, ErrorResponse, ValidationIssue
from app.modules.errors import CatalogUnavailable, CompanyAccessDenied, CompanyNotFound
from app.modules.news.feed import GroupAnalysisNotEnabled
from app.storage.news_runtime import RuntimeUnavailable
from app.storage.analysis_runtime import AnalysisAlreadyActive, AnalysisQueueFull
from app.modules.analyses.service import AnalysisExecutionDisabled, AnalysisNotFound
from app.modules.questions.errors import (
    AnalysisAccessDenied, AnalysisNotCompleted, QuestionAnalysisNotFound, QuestionQueueFull,
)

logger = logging.getLogger(__name__)

_HTTP_MESSAGES = {
    400: "Некорректный запрос",
    401: "Не определён пользовательский контекст",
    403: "Доступ запрещён",
    404: "Ресурс не найден",
    405: "Метод не поддерживается",
    409: "Конфликт состояния",
    422: "Некорректные входные данные",
    429: "Превышен лимит запросов",
    500: "Внутренняя ошибка сервера",
    502: "Ошибка внешнего сервиса",
    503: "Сервис временно недоступен",
}
_INPUT_SOURCES = frozenset({"body", "query", "path", "header", "cookie"})
_PROTOCOL_HEADERS = frozenset({"allow", "www-authenticate", "retry-after"})
_SERVICE_ERRORS = {
    AnalysisAlreadyActive: (409, "analysis_already_active", "Анализ для этой компании и новости уже выполняется"),
    AnalysisQueueFull: (503, "analysis_queue_full", "Очередь анализа заполнена"),
    AnalysisExecutionDisabled: (503, "analysis_execution_disabled", "Исполнение анализа отключено"),
    AnalysisNotFound: (404, "http_404", _HTTP_MESSAGES[404]),
    QuestionAnalysisNotFound: (404, "http_404", _HTTP_MESSAGES[404]),
    AnalysisAccessDenied: (403, "analysis_access_denied", "Нет доступа к анализу"),
    AnalysisNotCompleted: (409, "analysis_not_completed", "Анализ ещё не завершён"),
    QuestionQueueFull: (503, "question_queue_full", "Очередь вопросов заполнена"),
    CompanyAccessDenied: (403, "company_access_denied", "Нет доступа к указанной компании"),
    CompanyNotFound: (404, "http_404", _HTTP_MESSAGES[404]),
    CatalogUnavailable: (503, "http_503", _HTTP_MESSAGES[503]),
    RuntimeUnavailable: (503, "http_503", _HTTP_MESSAGES[503]),
    GroupAnalysisNotEnabled: (
        409, "group_analysis_not_enabled", "Групповой анализ будет доступен позже",
    ),
}

# Shared by the application and future routers; overrides FastAPI's default
# HTTPValidationError schema as well as documenting generic error responses.
ERROR_RESPONSES = {
    422: {"model": ErrorResponse, "description": "Ошибка входных данных"},
    500: {"model": ErrorResponse, "description": "Внутренняя ошибка сервера"},
    "default": {"model": ErrorResponse, "description": "Ошибка API"},
}


def error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: list[ValidationIssue] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    payload = ErrorResponse(
        error=ErrorDetail(code=code, message=message, details=details),
        request_id=f"req_{uuid4().hex}",
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(mode="json"),
        headers=headers,
    )


async def http_error_handler(request: Request, exc: HTTPException) -> JSONResponse:
    # Do not reflect detail: it may contain a raw upstream error or credentials.
    # Preserve only protocol headers supplied by trusted server-side code.
    headers = {
        key: value
        for key, value in (exc.headers or {}).items()
        if key.lower() in _PROTOCOL_HEADERS
    }
    return error_response(
        exc.status_code,
        "internal_error" if exc.status_code == 500 else f"http_{exc.status_code}",
        _HTTP_MESSAGES.get(exc.status_code, "Не удалось выполнить запрос"),
        headers=headers,
    )


async def validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    issues = []
    for error in exc.errors():
        location = error.get("loc", ())
        source = location[0] if location else None
        issues.append(
            ValidationIssue(
                location=source if source in _INPUT_SOURCES else "request"
            )
        )
    # Never serialize input, body, ctx, msg, arbitrary error types or nested loc.
    return error_response(
        422, "validation_error", "Некорректные входные данные", details=issues
    )


async def internal_error_handler(request: Request, exc: Exception) -> JSONResponse:
    response = error_response(500, "internal_error", _HTTP_MESSAGES[500])
    # Log only the generated identifier, not exception text or request content.
    logger.error("Unhandled request error: %s", response.body.decode("utf-8"))
    return response


async def service_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # Never serialize arbitrary exception arguments or user-supplied detail.
    status, code, message = _SERVICE_ERRORS.get(
        type(exc), (500, "internal_error", _HTTP_MESSAGES[500])
    )
    return error_response(status, code, message)


class SafeUnexpectedErrorMiddleware:
    """Handle HTTP failures before Starlette re-raises them into server logs."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def track_start(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, track_start)
        except Exception as exc:
            response = await internal_error_handler(Request(scope), exc)
            if started:
                # Status/body already went over the wire. Abort the connection,
                # but suppress the private original exception and its traceback.
                raise RuntimeError("Response interrupted by an internal error") from None
            await response(scope, receive, send)


def register_error_handlers(app: FastAPI) -> None:
    # Starlette's base class also covers routing errors and FastAPI HTTPException.
    app.add_exception_handler(HTTPException, http_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, internal_error_handler)
    for exception_type in _SERVICE_ERRORS:
        app.add_exception_handler(exception_type, service_error_handler)
    app.add_middleware(SafeUnexpectedErrorMiddleware)
