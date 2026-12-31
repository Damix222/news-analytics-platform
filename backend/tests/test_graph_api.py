"""HTTP graph tests over synthetic SQLite, without dependency overrides."""
from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.contracts import GraphResponse
from app.main import create_app
from app.modules.companies.sqlite_repository import SqliteCompanyRepository
from app.modules.graph.repository import GraphRepository
from support.catalog_fixtures import IDS, checksum, mutate
from test_graph_repository import CENTER, graph_path  # noqa: F401
from test_core import assert_envelope

HEADER = {"X-Demo-Actor-Id": "demo_ceo"}
URL = f"/api/v1/companies/{CENTER}/graph"


def application(path, **changes):
    return create_app(Settings(demo_mode=True, catalog_db_path=path,
                               catalog_expected_sha256=checksum(path), **changes))


@pytest.mark.parametrize("actor", ["demo_ceo", "demo_cfo"])
def test_graph_contract_access_directions_groups_and_hidden_profiles(graph_path, actor):
    app = application(graph_path)
    with TestClient(app) as client:
        response = client.get(URL, headers={"X-Demo-Actor-Id": actor})
        assert response.status_code == 200, response.text
        graph = GraphResponse.model_validate(response.json())
        assert [edge.edge_id for edge in graph.edges] == ["in", "out", "reverse", "unknown", "hidden"]
        assert [edge.is_intra_group for edge in graph.edges] == [False, True, True, None, None]
        assert (graph.edges[0].source_node_id, graph.edges[0].target_node_id) == (IDS[2], CENTER)
        assert graph.returned_edges == 5 and not graph.has_more
        assert graph.analysis_id is None and graph.scope == "company"
        nodes = {node.node_id: node for node in graph.nodes}
        assert len(nodes) == len(graph.nodes) == 5
        for key in ("U_888888", "U_999999"):
            assert not nodes[key].profile_available
            assert nodes[key].group_id is None
            assert nodes[key].display_name == f"Контрагент {key}"
        assert all(node.attention == "not_assessed" and node.reason_refs == [] for node in graph.nodes)
        assert all(edge.source == "payments_csv" and not edge.reason_refs for edge in graph.edges)
        assert response.json()["edges"][0]["pay_amount"] == "100"
        short = client.get(URL, params={"limit": 1}, headers=HEADER).json()
        assert short["returned_edges"] == 1 and short["has_more"] and len(short["nodes"]) == 2


@pytest.mark.parametrize("params,status,code", [
    ({"scope": "group"}, 409, "group_analysis_not_enabled"),
    ({"analysis_id": "private-analysis"}, 409, "graph_analysis_overlay_not_enabled"),
    ({"analysis_id": ""}, 409, "graph_analysis_overlay_not_enabled"),
    ({"limit": 0}, 422, "validation_error"),
    ({"limit": 101}, 422, "validation_error"),
    ({"limit": "bad"}, 422, "validation_error"),
    ({"scope": "invalid"}, 422, "validation_error"),
])
def test_errors_do_not_read_graph(graph_path, monkeypatch, params, status, code):
    monkeypatch.setattr(GraphRepository, "get_links", lambda *a: pytest.fail("Read graph"))
    with TestClient(application(graph_path)) as client:
        response = client.get(URL, params=params, headers=HEADER)
        assert_envelope(response, status, code)
        assert "private-analysis" not in response.text


@pytest.mark.parametrize("actor,status", [(None, 401), ("unknown", 401), ("demo_ceo", 403)])
def test_denied_before_any_catalog_io(graph_path, monkeypatch, actor, status):
    app = application(graph_path)
    with TestClient(app) as client:
        import sqlite3
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("Denied SQLite"))
        headers = {} if actor is None else {"X-Demo-Actor-Id": actor}
        assert_envelope(client.get("/api/v1/companies/U_999999/graph", headers=headers),
                        status, "http_401" if status == 401 else "company_access_denied")


@pytest.mark.parametrize("excluded", [False, True])
def test_allowed_missing_or_excluded_center_before_graph(graph_path, monkeypatch, excluded):
    mutate(graph_path, "UPDATE companies SET excluded_reason='conflict' WHERE company_id=?" if excluded
           else "DELETE FROM companies WHERE company_id=?", (CENTER,))
    monkeypatch.setattr(GraphRepository, "get_links", lambda *a: pytest.fail("Missing center read graph"))
    with TestClient(application(graph_path)) as client:
        assert_envelope(client.get(URL, headers=HEADER), 404, "http_404")


