"""Persistence/access integration; normalization and ranker stay with news owner."""

from app.contracts import ActorContext, NewsPage, NewsQuery, NewsRankingQuery, RankedNews
from app.modules.access import require_company_access
from app.modules.companies.service import CompanyService
from app.modules.news.ranking import rank_news, rank_one
from app.storage.news_runtime import NewsRuntimeRepository


class GroupAnalysisNotEnabled(Exception):
    pass


class NewsNotInFeed(Exception):
    """The article is unknown or outside the requested ranking snapshot."""


class NewsFeedService:
    def __init__(self, companies: CompanyService, repository: NewsRuntimeRepository):
        self.companies = companies
        self.repository = repository

    def list(self, actor: ActorContext, query: NewsQuery) -> NewsPage:
        require_company_access(actor, query.company_id)
        if query.scope == "group":
            raise GroupAnalysisNotEnabled
        company = self.companies.get(actor, query.company_id)
        snapshot, items = self.repository.snapshot(query.ranking_as_of)
        ranked = rank_news(items, company, actor.role, snapshot)
        return NewsPage(
            items=ranked[query.offset:query.offset + query.limit],
            total=len(ranked), limit=query.limit, offset=query.offset,
            ranking_as_of=snapshot, ranking_version="ranker_v1",
        )

    def rank(self, actor: ActorContext, news_id: str, query: NewsRankingQuery) -> RankedNews:
        """One row of list() for the same snapshot: same access order and ranker, no full read."""
        require_company_access(actor, query.company_id)
        if query.scope == "group":
            raise GroupAnalysisNotEnabled
        company = self.companies.get(actor, query.company_id)
        snapshot, item = self.repository.snapshot_item(news_id, query.ranking_as_of)
        if item is None:
            raise NewsNotInFeed
        return rank_one(item, company, actor.role, snapshot)
