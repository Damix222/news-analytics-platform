"""Internal execution boundary, independent of HTTP and storage."""

from dataclasses import dataclass, field
from typing import Literal, Protocol

from app.contracts import ActorContext, BusinessInsight, CompanyProfile, NewsItem


@dataclass(frozen=True)
class AnalysisExecutionContext:
    analysis_id: str
    actor_id: str
    role: Literal["ceo", "cfo"]
    _company_json: str = field(repr=False)
    _news_json: str = field(repr=False)
    scope: Literal["company"] = "company"

    @classmethod
    def from_sources(cls, analysis_id: str, actor: ActorContext,
                     company: CompanyProfile, news: NewsItem) -> "AnalysisExecutionContext":
        # Immutable serialized snapshots prevent nested mutations of shared DTOs.
        # No allowlist or mutable ActorContext is exposed to processor code.
        return cls(analysis_id, actor.actor_id, actor.role,
                   company.model_dump_json(), news.model_dump_json())

    @property
    def company(self) -> CompanyProfile:
        return CompanyProfile.model_validate_json(self._company_json)

    @property
    def news(self) -> NewsItem:
        return NewsItem.model_validate_json(self._news_json)


class AnalysisProcessor(Protocol):
    def process(self, context: AnalysisExecutionContext) -> BusinessInsight:
        """Return a candidate result; backend always verifies before persistence."""
        ...