@pytest.mark.parametrize("kind", ["missing", "payments", "checksum", "schema", "row"])
def test_safe_503(graph_path, kind, caplog):
    if kind == "payments":
        mutate(graph_path, "UPDATE catalog_meta SET value='false' WHERE key='payments_imported'")
    elif kind == "schema":
        mutate(graph_path, "DROP TABLE financial_links")
    elif kind == "row":
        mutate(graph_path, "UPDATE financial_links SET pay_amount='private-invalid' WHERE edge_id='out'")
    app = application(graph_path)
    if kind == "missing":
        graph_path.unlink()
    if kind == "checksum":
        app.state.settings = app.state.settings.model_copy(update={"catalog_expected_sha256": "0" * 64})
    with TestClient(app) as client:
        response = client.get(URL, headers=HEADER)
        assert_envelope(response, 503, "http_503")
        assert str(graph_path) not in response.text + caplog.text
        assert "private-invalid" not in response.text + caplog.text
        assert "SELECT " not in response.text
        assert client.get("/api/v1/health").status_code == 200


def test_demo_disabled(graph_path):
    app = create_app(Settings(demo_mode=False))
    with TestClient(app) as client:
        assert_envelope(client.get(URL, headers=HEADER), 401, "http_401")


def test_missing_and_excluded_counterparty_and_unknown_group(graph_path):
    mutate(graph_path, "UPDATE companies SET excluded_reason='conflict' WHERE company_id=?", (IDS[1],))
    mutate(graph_path, "UPDATE companies SET group_id=NULL WHERE company_id=?", (IDS[2],))
    with TestClient(application(graph_path)) as client:
        graph = GraphResponse.model_validate(client.get(URL, headers=HEADER).json())
        assert not next(node for node in graph.nodes if node.node_id == IDS[1]).profile_available
        assert all(edge.is_intra_group is None for edge in graph.edges)


def test_profile_queries_are_batched_and_only_authorized(graph_path, monkeypatch):
    calls = []
    original = SqliteCompanyRepository.get_by_ids
    def get_by_ids(self, ids):
        calls.append(ids)
        return original(self, ids)
    monkeypatch.setattr(SqliteCompanyRepository, "get_by_ids", get_by_ids)
    with TestClient(application(graph_path)) as client:
        assert client.get(URL, headers=HEADER).status_code == 200
    assert calls == [(CENTER,), tuple(sorted(IDS[1:]))]


def test_confirmed_empty_graph(graph_path):
    mutate(graph_path, "DELETE FROM financial_links")
    with TestClient(application(graph_path)) as client:
        graph = GraphResponse.model_validate(client.get(URL, headers=HEADER).json())
        assert len(graph.nodes) == 1 and graph.returned_edges == 0
        assert graph.edges == [] and not graph.has_more


def test_openapi_graph_uses_existing_dto_and_query_limits():
    schema = create_app(Settings()).openapi()
    operation = schema["paths"]["/api/v1/companies/{company_id}/graph"]["get"]
    params = {param["name"]: param for param in operation["parameters"]}
    assert params["limit"]["schema"]["default"] == 10
    assert params["limit"]["schema"]["minimum"] == 1
    assert params["limit"]["schema"]["maximum"] == 100
    assert params["scope"]["schema"]["default"] == "company"
    assert "analysis_id" in params
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/GraphResponse",
    }
    for status in ("401", "403", "404", "409", "422", "503"):
        assert operation["responses"][status]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorResponse",
        }


def test_actual_uvicorn_graph_smoke(graph_path, tmp_path):
    import os
    from pathlib import Path
    import socket
    import subprocess
    import sys
    import time
    import httpx

    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    env = {**os.environ, "DEMO_MODE": "true", "SYNTHETIC_DEMO_MODE": "false",
           "CATALOG_DB_PATH": str(graph_path), "CATALOG_EXPECTED_SHA256": checksum(graph_path),
           "RUNTIME_DB_PATH": "", "ANALYSIS_EXECUTION_MODE": "disabled"}
    log = tmp_path / "graph-uvicorn.log"
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen([
            sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
            "--port", str(port), "--workers", "1", "--no-access-log",
        ], env=env, cwd=Path(__file__).resolve().parents[1], stdout=output, stderr=subprocess.STDOUT)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=2) as client:
            deadline = time.monotonic() + 15
            while True:
                assert process.poll() is None, "Uvicorn exited before health"
                try:
                    assert client.get("/api/v1/health").status_code == 200
                    break
                except httpx.TransportError:
                    assert time.monotonic() < deadline
                    time.sleep(.05)
            response = client.get(URL, headers=HEADER)
            assert response.status_code == 200
            graph = GraphResponse.model_validate(response.json())
            assert graph.returned_edges == 5
            assert client.get(URL).status_code == 401
    finally:
        process.terminate()
        process.wait(timeout=10)
    assert str(graph_path) not in log.read_text(encoding="utf-8")
    graph_path.unlink()
