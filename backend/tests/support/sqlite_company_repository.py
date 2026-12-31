"""TEST-ONLY JSON table: deliberately unrelated to the unconfirmed ETL DDL."""

from pathlib import Path

from pydantic import ValidationError

from app.contracts import CompanyProfile
from app.modules.errors import CatalogUnavailable
from app.storage.sqlite_readonly import open_readonly_sqlite


class SqliteTestCompanyRepository:
    """Exercise CompanyRepository using synthetic JSON, never a production adapter."""

    def __init__(self, path: Path):
        self.path = path

    def get_by_ids(self, company_ids: tuple[str, ...]) -> list[CompanyProfile]:
        ids = tuple(dict.fromkeys(company_ids))
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        try:
            with open_readonly_sqlite(self.path) as connection:
                rows = connection.execute(
                    "SELECT company_id, profile_json FROM test_company_profiles "
                    f"WHERE company_id IN ({placeholders}) ORDER BY company_id DESC",
                    ids,
                ).fetchall()
                profiles = []
                for company_id, payload in rows:
                    profile = CompanyProfile.model_validate_json(payload)
                    if profile.company_id != company_id:
                        raise CatalogUnavailable
                    profiles.append(profile)
                return profiles
        except ValidationError:
            raise CatalogUnavailable from None
