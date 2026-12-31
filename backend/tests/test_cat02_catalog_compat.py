"""CAT-02 reader acceptance using invented data only, without validator overrides."""
from contextlib import closing
import csv
from decimal import localcontext
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from app.contracts import GraphResponse
from app.modules.companies.sqlite_repository import SqliteCompanyRepository
from app.modules.errors import CatalogUnavailable
from app.modules.graph.repository import GraphRepository
from app.storage.catalog_validation import PAYMENT_COUNTERS
from app.storage.sqlite_readonly import open_readonly_sqlite
from scripts.build_catalog import COMPANIES
from support.catalog_fixtures import IDS, checksum, company, mutate
from test_core import assert_envelope
from test_graph_api import HEADER, URL, application
from test_graph_repository import CENTER, graph_path  # noqa: F401


def metadata(path, **values):
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany("INSERT OR REPLACE INTO catalog_meta VALUES (?,?)", values.items())


def cat02(path):
    metadata(path, etl_version="0.5.0", payments_imported="true")
    mutate(path, "CREATE INDEX financial_links_beneficiary ON financial_links(beneficiary_id)")
    return path


@pytest.fixture
def cat02_path(graph_path):
    return cat02(graph_path)


def verify(path):
    return SqliteCompanyRepository(path, checksum(path)).verify()


@pytest.mark.parametrize("version", ["0.4.0", "0.4.1", "0.5.0"])
@pytest.mark.parametrize("imported", ["false", "true"])
def test_version_matrix(graph_path, version, imported):
    if version == "0.5.0":
        cat02(graph_path)
    metadata(graph_path, etl_version=version, payments_imported=imported)
    with TestClient(application(graph_path)) as client:
        profile = client.get(f"/api/v1/companies/{CENTER}", headers=HEADER)
        assert profile.status_code == (503 if version == "0.5.0" and imported == "false" else 200)
        assert client.get(URL, headers=HEADER).status_code == (200 if imported == "true" else 503)


@pytest.mark.parametrize("ddl", [None,
    "CREATE INDEX financial_links_beneficiary ON financial_links(payer_id)",
    "CREATE INDEX financial_links_beneficiary ON financial_links(beneficiary_id,payer_id)",
    "CREATE INDEX financial_links_beneficiary ON financial_links(beneficiary_id DESC)",
    "CREATE INDEX financial_links_beneficiary ON financial_links(beneficiary_id COLLATE NOCASE)",
    "CREATE INDEX financial_links_beneficiary ON financial_links(beneficiary_id) WHERE pay_count>0",
    "CREATE UNIQUE INDEX financial_links_beneficiary ON financial_links(beneficiary_id,edge_id)",
    "CREATE UNIQUE INDEX financial_links_beneficiary ON financial_links(beneficiary_id)",
])
def test_bad_beneficiary_index(cat02_path, ddl):
    mutate(cat02_path, "DROP INDEX financial_links_beneficiary")
    mutate(cat02_path, "DELETE FROM financial_links")
    if ddl:
        mutate(cat02_path, ddl)
    with pytest.raises(CatalogUnavailable):
        verify(cat02_path)


@pytest.mark.parametrize("fragment", ["UNIQUE (payer_id, beneficiary_id)", "CHECK (is_self_loop IN (0,1))"])
def test_missing_pair_unique_or_check(cat02_path, fragment):
    # Rebuild the exact synthetic table while removing one required constraint.
    with closing(sqlite3.connect(cat02_path)) as db, db:
        ddl = db.execute("SELECT sql FROM sqlite_schema WHERE name='financial_links'").fetchone()[0]
        assert fragment in ddl
        db.execute("DROP TABLE financial_links")
        ddl = re.sub(r",\s*" + re.escape(fragment), "", ddl) if fragment.startswith("UNIQUE") else ddl.replace(fragment, "")
        db.execute(ddl)
        db.execute("CREATE INDEX financial_links_beneficiary ON financial_links(beneficiary_id)")
    with pytest.raises(CatalogUnavailable):
        verify(cat02_path)


def audit():
    result = {"payments_" + key: "0" for key in PAYMENT_COUNTERS}
    result.update(source_payments_sha256="a" * 64, payments_edge_id_version="payments-v1",
                  payments_source_pay_amount="999999999999999999999999.00000000000000000001",
                  payments_aggregated_pay_amount="999999999999999999999999.000000000000000000010")
    return result


def test_optional_audit_and_exact_comparisons(cat02_path):
    assert verify(cat02_path)["etl_version"] == "0.5.0"  # All audit fields absent.
    metadata(cat02_path, **audit())
    with localcontext() as ctx:
        ctx.prec = 3
        assert verify(cat02_path)["payments_edge_id_version"] == "payments-v1"
    metadata(cat02_path, payments_aggregated_pay_amount="999999999999999999999999.00000000000000000002")
    with pytest.raises(CatalogUnavailable):
        verify(cat02_path)


