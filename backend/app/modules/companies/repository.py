from collections.abc import Sequence
from typing import Protocol

from app.contracts import CompanyProfile
from app.modules.errors import CatalogUnavailable


class CompanyRepository(Protocol):
    def get_by_ids(self, company_ids: tuple[str, ...]) -> Sequence[CompanyProfile]:
        """Read only these IDs; omit missing profiles, return each ID at most once.

        Raise CatalogUnavailable on unavailable/invalid storage or profiles.
        A future SQLite adapter must use mode=ro, validate the agreed schema,
        version/integrity and wrap storage errors without exposing SQL/paths.
        No adapter may infer unknown business flags from assumed revenue units.
        """
        ...


class UnavailableCompanyRepository:
    """Production default until an actual ETL schema and catalog are verified."""

    def get_by_ids(self, company_ids: tuple[str, ...]) -> Sequence[CompanyProfile]:
        raise CatalogUnavailable
