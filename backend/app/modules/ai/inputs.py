"""Internal input shapes for the AI module.

These are deliberately *not* public DTOs and are not exported to
`app.contracts`. The public contract for AI output remains
`app.contracts.BusinessInsight`; this module only decides how to fill it from
data the team already owns (`NewsItem`, `CompanyProfile`, `ActorContext`).

Mapping from existing structures happens in the caller (backend service):

* `NewsInput` is projected from `app.contracts.NewsItem`
  (`news_id`, `title`, `body_text`, `summary`, `source_url`, `source_name`).
* `CompanyFact` is projected from `app.contracts.CompanyProfile` fields; the
  `csv_field` must be the *physical* CSV column name because Claim source refs
  use the `company:{id}:{csv_field}` form.
* `role` comes from `app.contracts.ActorContext.role` (server-owned, never the
  request body).
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class NewsInput:
    """News content actually available to the analyser.

    Missing full text is normal: RSS feeds often provide only a description.
    Nothing is fabricated when `body_text`/`summary` are empty.
    """

    news_id: str
    title: str
    body_text: str = ""
    summary: str | None = None
    source_url: str | None = None
    source_name: str | None = None

    def available_text(self) -> str:
        """Title plus the richest available description, in that order."""
        parts = [self.title.strip()]
        detail = (self.body_text or "").strip() or (self.summary or "").strip()
        if detail:
            parts.append(detail)
        return "\n".join(part for part in parts if part)


@dataclass(frozen=True)
class CompanyFact:
    """A single confirmed company attribute taken from the catalog.

    `csv_field` must match the physical CSV column (for example
    `CL_PRODUCT_LOA_MARK`), because it becomes part of the Claim source ref.
    """

    csv_field: str
    label: str
    value: str | None


@dataclass(frozen=True)
class InsightRequest:
    """Everything the analyser is allowed to rely on."""

    analysis_id: str
    company_id: str
    role: str
    news: NewsInput
    company_facts: tuple[CompanyFact, ...] = field(default_factory=tuple)
    scope: str = "company"