@pytest.mark.parametrize("key,value", [
    ("source_payments_sha256", "g" * 64), ("payments_edge_id_version", "payments-v2"),
    *(("payments_" + key, value) for key in PAYMENT_COUNTERS for value in ("-1", "1.0", "bad", b"1")),
    *(("payments_" + key, value) for key in ("source_pay_amount", "aggregated_pay_amount")
      for value in ("NaN", "sNaN", "Infinity", "-Infinity", "-0.01", "broken", "1_0", " 1", b"1")),
])
def test_bad_audit_field(cat02_path, key, value):
    metadata(cat02_path, **{key: value})
    with pytest.raises(CatalogUnavailable):
        verify(cat02_path)
    cat02_path.unlink()  # Handles close even on metadata errors on Windows.


@pytest.mark.parametrize("values", [
    {"source_records": "2", "accepted_records": "1"},
    {"accepted_records": "2", "record_count": "1"},
    {"source_pay_count": "2", "aggregated_pay_count": "1"},
    {"source_pay_amount": "1.01", "aggregated_pay_amount": "1.02"},
    {"self_loop_pairs": "2", "unique_pairs": "1"},
    {"repeated_pair_records": "2", "repeated_pair_groups": "1", "repeated_pair_extra_records": "0"},
    {"full_duplicate_records": "2", "full_duplicate_groups": "1", "full_duplicate_extra_records": "0"},
])
def test_audit_relationships(cat02_path, values):
    metadata(cat02_path, **{"payments_" + key: value for key, value in values.items()})
    with pytest.raises(CatalogUnavailable):
        verify(cat02_path)


@pytest.mark.parametrize("values", [
    {"source_records": "2"}, {"repeated_pair_records": "2", "repeated_pair_groups": "1"},
    {"unique_pairs": "1", "accepted_records": "2", "record_count": "2"},
    {"repeated_pair_records": "3", "repeated_pair_groups": "1", "repeated_pair_extra_records": "2"},
    {"full_duplicate_records": "3", "full_duplicate_groups": "1", "full_duplicate_extra_records": "2"},
])
def test_partial_and_repeated_audit_is_valid(cat02_path, values):
    metadata(cat02_path, **{"payments_" + key: value for key, value in values.items()})
    verify(cat02_path)


def test_cat02_http_directions_profiles_empty_and_readonly(cat02_path):
    before = cat02_path.read_bytes()
    with TestClient(application(cat02_path)) as client:
        response = client.get(URL, headers=HEADER)
        assert response.status_code == 200
        graph = GraphResponse.model_validate(response.json())
        assert [e.edge_id for e in graph.edges] == ["in", "out", "reverse", "unknown", "hidden"]
        assert (graph.edges[0].source_node_id, graph.edges[0].target_node_id) == (IDS[2], CENTER)
        assert not next(n for n in graph.nodes if n.node_id == "U_999999").profile_available
        assert client.get(URL, headers=HEADER, params={"limit": 1}).json()["has_more"]
    assert cat02_path.read_bytes() == before
    with open_readonly_sqlite(cat02_path) as db:
        assert db.execute("PRAGMA query_only").fetchone() == (1,)
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM financial_links")
    mutate(cat02_path, "DELETE FROM financial_links")
    with TestClient(application(cat02_path)) as client:
        response = client.get(URL, headers=HEADER)
        assert response.status_code == 200
        graph = GraphResponse.model_validate(response.json())
        assert not graph.edges and not graph.has_more and len(graph.nodes) == 1


@pytest.mark.parametrize("actor,status", [(None, 401), ("unknown", 401), ("demo_ceo", 403)])
def test_cat02_denied_before_io(cat02_path, monkeypatch, actor, status):
    app = application(cat02_path)
    with TestClient(app) as client:
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("Unauthorized SQLite IO"))
        response = client.get("/api/v1/companies/U_999999/graph",
                              headers={} if actor is None else {"X-Demo-Actor-Id": actor})
        assert response.status_code == status


@pytest.mark.parametrize("params,status", [({"scope": "group"}, 409),
    ({"analysis_id": "disabled"}, 409), ({"limit": 0}, 422), ({"limit": "bad"}, 422)])
def test_cat02_query_errors(cat02_path, params, status):
    with TestClient(application(cat02_path)) as client:
        assert client.get(URL, headers=HEADER, params=params).status_code == status


@pytest.mark.parametrize("excluded", [False, True])
def test_cat02_missing_or_excluded_center(cat02_path, excluded):
    mutate(cat02_path, "UPDATE companies SET excluded_reason='conflict' WHERE company_id=?" if excluded
           else "DELETE FROM companies WHERE company_id=?", (CENTER,))
    with TestClient(application(cat02_path)) as client:
        assert client.get(URL, headers=HEADER).status_code == 404


