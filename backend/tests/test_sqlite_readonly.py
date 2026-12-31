"""Physical access/lifecycle tests against temporary, synthetic SQLite files."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3

import pytest

from app.modules.errors import CatalogUnavailable
from app.storage.sqlite_readonly import open_readonly_sqlite
from support.sqlite_fixtures import sqlite_catalog, sqlite_profiles  # noqa: F401


def test_select_query_only_hash_and_windows_cleanup(sqlite_catalog):
    before = sqlite_catalog.read_bytes()
    with open_readonly_sqlite(sqlite_catalog) as connection:
        assert connection.execute("PRAGMA query_only").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM test_company_profiles").fetchone() == (5,)
    assert sha256(sqlite_catalog.read_bytes()).digest() == sha256(before).digest()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")
    sqlite_catalog.unlink()  # Windows rejects unlink when SQLite retains a handle.


@pytest.mark.parametrize("statement", [
    "INSERT INTO test_company_profiles VALUES ('U_NEW', '{}')",
    "UPDATE test_company_profiles SET profile_json='{}'",
    "DELETE FROM test_company_profiles",
    "CREATE TABLE forbidden (id TEXT)",
])
@pytest.mark.parametrize("disable_query_only", [False, True])
def test_writes_fail_even_without_query_only(sqlite_catalog, statement, disable_query_only):
    before = sqlite_catalog.read_bytes()
    with pytest.raises(CatalogUnavailable):
        with open_readonly_sqlite(sqlite_catalog) as connection:
            if disable_query_only:
                connection.execute("PRAGMA query_only=OFF")
            connection.execute(statement)
    assert sqlite_catalog.read_bytes() == before
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")
    sqlite_catalog.unlink()


def test_missing_directory_and_file_are_not_created(tmp_path):
    path = tmp_path / "missing" / "catalog.sqlite"
    with pytest.raises(CatalogUnavailable):
        with open_readonly_sqlite(path):
            pytest.fail("Missing SQLite opened")
    assert not path.parent.exists()


@pytest.mark.parametrize("kind", ["relative", "directory"])
def test_invalid_path_is_rejected(tmp_path, kind):
    path = Path("relative.sqlite") if kind == "relative" else tmp_path
    with pytest.raises(CatalogUnavailable):
        with open_readonly_sqlite(path):
            pytest.fail("Invalid path opened")


def test_connection_closes_on_non_storage_exception(sqlite_catalog):
    with pytest.raises(RuntimeError, match="test consumer"):
        with open_readonly_sqlite(sqlite_catalog) as connection:
            raise RuntimeError("test consumer")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")
    sqlite_catalog.unlink()


def test_connect_failure_does_not_recreate_file(sqlite_catalog, monkeypatch):
    real_connect = sqlite3.connect

    def removed_between_check_and_open(*args, **kwargs):
        sqlite_catalog.unlink()
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", removed_between_check_and_open)
    with pytest.raises(CatalogUnavailable):
        with open_readonly_sqlite(sqlite_catalog):
            pytest.fail("Removed SQLite opened")
    assert not sqlite_catalog.exists()


def test_schema_probe_rejects_corruption_and_closes(tmp_path, monkeypatch):
    path = tmp_path / "corrupt.sqlite"
    content = b"synthetic invalid SQLite"
    path.write_bytes(content)
    opened = []
    real_connect = sqlite3.connect

    def record_connection(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", record_connection)
    with pytest.raises(CatalogUnavailable):
        with open_readonly_sqlite(path):
            pytest.fail("Corrupt SQLite reached the consumer")
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].execute("SELECT 1")
    assert path.read_bytes() == content
    path.unlink()


def test_schema_independent_probe_accepts_unrelated_schema(tmp_path):
    path = tmp_path / "unrelated.sqlite"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE unrelated (id TEXT)")
    with open_readonly_sqlite(path) as connection:
        assert connection.execute("SELECT * FROM unrelated").fetchall() == []


@pytest.mark.parametrize("path,uri", [
    (PureWindowsPath("C:/Тестовый каталог/a # %?.sqlite"),
     "file:///C:/%D0%A2%D0%B5%D1%81%D1%82%D0%BE%D0%B2%D1%8B%D0%B9%20%D0%BA%D0%B0%D1%82%D0%B0%D0%BB%D0%BE%D0%B3/a%20%23%20%25%3F.sqlite"),
    (PurePosixPath("/test catalog/a # %?.sqlite"),
     "file:///test%20catalog/a%20%23%20%25%3F.sqlite"),
])
def test_uri_encoding_for_both_platforms(path, uri):
    assert path.as_uri() == uri
