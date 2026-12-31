"""Schema-independent read-only SQLite access; no catalog adapter or readiness."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import sqlite3

from app.modules.errors import CatalogUnavailable


@contextmanager
def open_readonly_sqlite(path: Path) -> Iterator[sqlite3.Connection]:
    """Open an existing absolute file and always close, including on read errors.

    Reading sqlite_schema forces SQLite to parse the file (SELECT 1 does not).
    This checks physical accessibility only, not ETL schema/version/integrity.
    Callers must translate their own DTO/mapping failures to CatalogUnavailable.
    """
    try:
        if not path.is_absolute() or not path.is_file():
            raise CatalogUnavailable
        # as_uri escapes spaces, Unicode, %, # and ? on Windows and POSIX.
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("SELECT name FROM sqlite_schema LIMIT 1").fetchone()
            yield connection
        finally:
            # Connection.__exit__ only handles transactions, not close().
            connection.close()
    except (OSError, sqlite3.Error):
        # Neither SQL nor paths/system error messages cross the storage boundary.
        raise CatalogUnavailable from None
