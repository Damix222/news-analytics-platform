"""Production CAT-01 reader. Construction performs no I/O.

Verification is lazy so denied/invalid requests never touch SQLite. A changed
file fails closed until a new application/repository verifies it on restart.
"""

from pathlib import Path
from threading import Lock

from app.contracts import CompanyProfile
from app.contracts.companies import DataQuality, ProductFlags
from app.modules.errors import CatalogUnavailable
from app.storage.catalog_validation import (
    COMPANY_TEXT_COLUMNS, FLAG_COLUMNS, PRODUCT_COLUMNS, file_identity,
    read_metadata, string_array, validate_schema, verify_checksum,
)
from app.storage.sqlite_readonly import open_readonly_sqlite


def _flag(value: object, *, nullable: bool = True) -> bool | None:
    if value is None and nullable:
        return None
    if type(value) is not int or value not in (0, 1):
        raise CatalogUnavailable
    return value == 1


def _profile(row: dict) -> CompanyProfile:
    for column in COMPANY_TEXT_COLUMNS:
        value = row[column]
        if value is not None and type(value) is not str:
            raise CatalogUnavailable
    flags = {column: _flag(row[column]) for column in FLAG_COLUMNS}
    complete = _flag(row["profile_complete"], nullable=False)
    warnings = string_array(row["warnings_json"])
    # Pydantic validates all mapped attributes, including Money, without float.
    return CompanyProfile(
        company_id=row["company_id"], display_name=f'Компания {row["company_id"]}',
        **{key: row[key] for key in (
            "group_id", "client_type", "okved_code", "okved_name", "city", "region",
            "employee_fns_band", "employee_spark_band", "fts_country_name",
        )},
        revenue_amount=None if row["revenue_amount"] == "" else row["revenue_amount"],
        is_large_business=flags["is_large_business"], fts_flag=flags["fts_flag"],
        product_flags=ProductFlags(**{key: flags[key] for key in PRODUCT_COLUMNS}),
        data_quality=DataQuality(profile_complete=complete, warnings=warnings),
    )


class SqliteCompanyRepository:
    def __init__(self, path: Path, expected_sha256: str | None):
        self.path = path
        self.expected_sha256 = expected_sha256
        self._identity = None
        self._metadata = None
        self._verification_failed = False
        self._lock = Lock()

    def _read(self, company_ids: tuple[str, ...]) -> list[CompanyProfile]:
        with self._lock:
            if self._verification_failed:
                raise CatalogUnavailable
            identity = file_identity(self.path)
            first = self._identity is None
            if not first and identity != self._identity:
                raise CatalogUnavailable
            if first:
                # Latch initial failure: even an invalid checksum must not cause
                # a full-file hash on every subsequent request. Restart to retry.
                self._verification_failed = True
                verify_checksum(self.path, self.expected_sha256)
            with open_readonly_sqlite(self.path) as connection:
                connection.execute("BEGIN")
                meta = validate_schema(connection) if first else read_metadata(connection)
                if not first and meta != self._metadata:
                    raise CatalogUnavailable
                result = []
                # Bounded IN clauses also support callers with more than SQLite's
                # minimum variable limit, without ever scanning all profiles.
                for offset in range(0, len(company_ids), 500):
                    batch = company_ids[offset:offset + 500]
                    placeholders = ",".join("?" for _ in batch)
                    cursor = connection.execute(
                        "SELECT * FROM companies WHERE excluded_reason IS NULL "
                        f"AND company_id IN ({placeholders})", batch,
                    )
                    columns = [column[0] for column in cursor.description]
                    rows = cursor.fetchall()  # Release cursor before DTO errors (Windows).
                    result.extend(_profile(dict(zip(columns, row))) for row in rows)
                if file_identity(self.path) != identity:
                    raise CatalogUnavailable
                returned_ids = [profile.company_id for profile in result]
                if len(returned_ids) != len(set(returned_ids)) or not set(returned_ids).issubset(company_ids):
                    raise CatalogUnavailable
            self._identity, self._metadata = identity, meta
            self._verification_failed = False
            return sorted(result, key=lambda profile: profile.company_id)

    def get_by_ids(self, company_ids: tuple[str, ...]) -> list[CompanyProfile]:
        ids = tuple(dict.fromkeys(company_ids))
        if not ids:
            return []
        try:
            return self._read(ids)
        except (OSError, ValueError, TypeError, OverflowError):
            # Includes JSON/Pydantic errors. Never propagate private row contents.
            raise CatalogUnavailable from None

    def verify(self) -> dict[str, str]:
        """Local operator check, without loading the full companies table."""
        try:
            self._read(())
            return dict(self._metadata)
        except (OSError, ValueError, TypeError, OverflowError):
            raise CatalogUnavailable from None
