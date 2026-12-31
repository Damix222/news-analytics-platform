"""Real CAT-01 schema + real adapter; all records and source CSV are invented."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3

import pytest

from app.contracts import CompanyProfile
from app.modules.companies import sqlite_repository as module
from app.modules.companies.sqlite_repository import SqliteCompanyRepository
from app.modules.errors import CatalogUnavailable
from app.storage.catalog_validation import FLAG_COLUMNS, PRODUCT_COLUMNS
from scripts.build_catalog import ETL_VERSION
from support.catalog_fixtures import (
    EXACT, IDS, catalog_path, checksum, company, make_catalog, mutate,  # noqa: F401
)


def repository(path):
    return SqliteCompanyRepository(path, checksum(path))


def test_requested_profiles_only_exact_money_and_deterministic_name(catalog_path):
    before = catalog_path.read_bytes()
    repo = repository(catalog_path)
    profiles = repo.get_by_ids((IDS[1], IDS[0], IDS[0], "U_missing", "' OR 1=1--"))
    assert [p.company_id for p in profiles] == list(IDS[:2])
    profile = profiles[0]
    assert CompanyProfile.model_validate(profile.model_dump()) == profile
    assert profile.model_dump(mode="json")["revenue_amount"] == EXACT
    assert profile.okved_code == "01.01" and profile.group_id == "group_01_test"
    assert profile.display_name == f"Компания {IDS[0]}"
    assert profile == repo.get_by_ids((IDS[0],))[0]
    assert profiles[1].revenue_amount == 1000
    assert any("1000" in warning for warning in profiles[1].data_quality.warnings)
    assert catalog_path.read_bytes() == before
    assert {p.name for p in catalog_path.parent.iterdir()} == {"invented.csv", "catalog.sqlite", "catalog.provenance.jsonl"}
    catalog_path.unlink()


def test_empty_and_missing_do_not_create_file(tmp_path, monkeypatch):
    path = tmp_path / "absent.sqlite"
    repo = SqliteCompanyRepository(path, "0" * 64)
    monkeypatch.setattr(module, "open_readonly_sqlite", lambda *args: pytest.fail("Opened empty IDs"))
    assert repo.get_by_ids(()) == []
    assert not path.exists()


def test_nonexistent_id_and_chunking(catalog_path):
    repo = repository(catalog_path)
    assert repo.get_by_ids(("U_missing",)) == []
    ids = (*IDS, *(f"U_{number}" for number in range(10000, 12000)))
    assert [p.company_id for p in repo.get_by_ids(ids)] == list(IDS)


@pytest.mark.parametrize("column", FLAG_COLUMNS)
@pytest.mark.parametrize("value,expected", [(1, True), (0, False), (None, None)])
def test_every_flag_strict_tristate(catalog_path, column, value, expected):
    mutate(catalog_path, f"UPDATE companies SET {column}=? WHERE company_id=?", (value, IDS[0]))
    profile = repository(catalog_path).get_by_ids((IDS[0],))[0]
    actual = getattr(profile.product_flags if column in PRODUCT_COLUMNS else profile, column, None)
    if column == "negative_mark":
        assert column not in profile.model_dump()  # Internal only.
    else:
        assert actual is expected
    assert "fts_flag" not in profile.product_flags.model_dump()


@pytest.mark.parametrize("value,expected", [(0, False), (1, True)])
def test_quality_and_empty_money_preserved(catalog_path, value, expected):
    mutate(catalog_path, "UPDATE companies SET profile_complete=?, revenue_amount='', warnings_json=? "
           "WHERE company_id=?", (value, '["ETL warning", "Примечание"]', IDS[0]))
    profile = repository(catalog_path).get_by_ids((IDS[0],))[0]
    assert profile.revenue_amount is None
    assert profile.data_quality.profile_complete is expected
    assert profile.data_quality.warnings == ["ETL warning", "Примечание"]


@pytest.mark.parametrize("column,value", [
    *((column, 2) for column in (*FLAG_COLUMNS, "profile_complete")),
    *((column, "true") for column in FLAG_COLUMNS),
    ("loa", 0.5), ("loa", b"1"), ("warnings_json", "broken"),
    ("warnings_json", "{}"), ("warnings_json", '["ok", 1]'),
    ("warnings_json", '[true]'), ("revenue_amount", "NaN"),
    ("revenue_amount", "Infinity"), ("revenue_amount", b"123"), ("city", b"private"),
])
def test_corrupt_values_fail_closed(catalog_path, column, value):
    mutate(catalog_path, f"UPDATE companies SET {column}=? WHERE company_id=?", (value, IDS[0]))
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).get_by_ids((IDS[0],))
    catalog_path.unlink()


@pytest.mark.parametrize("sql", [
    "UPDATE catalog_meta SET value='99' WHERE key='schema_version'",
    "DELETE FROM catalog_meta WHERE key='etl_version'",
    "UPDATE catalog_meta SET value='{}' WHERE key='demo_ids'",
    "UPDATE catalog_meta SET value='[1]' WHERE key='demo_ids'",
    "UPDATE catalog_meta SET value='yesterday' WHERE key='built_at'",
    "UPDATE catalog_meta SET value='2026-10-22T12:00:00' WHERE key='built_at'",
    "UPDATE catalog_meta SET value='unknown' WHERE key='etl_version'",
    "UPDATE catalog_meta SET value='-1' WHERE key='source_companies_records'",
    "UPDATE catalog_meta SET value='yes' WHERE key='payments_imported'",
    "UPDATE catalog_meta SET value='abc' WHERE key='source_companies_sha256'",
    "DROP TABLE company_groups", "DROP TABLE source_issues", "DROP TABLE financial_links",
    "ALTER TABLE companies DROP COLUMN city", "DROP INDEX companies_group",
    "DROP INDEX companies_okved",
    "ALTER TABLE companies RENAME TO wrong_companies",
])
def test_bad_schema_metadata_indexes_fail_closed(catalog_path, sql):
    mutate(catalog_path, sql)
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).verify()
    catalog_path.unlink()


@pytest.mark.parametrize("table,replacement", [
    ("companies", "CREATE TABLE companies AS SELECT * FROM old"),
    ("company_groups", "CREATE TABLE company_groups(group_id TEXT NOT NULL, company_id TEXT NOT NULL)"),
    ("catalog_meta", "CREATE TABLE catalog_meta(key TEXT, value TEXT NOT NULL)"),
])
def test_missing_keys_and_wrong_types(catalog_path, table, replacement):
    with closing(sqlite3.connect(catalog_path)) as connection, connection:
        connection.execute(f"ALTER TABLE {table} RENAME TO old")
        connection.execute(replacement)
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).verify()


@pytest.mark.parametrize("ddl", [
    "CREATE INDEX companies_group ON companies(group_id DESC)",
    "CREATE INDEX companies_group ON companies(group_id COLLATE NOCASE)",
    "CREATE INDEX companies_group ON companies(city)",
    "CREATE INDEX companies_group ON companies(group_id) WHERE group_id IS NOT NULL",
])
def test_incompatible_index_structure(catalog_path, ddl):
    mutate(catalog_path, "DROP INDEX companies_group")
    mutate(catalog_path, ddl)
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).verify()


def test_declared_column_type_mismatch(catalog_path):
    # Corrupt only the synthetic file's declaration; never repair live schemas.
    with closing(sqlite3.connect(catalog_path)) as connection, connection:
        connection.execute("PRAGMA writable_schema=ON")
        connection.execute("UPDATE sqlite_schema SET sql=replace(sql, 'revenue_amount      TEXT', "
                           "'revenue_amount      REAL') WHERE name='companies'")
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).verify()


@pytest.mark.parametrize("expected", [None, "", "0" * 63, "g" * 64, "0" * 64])
def test_missing_malformed_or_mismatched_hash(catalog_path, expected):
    with pytest.raises(CatalogUnavailable):
        SqliteCompanyRepository(catalog_path, expected).get_by_ids(IDS)


def test_failed_checksum_not_rehashed_on_every_request(catalog_path, monkeypatch):
    calls = []
    original = module.verify_checksum
    def counted(*args):
        calls.append(args)
        return original(*args)
    monkeypatch.setattr(module, "verify_checksum", counted)
    repo = SqliteCompanyRepository(catalog_path, "0" * 64)
    for _ in range(3):
        with pytest.raises(CatalogUnavailable):
            repo.get_by_ids(IDS)
    assert len(calls) == 1


def test_schema_version_comes_from_catalog_meta_not_pragma(catalog_path):
    mutate(catalog_path, "PRAGMA user_version=99")
    assert repository(catalog_path).verify()["schema_version"] == "1"


@pytest.mark.parametrize("kind", ["missing", "directory", "relative", "not_sqlite", "truncated", "wal"])
def test_invalid_files_fail_without_creating_or_repairing(catalog_path, kind):
    path = catalog_path
    if kind == "missing":
        path.unlink()
    elif kind == "directory":
        path = path.parent
    elif kind == "relative":
        path = type(path)("catalog.sqlite")
    elif kind == "not_sqlite":
        path.write_bytes(b"private invalid file")
    elif kind == "truncated":
        path.write_bytes(path.read_bytes()[:120])
    elif kind == "wal":
        path.with_name(path.name + "-wal").write_bytes(b"unverified")
    before = path.read_bytes() if path.is_file() else None
    with pytest.raises(CatalogUnavailable):
        SqliteCompanyRepository(path, checksum(path) if before else "0" * 64).verify()
    assert (path.read_bytes() if path.is_file() else None) == before


def test_verification_once_concurrent_reads_and_change_rejected(catalog_path, monkeypatch):
    repo = SqliteCompanyRepository(catalog_path, checksum(catalog_path).upper())
    counts = {"hash": 0, "schema": 0}
    for name, key in (("verify_checksum", "hash"), ("validate_schema", "schema")):
        original = getattr(module, name)
        def counted(*args, _original=original, _key=key):
            counts[_key] += 1
            return _original(*args)
        monkeypatch.setattr(module, name, counted)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(repo.get_by_ids, [(IDS[0],)] * 6))
    assert all(result == results[0] for result in results)
    assert counts == {"hash": 1, "schema": 1}
    mutate(catalog_path, "UPDATE companies SET city='changed' WHERE company_id=?", (IDS[0],))
    for _ in range(2):
        with pytest.raises(CatalogUnavailable):
            repo.get_by_ids(IDS)
    assert counts == {"hash": 1, "schema": 1}


def test_conflicts_retained_but_never_returned(tmp_path):
    path = make_catalog(tmp_path, [company(IDS[0]), company(IDS[0], CITY="Другой город"), company(IDS[1])])
    assert [p.company_id for p in repository(path).get_by_ids(IDS)] == [IDS[1]]
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT excluded_reason FROM companies WHERE company_id=?", (IDS[0],)).fetchone() == ("conflicting_source_records",)


def test_connections_closed_and_queries_readonly(catalog_path, monkeypatch):
    real_connect = sqlite3.connect
    opened, statements = [], []
    class Observed(sqlite3.Connection):
        closed = False
        def close(self):
            super().close()
            self.closed = True
    def connect(*args, **kwargs):
        assert "mode=ro" in args[0]
        connection = real_connect(*args, **kwargs, factory=Observed)
        connection.set_trace_callback(statements.append)
        opened.append(connection)
        return connection
    monkeypatch.setattr(sqlite3, "connect", connect)
    repo = repository(catalog_path)
    repo.get_by_ids(IDS)
    repo.get_by_ids((IDS[0],))
    assert all(connection.closed for connection in opened)
    assert sum(sql == "PRAGMA quick_check" for sql in statements) == 1
    assert not any(sql.split()[0].upper() in {"INSERT", "UPDATE", "DELETE", "CREATE", "ALTER"} for sql in statements)
    catalog_path.unlink()


@pytest.mark.parametrize("version", ["0.4.0", "0.4.1"])
def test_compatible_etl_releases_keep_checksum_and_readonly_checks(catalog_path, version):
    mutate(catalog_path, "UPDATE catalog_meta SET value=? WHERE key='etl_version'", (version,))
    before = catalog_path.read_bytes()
    repo = repository(catalog_path)
    assert repo.verify()["etl_version"] == version
    assert [profile.company_id for profile in repo.get_by_ids(IDS)] == list(IDS)
    with pytest.raises(CatalogUnavailable):
        SqliteCompanyRepository(catalog_path, "0" * 64).verify()
    assert catalog_path.read_bytes() == before


@pytest.mark.parametrize("version", ["0.1.0", "0.4.2", "1.0.0", "0.4.0 ", "0.4.1 "])
def test_unreviewed_etl_releases_are_rejected(catalog_path, version):
    mutate(catalog_path, "UPDATE catalog_meta SET value=? WHERE key='etl_version'", (version,))
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).verify()


@pytest.mark.parametrize("key,value", [
    ("provenance_records", "-1"), ("provenance_records", "1.0"),
    ("provenance_records", "1"), ("provenance_sha256", "invalid"),
    ("provenance_sha256", "0" * 64),
])
def test_invalid_provenance_metadata(catalog_path, key, value):
    mutate(catalog_path, "UPDATE catalog_meta SET value=? WHERE key=?", (value, key))
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).verify()


def test_nonempty_provenance_not_required_for_runtime(tmp_path):
    path = make_catalog(tmp_path, [company(IDS[0], CL_PRODUCT_LOA_MARK="invalid")])
    path.with_suffix(".provenance.jsonl").unlink()
    meta = repository(path).verify()
    assert meta["provenance_records"] == "1" and meta["etl_version"] == ETL_VERSION
    assert repository(path).get_by_ids((IDS[0],))[0].product_flags.loa is None


@pytest.mark.parametrize("amount", ["-12345678901234567890.123456789", "1000", ""])
def test_final_etl_quality_and_warning_order(tmp_path, amount):
    path = make_catalog(tmp_path, [company(IDS[0], REVENUE_COMPANY=amount)])
    profile = repository(path).get_by_ids((IDS[0],))[0]
    assert profile.data_quality.profile_complete is False
    assert any("AMOUNT_WORKERS_SPARK_GRADATION" in warning for warning in profile.data_quality.warnings)
    assert profile.model_dump(mode="json")["revenue_amount"] == (amount or None)
    with closing(sqlite3.connect(path)) as connection:
        import json
        stored = connection.execute("SELECT warnings_json FROM companies").fetchone()[0]
    assert profile.data_quality.warnings == json.loads(stored)


@pytest.mark.parametrize("suffix", ["-journal", "-shm"])
def test_reject_unverified_sidecars(catalog_path, suffix):
    type(catalog_path)(str(catalog_path) + suffix).write_bytes(b"test")
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).verify()


def test_missing_check_constraint_rejected(catalog_path):
    with closing(sqlite3.connect(catalog_path)) as connection, connection:
        connection.execute("PRAGMA writable_schema=ON")
        connection.execute("UPDATE sqlite_schema SET sql=replace(sql, 'CHECK (loa IN (0,1))', '') "
                           "WHERE name='companies'")
    with pytest.raises(CatalogUnavailable):
        repository(catalog_path).verify()
