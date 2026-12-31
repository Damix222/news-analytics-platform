"""Stream company-adjacent links and retain only top-(limit+1).

Reuse the company reader's lazy checksum/schema verification, including its
failure latch and change guard. No schema/ETL compatibility rules live here.
"""

from heapq import nsmallest
from pathlib import Path
from threading import Lock

from app.contracts.graph import FinancialLink
from app.modules.companies.sqlite_repository import SqliteCompanyRepository
from app.modules.errors import CatalogUnavailable
from app.storage.catalog_validation import file_identity, read_metadata
from app.storage.sqlite_readonly import open_readonly_sqlite


class GraphRepository:
    def __init__(self, path: Path | None, expected_sha256: str | None):
        self.path = path
        self._catalog = SqliteCompanyRepository(path, expected_sha256) if path is not None else None
        self._identity = None
        self._lock = Lock()

    def get_links(self, company_id: str, limit: int) -> tuple[list[FinancialLink], bool]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Graph limit must be between 1 and 100")
        try:
            with self._lock:
                if self._catalog is None:
                    raise CatalogUnavailable
                identity = file_identity(self.path)
                if self._identity is not None and identity != self._identity:
                    raise CatalogUnavailable
                metadata = self._catalog.verify()
                if file_identity(self.path) != identity or metadata["payments_imported"] != "true":
                    raise CatalogUnavailable
                with open_readonly_sqlite(self.path) as connection:
                    connection.execute("BEGIN")
                    if read_metadata(connection) != metadata or file_identity(self.path) != identity:
                        raise CatalogUnavailable
                    cursor = connection.execute(
                        "SELECT edge_id, payer_id, beneficiary_id, pay_amount, "
                        "pay_count, record_count, is_self_loop FROM financial_links "
                        "WHERE (payer_id=? OR beneficiary_id=?) AND payer_id<>beneficiary_id",
                        (company_id, company_id),
                    )
                    try:
                        links = nsmallest(limit + 1, self._links(cursor), key=lambda link: (
                            link.pay_amount.copy_negate(), link.payer_id,
                            link.beneficiary_id, link.edge_id,
                        ))
                    finally:
                        cursor.close()  # Also release an interrupted iterator on Windows.
                    if file_identity(self.path) != identity:
                        raise CatalogUnavailable
                self._identity = identity
                return links[:limit], len(links) > limit
        except (OSError, ValueError, TypeError, OverflowError):
            raise CatalogUnavailable from None

    @staticmethod
    def _links(cursor):
        for edge_id, payer, beneficiary, amount, count, records, self_loop in cursor:
            if any(type(value) is not str or not value for value in (edge_id, payer, beneficiary)):
                raise CatalogUnavailable
            if type(self_loop) is not int or self_loop != 0:
                raise CatalogUnavailable
            yield FinancialLink(
                edge_id=edge_id, payer_id=payer, beneficiary_id=beneficiary,
                pay_amount=amount, pay_count=count, record_count=records,
                source="payments_csv",
            )
