"""Readiness uses real wiring and temporary, entirely invented SQLite stores."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
import socket
import sqlite3
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.demo.seed_news import seed_news
from app.main import create_app
from app.storage import news_runtime as runtime
from app.storage import catalog_validation
from support.catalog_fixtures import catalog_path, checksum, mutate  # noqa: F401
from test_core import assert_envelope


@pytest.fixture
def stores(catalog_path, tmp_path):
    path = tmp_path / "runtime.sqlite"
    runtime.initialize_runtime(path)
    return Settings(catalog_db_path=catalog_path,
                    catalog_expected_sha256=checksum(catalog_path), runtime_db_path=path)


def assert_not_ready(client):
    response = client.get("/api/v1/ready")
    payload = assert_envelope(response, 503, "http_503")
    assert payload["error"] == {
        "code": "http_503", "message": "Сервис временно недоступен", "details": None,
    }
    assert client.get("/api/v1/health").json() == {"status": "ok"}
    return response


@pytest.mark.parametrize("mode", ["disabled", "mock", "live"])
def test_ready_uses_configured_stores_without_auth_or_network(stores, mode, monkeypatch):
    settings = stores.model_copy(update={"analysis_execution_mode": mode})
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("Network lookup"))
    with TestClient(create_app(settings)) as client:
        for headers in ({}, {"X-Demo-Actor-Id": "unknown"}):
            response = client.get("/api/v1/ready", headers=headers)
            assert response.status_code == 200
            # Keep response_model=None and its existing JSON null success shape.
            assert response.content == b"null"
        assert client.get("/api/v1/health").json() == {"status": "ok"}


@pytest.mark.parametrize("demo,synthetic", [(False, False), (True, False), (False, True), (True, True)])
def test_catalog_exemption_requires_both_demo_flags_and_verified_seed(stores, demo, synthetic):
    seed_settings = Settings(demo_mode=True, synthetic_demo_mode=True,
                             runtime_db_path=stores.runtime_db_path)
    seed_news(seed_settings)
    settings = Settings(demo_mode=demo, synthetic_demo_mode=synthetic,
                        runtime_db_path=stores.runtime_db_path)
    with TestClient(create_app(settings)) as client:
        if demo and synthetic:
            assert client.get("/api/v1/ready").status_code == 200
            # Seed approval is never cached, including rows outside a snapshot.
            with closing(sqlite3.connect(stores.runtime_db_path)) as connection, connection:
                connection.execute("DELETE FROM news_items WHERE news_id=(SELECT news_id FROM news_items LIMIT 1)")
        assert_not_ready(client)


@pytest.mark.parametrize("kind", ["missing", "corrupt", "no_hash", "bad_hash", "schema", "version", "sidecar"])
def test_catalog_failures_are_safe_503(stores, kind, caplog):
    path = stores.catalog_db_path
    if kind == "missing":
        path.unlink()
    elif kind == "corrupt":
        path.write_bytes(b"invented-invalid-sqlite")
    elif kind in ("no_hash", "bad_hash"):
        stores = stores.model_copy(update={"catalog_expected_sha256": None if kind == "no_hash" else "0" * 64})
    elif kind in ("schema", "version"):
        mutate(path, "DROP TABLE companies" if kind == "schema" else
               "UPDATE catalog_meta SET value='unsupported' WHERE key='schema_version'")
        stores = stores.model_copy(update={"catalog_expected_sha256": checksum(path)})
    else:
        path.with_name(path.name + "-wal").touch()
    with TestClient(create_app(stores)) as client:
        for _ in range(2):
            response = assert_not_ready(client)
            assert str(path) not in response.text + caplog.text
            assert "invented-invalid" not in response.text + caplog.text


def test_catalog_hash_is_cached_but_file_changes_fail_closed(stores, monkeypatch):
    verify = Mock(wraps=catalog_validation.verify_checksum)
    # Patch where the production reader imports the helper, retaining real I/O.
    monkeypatch.setattr("app.modules.companies.sqlite_repository.verify_checksum", verify)
    with TestClient(create_app(stores)) as client:
        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(executor.map(lambda _: client.get("/api/v1/ready"), range(8)))
        assert all(response.status_code == 200 for response in responses)
        assert verify.call_count == 1
        mutate(stores.catalog_db_path, "UPDATE catalog_meta SET value='changed' WHERE key='built_at'")
        assert_not_ready(client)
        assert verify.call_count == 1


@pytest.mark.parametrize("kind", ["unset", "missing", "corrupt", "foreign", "schema", "version", "journal"])
def test_unavailable_runtime_never_creates_or_migrates_database(stores, kind):
    path = stores.runtime_db_path
    if kind in ("unset", "missing"):
        path.unlink()
        path = path.parent / "nonexistent-parent" / "runtime.sqlite"
        stores = stores.model_copy(update={"runtime_db_path": None if kind == "unset" else path})
    elif kind == "corrupt":
        path.write_bytes(b"invented-invalid-runtime")
    else:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute({
                "foreign": "PRAGMA application_id=0",
                "schema": "DROP TABLE agent_traces",
                "version": "PRAGMA user_version=99",
                "journal": "PRAGMA journal_mode=DELETE",
            }[kind])
    before = path.read_bytes() if path.exists() else None
    with TestClient(create_app(stores)) as client:
        # Startup may create its existing lease sidecar, but readiness must not.
        names = set(path.parent.iterdir()) if path.parent.exists() else set()
        assert_not_ready(client)
        assert_not_ready(client)
        assert (set(path.parent.iterdir()) if path.parent.exists() else set()) == names
    assert (path.read_bytes() if path.exists() else None) == before


def test_runtime_failure_is_rechecked_after_success(stores, monkeypatch):
    monkeypatch.setattr(runtime, "BUSY_TIMEOUT_MS", 50)
    with TestClient(create_app(stores)) as client:
        assert client.get("/api/v1/ready").status_code == 200
        with closing(sqlite3.connect(stores.runtime_db_path, isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            try:
                assert_not_ready(client)
            finally:
                writer.rollback()
        assert client.get("/api/v1/ready").status_code == 200
        with closing(sqlite3.connect(stores.runtime_db_path)) as connection, connection:
            connection.execute("DROP TABLE agent_traces")
        assert_not_ready(client)


def test_runtime_write_access_is_required(stores, monkeypatch):
    connect = sqlite3.connect
    with TestClient(create_app(stores)) as client:
        def readonly_runtime(database, *args, **kwargs):
            connection = connect(database, *args, **kwargs)
            if str(database).startswith(stores.runtime_db_path.as_uri()):
                connection.execute("PRAGMA query_only=ON")
            return connection
        monkeypatch.setattr(sqlite3, "connect", readonly_runtime)
        assert_not_ready(client)


def test_readiness_requires_lifespan_and_exclusive_runtime_owner(stores):
    app = create_app(stores)
    with TestClient(app) as first:
        assert first.get("/api/v1/ready").status_code == 200
        with TestClient(create_app(stores)) as second:
            assert_not_ready(second)
        assert first.get("/api/v1/ready").status_code == 200
    # Calling the route without a running lifespan cannot reuse old ownership.
    assert_not_ready(TestClient(app))


def test_repeated_probes_leave_no_business_rows_or_file_changes(stores, monkeypatch):
    root = stores.runtime_db_path.parent
    def snapshot():
        # Windows locks the lease byte against reads while the app owns it.
        lease = stores.runtime_db_path.with_name(stores.runtime_db_path.name + ".lock")
        files = {}
        for path in root.rglob("*"):
            if path.is_file():
                stat = path.stat()
                content = stat.st_size if os.name == "nt" and path == lease else path.read_bytes()
                files[path.relative_to(root)] = (content, stat.st_mtime_ns)
        return files

    before_import = snapshot()
    app = create_app(stores)
    assert snapshot() == before_import  # Composition is still I/O-free.
    with TestClient(app) as client:
        before = snapshot()  # Existing startup lease/recovery is outside probes.
        statements = []
        connect = sqlite3.connect
        def traced_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connection.set_trace_callback(statements.append)
            return connection
        monkeypatch.setattr(sqlite3, "connect", traced_connect)
        for _ in range(3):
            assert client.get("/api/v1/ready").status_code == 200
            assert snapshot() == before
        assert "BEGIN IMMEDIATE" in statements
        assert not any(sql.lstrip().split()[0].upper() in {
            "INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP", "VACUUM", "REPLACE",
        } for sql in statements)
    # Connections are closed, also on Windows.
    stores.catalog_db_path.unlink()
    stores.runtime_db_path.unlink()


def test_ready_keeps_public_response_schemas(stores):
    with TestClient(create_app(stores)) as client:
        responses = client.get("/openapi.json").json()["paths"]["/api/v1/ready"]["get"]["responses"]
        assert responses["200"]["content"]["application/json"]["schema"] == {}
        for status in ("503", "422", "500", "default"):
            assert responses[status]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/ErrorResponse",
            }
