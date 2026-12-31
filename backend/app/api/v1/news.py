from datetime import datetime, timezone
from http.client import HTTPException as SourceProtocolError
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError

from app.api.dependencies import get_current_actor, get_news_feed_service, get_news_repository
from app.contracts import (
    ActorContext, ErrorResponse, NewsImportRequest, NewsItem, NewsPage, NewsQuery, NewsRankingQuery, RankedNews,
)
from app.modules.news import url_import
from app.modules.news.feed import NewsFeedService, NewsNotInFeed
from app.storage.news_runtime import NewsIdentityConflict, NewsRuntimeRepository, RuntimeUnavailable

router = APIRouter(tags=["news"], responses={
    status: {"model": ErrorResponse} for status in (401, 403, 404, 409, 503)
})


def no_future_snapshot(query):
    if query.ranking_as_of is not None and query.ranking_as_of > datetime.now(timezone.utc):
        raise RequestValidationError([{
            "type": "value_error", "loc": ("query", "ranking_as_of"),
        }])
    return query


def get_news_query(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    query: Annotated[NewsQuery, Query()],
) -> NewsQuery:
    return no_future_snapshot(query)


def get_news_ranking_query(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    query: Annotated[NewsRankingQuery, Query()],
) -> NewsRankingQuery:
    return no_future_snapshot(query)


@router.get("/news", response_model=NewsPage)
def list_news(
    query: Annotated[NewsQuery, Depends(get_news_query)],
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[NewsFeedService, Depends(get_news_feed_service)],
) -> NewsPage:
    return service.list(actor, query)


@router.post("/news/import", response_model=NewsItem, status_code=201, responses={
    200: {"model": NewsItem, "description": "Ранее сохранённая новость"},
    502: {"model": ErrorResponse},
})
def import_news(
    payload: NewsImportRequest,
    request: Request,
    response: Response,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    repository: Annotated[NewsRuntimeRepository, Depends(get_news_repository)],
) -> NewsItem:
    if request.app.state.settings.synthetic_demo_mode:
        raise HTTPException(status_code=403)
    # Pydantic validates URL syntax; urllib must also be able to parse the
    # original spelling passed to the importer. Policy/DNS checks stay there.
    try:
        urlsplit(payload.url).port
    except ValueError:
        raise RequestValidationError([{"type": "value_error", "loc": ("body", "url")}]) from None
    repository.check_available()
    try:
        item = url_import.import_url(payload.url)
    except url_import.ForbiddenURL:
        raise HTTPException(status_code=403) from None
    except (OSError, ValueError, SourceProtocolError):
        raise HTTPException(status_code=502) from None
    try:
        saved, created = repository.save_with_status(item)
    except NewsIdentityConflict:
        # Ambiguous stored identities cannot safely identify a winner.
        # The repository has rolled back; never report a successful import.
        raise RuntimeUnavailable from None
    response.status_code = 201 if created else 200
    return saved


@router.get("/news/{news_id}", response_model=NewsItem)
def get_news(
    news_id: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    repository: Annotated[NewsRuntimeRepository, Depends(get_news_repository)],
) -> NewsItem:
    item = repository.get_by_id(news_id)
    if item is None:
        raise HTTPException(status_code=404)
    return item


@router.get("/news/{news_id}/ranking", response_model=RankedNews)
def get_news_ranking(
    news_id: str,
    query: Annotated[NewsRankingQuery, Depends(get_news_ranking_query)],
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[NewsFeedService, Depends(get_news_feed_service)],
) -> RankedNews:
    """The GET /news row of one article; 404 when it is unknown or outside the snapshot."""
    try:
        return service.rank(actor, news_id, query)
    except NewsNotInFeed:
        raise HTTPException(status_code=404) from None