def test_cat02_exact_ties_and_self_only(cat02_path):
    mutate(cat02_path, "DELETE FROM financial_links")
    with closing(sqlite3.connect(cat02_path)) as db, db:
        db.executemany("INSERT INTO financial_links VALUES (?,?,?,?,?,?,?)", [
            ("b", CENTER, "U_102", "999999999999999999999999.00000000000000000001", 1, 1, 0),
            ("a", CENTER, "U_101", "999999999999999999999999.00000000000000000001", 1, 1, 0),
            ("c", CENTER, "U_103", "999999999999999999999999.00000000000000000002", 1, 1, 0),
        ])
    with localcontext() as ctx:
        ctx.prec = 3
        repo = GraphRepository(cat02_path, checksum(cat02_path))
        links, more = repo.get_links(CENTER, 2)
        assert [link.edge_id for link in links] == ["c", "a"] and more
        assert repo.get_links(CENTER, 2) == (links, more)
    mutate(cat02_path, "DELETE FROM financial_links")
    mutate(cat02_path, "INSERT INTO financial_links VALUES ('self',?,?, '9999',1,1,1)", (CENTER, CENTER))
    assert GraphRepository(cat02_path, checksum(cat02_path)).get_links(CENTER, 1) == ([], False)


def test_cat02_metadata_failure_closes_handles(cat02_path, monkeypatch):
    metadata(cat02_path, payments_source_pay_amount="broken")
    original = sqlite3.connect
    opened = []
    def connect(*args, **kwargs):
        assert "mode=ro" in args[0]
        db = original(*args, **kwargs)
        opened.append(db)
        return db
    monkeypatch.setattr(sqlite3, "connect", connect)
    with pytest.raises(CatalogUnavailable):
        verify(cat02_path)
    assert opened
    for db in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")


@pytest.mark.parametrize("kind", ["checksum", "changed", "corrupt", "index", "metadata", "table"])
def test_cat02_security_safe_errors(cat02_path, kind, caplog):
    if kind == "corrupt":
        cat02_path.write_bytes(b"private-invalid")
    elif kind == "index":
        mutate(cat02_path, "DROP INDEX financial_links_beneficiary")
    elif kind == "table":
        mutate(cat02_path, "DROP TABLE financial_links")
    elif kind == "metadata":
        metadata(cat02_path, payments_source_pay_amount="private-invalid")
    app = application(cat02_path)
    if kind == "checksum":
        app.state.settings = app.state.settings.model_copy(update={"catalog_expected_sha256": "0" * 64})
    with TestClient(app) as client:
        if kind == "changed":
            assert client.get(URL, headers=HEADER).status_code == 200
            metadata(cat02_path, payments_source_records="99")
        response = client.get(URL, headers=HEADER)
        assert_envelope(response, 503, "http_503")
        for secret in (str(cat02_path), "private-invalid", "SELECT ", "sqlite3."):
            assert secret not in response.text + caplog.text
    cat02_path.unlink()


@pytest.mark.parametrize("empty", [False, True])
def test_real_cat02_builder_http_e2e(tmp_path, empty):
    """Build with the accepted CAT-02 ETL, then read the result through HTTP."""
    builder = Path(__file__).parents[1] / "scripts/build_catalog.py"
    source, payments, target = (tmp_path / name for name in ("companies.csv", "payments.csv", "catalog.sqlite"))
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(COMPANIES)
        writer.writerows([company(key) for key in IDS])
    large = "999999999999999999999999999999.00000000000000000001"
    with payments.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(("BENEFICIARY", "PAYER", "PAY_AMT", "PAY_CNT"))
        writer.writerows([] if empty else [
            [IDS[1], CENTER, large, "1"], [IDS[1], CENTER, "0.00000000000000000001", "2"],
            [CENTER, IDS[2], "100", "1"], [CENTER, IDS[1], "9", "1"],
            [CENTER, CENTER, large, "1"], ["U_888888", CENTER, "0", "0"],
            ["U_888888", CENTER, "0", "0"],
        ])
    result = subprocess.run([sys.executable, str(builder), "--companies", str(source),
                             "--payments", str(payments), "--output", str(target)], capture_output=True)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    before = target.read_bytes()
    assert verify(target)["etl_version"] == "0.5.0"
    with TestClient(application(target)) as client:
        assert client.get(f"/api/v1/companies/{CENTER}", headers=HEADER).status_code == 200
        response = client.get(URL, headers=HEADER)
        assert response.status_code == 200
        GraphResponse.model_validate(response.json())
        graph = response.json()
        if empty:
            assert graph["edges"] == [] and not graph["has_more"] and graph["returned_edges"] == 0
            assert len(graph["nodes"]) == 1
            assert target.read_bytes() == before
            return
        assert [e["pay_amount"] for e in graph["edges"]] == [
            "999999999999999999999999999999.00000000000000000002", "100", "9", "0"]
        assert [(e["source_node_id"], e["target_node_id"]) for e in graph["edges"][:3]] == [
            (CENTER, IDS[1]), (IDS[2], CENTER), (IDS[1], CENTER)]
        assert graph["returned_edges"] == 4 and not graph["has_more"]
        assert client.get(URL, headers=HEADER, params={"limit": 1}).json()["has_more"]
        assert not next(n for n in graph["nodes"] if n["node_id"] == "U_888888")["profile_available"]
        assert client.get(URL).status_code == 401
        assert client.get("/api/v1/companies/U_888888/graph", headers=HEADER).status_code == 403
    assert target.read_bytes() == before
