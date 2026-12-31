"""Synthetic v1 CAT-01 fixtures with test-only payments_imported=true.

These are not CAT-02 artifacts; compatibility validation is never patched.
"""
from contextlib import closing
from decimal import localcontext
import sqlite3
import tracemalloc

import pytest

from app.modules.errors import CatalogUnavailable
from app.modules.graph import repository as module
from app.modules.graph.repository import GraphRepository
from support.catalog_fixtures import IDS, checksum, company, make_catalog, mutate

CENTER = IDS[0]


def edge(key, payer=CENTER, beneficiary=IDS[1], amount="20", count=2, records=1):
    return (key, payer, beneficiary, amount, count, records, int(payer == beneficiary))


def add_links(path, rows):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE catalog_meta SET value='true' WHERE key='payments_imported'")
        connection.executemany("INSERT INTO financial_links VALUES (?, ?, ?, ?, ?, ?, ?)", rows)


@pytest.fixture
def graph_path(tmp_path):
    path = make_catalog(tmp_path, [
        company(IDS[0]), company(IDS[1]), company(IDS[2], GROUP_ID="group_02_test"),
        company("U_999999"),
    ])
    add_links(path, [
        edge("out"), edge("in", IDS[2], CENTER, "100"),
        edge("reverse", IDS[1], CENTER, "9"),
        edge("unknown", beneficiary="U_888888", amount="7"),
        edge("hidden", beneficiary="U_999999", amount="6"),
        edge("self", beneficiary=CENTER, amount="999999999999999999999999999"),
        edge("unrelated", "U_555555", "U_666666", "99999999999999999999"),
    ])
    return path


def repository(path):
    return GraphRepository(path, checksum(path))


def test_both_directions_numeric_order_readonly_and_self_exclusion(graph_path):
    before = graph_path.read_bytes()
    repo = repository(graph_path)
    links, more = repo.get_links(CENTER, 10)
    assert [link.edge_id for link in links] == ["in", "out", "reverse", "unknown", "hidden"]
    assert [(link.payer_id, link.beneficiary_id) for link in links[:3]] == [
        (IDS[2], CENTER), (CENTER, IDS[1]), (IDS[1], CENTER),
    ]
    assert all(link.source == "payments_csv" for link in links)
    assert not more
    assert repo.get_links("' OR 1=1--", 10) == ([], False)
    assert graph_path.read_bytes() == before
    graph_path.unlink()


@pytest.mark.parametrize("limit", [1, 10, 100])
def test_limits_and_has_more(graph_path, limit):
    links, more = repository(graph_path).get_links(CENTER, limit)
    assert len(links) == min(limit, 5)
    assert more == (limit < 5)


def test_exact_sort_even_under_small_decimal_context(tmp_path):
    path = make_catalog(tmp_path)
    add_links(path, [edge("b", beneficiary="U_101", amount="999999999999999999999999999999.00000000000000000001"),
                     edge("c", beneficiary="U_102", amount="999999999999999999999999999999.00000000000000000002"),
                     edge("a", beneficiary="U_100", amount="999999999999999999999999999999.00000000000000000001")])
    with localcontext() as context:
        context.prec = 6
        repo = repository(path)
        result = repo.get_links(CENTER, 10)
        assert [link.edge_id for link in result[0]] == ["c", "a", "b"]
        assert repo.get_links(CENTER, 10) == result


def test_empty_confirmed_catalog_and_only_self(tmp_path):
    path = make_catalog(tmp_path)
    add_links(path, [edge("self", beneficiary=CENTER)])
    assert repository(path).get_links(CENTER, 1) == ([], False)
    assert repository(path).get_links(IDS[2], 100) == ([], False)


@pytest.mark.parametrize("sql", [
    "UPDATE catalog_meta SET value='false' WHERE key='payments_imported'",
    "UPDATE catalog_meta SET value='yes' WHERE key='payments_imported'",
    # Relabeling legacy payments lacks the required CAT-02 beneficiary index.
    "UPDATE catalog_meta SET value='0.5.0' WHERE key='etl_version'",
    "DELETE FROM catalog_meta WHERE key='built_at'",
    "DROP TABLE financial_links",
    "DROP INDEX companies_group",
])
def test_bad_metadata_and_schema(graph_path, sql):
    mutate(graph_path, sql)
    with pytest.raises(CatalogUnavailable):
        repository(graph_path).get_links(CENTER, 10)
    graph_path.unlink()


@pytest.mark.parametrize("value", [None, "", "invalid", "0" * 64])
def test_bad_checksum(graph_path, value):
    with pytest.raises(CatalogUnavailable):
        GraphRepository(graph_path, value).get_links(CENTER, 10)


@pytest.mark.parametrize("column,value", [
    ("pay_amount", "NaN"), ("pay_amount", "Infinity"), ("pay_amount", b"123"),
    ("pay_count", -1), ("pay_count", 0.5), ("record_count", -1),
    ("is_self_loop", 1), ("edge_id", ""),
])
def test_invalid_link_fails_closed_and_closes(graph_path, column, value):
    mutate(graph_path, f"UPDATE financial_links SET {column}=? WHERE edge_id='out'", (value,))
    with pytest.raises(CatalogUnavailable):
        repository(graph_path).get_links(CENTER, 10)
    graph_path.unlink()


