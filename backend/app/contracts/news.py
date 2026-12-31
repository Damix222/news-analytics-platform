from typing import Annotated, Literal

from pydantic import Field, HttpUrl, StrictInt, TypeAdapter, field_validator, model_validator

from app.contracts.common import Page, PageQuery, PublicDTO, Role, Scope, Timestamp

RankingVersion = Literal["ranker_v1"]
RelevanceFeature = Literal[
    "industry_match", "product_match", "counterparty_match",
    "region_match", "role_priority", "freshness",
]


class NewsItem(PublicDTO):
    news_id: str
    title: str
    body_text: str
    source_url: str
    source_name: str | None
    published_at: Timestamp | None
    fetched_at: Timestamp
    summary: str | None
    topics: list[str]
    content_fingerprint: str


class RelevanceReason(PublicDTO):
    feature: RelevanceFeature
    explanation: str
    source_ref: str | None
    points: Annotated[StrictInt, Field(ge=0, le=4)]

    @model_validator(mode="after")
    def check_points(self):
        allowed = {
            "industry_match": {0, 4}, "product_match": {0, 3},
            "counterparty_match": {0, 3}, "region_match": {0, 2},
            "role_priority": {0, 2}, "freshness": {0, 1, 2},
        }
        if self.points not in allowed[self.feature]:
            raise ValueError("Points do not match ranker_v1 feature weight")
        if self.points > 0 and (self.source_ref is None or not self.source_ref.strip()):
            raise ValueError("Positive points require a source reference")
        return self


class RankedNews(PublicDTO):
    news: NewsItem
    relevance_level: Literal["high", "medium", "low"]
    rank_score: Annotated[StrictInt, Field(ge=0, le=16)]
    ranking_version: RankingVersion
    relevance_reasons: list[RelevanceReason]
    company_id: str
    role: Role

    @model_validator(mode="after")
    def check_score(self):
        features = [reason.feature for reason in self.relevance_reasons]
        if len(set(features)) != len(features):
            raise ValueError("Each ranker_v1 feature may occur only once")
        if self.rank_score != sum(reason.points for reason in self.relevance_reasons):
            raise ValueError("rank_score must equal the sum of reason points")
        expected = "high" if self.rank_score >= 6 else "medium" if self.rank_score >= 3 else "low"
        if self.relevance_level != expected:
            raise ValueError("relevance_level does not match rank_score")
        return self


class NewsPage(Page[RankedNews]):
    ranking_as_of: Timestamp
    ranking_version: RankingVersion


class NewsImportRequest(PublicDTO):
    url: str

    @field_validator("url")
    @classmethod
    def http_url(cls, value: str) -> str:
        # Syntax only. DNS, private addresses and redirects belong to the importer.
        TypeAdapter(HttpUrl).validate_python(value)
        return value


class NewsRefreshRequest(PublicDTO):
    source_ids: list[str] | None


class NewsQuery(PageQuery):
    company_id: str
    scope: Scope = "company"
    ranking_as_of: Timestamp | None = None


class NewsRankingQuery(PublicDTO):
    """GET /news/{news_id}/ranking: one feed row, same snapshot rules as NewsQuery."""
    company_id: str
    scope: Scope = "company"
    ranking_as_of: Timestamp | None = None