def test_checksum_schema_once_and_changed_file_rejected(graph_path, monkeypatch):
    from app.modules.companies import sqlite_repository as catalog
    calls = []
    verify = catalog.verify_checksum
    monkeypatch.setattr(catalog, "verify_checksum", lambda *args: (calls.append(1), verify(*args))[1])
    repo = repository(graph_path)
    assert repo.get_links(CENTER, 10) == repo.get_links(CENTER, 10)
    assert len(calls) == 1
    mutate(graph_path, "UPDATE financial_links SET pay_amount='22' WHERE edge_id='out'")
    with pytest.raises(CatalogUnavailable):
        repo.get_links(CENTER, 10)
    assert len(calls) == 1


def test_replacement_during_read_rejected(graph_path, monkeypatch):
    original = module.file_identity
    calls = []
    def identity(path):
        value = original(path)
        calls.append(1)
        return value if len(calls) < 4 else (*value[:-1], value[-1] + 1)
    monkeypatch.setattr(module, "file_identity", identity)
    with pytest.raises(CatalogUnavailable):
        repository(graph_path).get_links(CENTER, 10)
    graph_path.unlink()


@pytest.mark.parametrize("bad", [False, True])
def test_all_connections_closed_readonly_even_on_mapping_error(graph_path, monkeypatch, bad):
    if bad:
        mutate(graph_path, "UPDATE financial_links SET pay_amount='private-invalid' WHERE edge_id='out'")
    original = sqlite3.connect
    opened, statements = [], []
    class Observed(sqlite3.Connection):
        closed = False
        def close(self):
            super().close()
            self.closed = True
    def connect(*args, **kwargs):
        assert "mode=ro" in args[0]
        conn = original(*args, **kwargs, factory=Observed)
        conn.set_trace_callback(statements.append)
        opened.append(conn)
        return conn
    monkeypatch.setattr(sqlite3, "connect", connect)
    repo = repository(graph_path)
    if bad:
        with pytest.raises(CatalogUnavailable):
            repo.get_links(CENTER, 10)
    else:
        repo.get_links(CENTER, 10)
        repo.get_links(CENTER, 10)
    assert opened and all(conn.closed for conn in opened)
    assert not any(sql.split()[0].upper() in {"INSERT", "UPDATE", "DELETE", "CREATE", "ALTER"} for sql in statements)
    graph_path.unlink()


def test_missing_corrupt_and_sidecars(tmp_path):
    path = tmp_path / "absent.sqlite"
    with pytest.raises(CatalogUnavailable):
        GraphRepository(path, "0" * 64).get_links(CENTER, 10)
    assert not path.exists()
    path.write_bytes(b"private-invalid")
    with pytest.raises(CatalogUnavailable):
        repository(path).get_links(CENTER, 10)
    path.unlink()
    path = make_catalog(tmp_path)
    add_links(path, [])
    type(path)(str(path) + "-wal").write_bytes(b"test")
    with pytest.raises(CatalogUnavailable):
        repository(path).get_links(CENTER, 10)


def test_large_stream_bounded_memory_and_determinism(tmp_path, monkeypatch):
    path = make_catalog(tmp_path)
    add_links(path, (edge(f"edge_{i:06}", beneficiary=f"U_{100000+i}", amount=str(i)) for i in range(20000)))
    from app.main import create_app
    from app.config import Settings
    original = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("Startup touched catalog"))
    create_app(Settings(demo_mode=True, catalog_db_path=path, catalog_expected_sha256=checksum(path)))
    repo = repository(path)
    monkeypatch.setattr(sqlite3, "connect", original)
    # Warm only the one-time hash/schema check before measuring streaming memory.
    first = repo.get_links(CENTER, 10)
    tracemalloc.start()
    try:
        second = repo.get_links(CENTER, 10)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert second == first and first[1]
    assert [link.edge_id for link in first[0]] == [f"edge_{i:06}" for i in range(19999, 19989, -1)]
    assert peak < 1_000_000, peak  # Would exceed many MB if all 20k DTOs were retained.


def test_full_limit_100_counts_only_external_related_edges(tmp_path):
    path = make_catalog(tmp_path)
    add_links(path, [*(edge(f"edge_{i:03}", beneficiary=f"U_{100000+i}", amount=str(i)) for i in range(105)),
                     edge("self", beneficiary=CENTER, amount="9999"),
                     edge("unrelated", "U_33333", "U_44444", "9999")])
    links, more = repository(path).get_links(CENTER, 100)
    assert len(links) == 100 and more
    assert [link.edge_id for link in links] == [f"edge_{i:03}" for i in range(104, 4, -1)]


def test_bad_initial_verification_is_latched(graph_path, monkeypatch):
    from app.modules.companies import sqlite_repository as catalog
    calls = []
    original = catalog.verify_checksum
    def verify(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(catalog, "verify_checksum", verify)
    repo = GraphRepository(graph_path, "0" * 64)
    for _ in range(3):
        with pytest.raises(CatalogUnavailable):
            repo.get_links(CENTER, 10)
    assert calls == [1]
