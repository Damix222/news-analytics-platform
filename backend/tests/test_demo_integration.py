"""BE-05: real app wiring/SQLite, offline CLI and loopback HTTP; artificial data only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from threading import Event
import time

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
import pytest

from app.config import Settings, load_settings
from app.demo.companies import SyntheticCompanyRepository
from app.demo.seed_news import SeedRefused, demo_news, seed_news
from app.main import create_app
from app.modules.companies.repository import UnavailableCompanyRepository
from app.modules.news.mapping import extract_topics
from app.storage import news_runtime as runtime
from test_core import assert_envelope

BACKEND = Path(__file__).resolve().parents[1]
IDS = ["U_10101", "U_20202", "U_30303"]
HEADERS = {"X-Demo-Actor-Id": "demo_ceo"}


def database_contents(path):
    with closing(sqlite3.connect(path)) as connection:
        return (
            connection.execute("SELECT * FROM news_items ORDER BY news_id").fetchall(),
            connection.execute("SELECT * FROM runtime_news_state").fetchall(),
            connection.execute("SELECT * FROM sqlite_schema ORDER BY name").fetchall(),
        )


@pytest.fixture
def demo_settings(tmp_path):
    path = tmp_path / "Отдельное demo # %" / "runtime.sqlite"
    path.parent.mkdir()
    runtime.initialize_runtime(path)
    return Settings(demo_mode=True, synthetic_demo_mode=True, runtime_db_path=path)


@pytest.fixture
def demo_api(demo_settings):
    items = seed_news(demo_settings)
    application = create_app(demo_settings)
    assert not application.dependency_overrides
    with TestClient(application, headers=HEADERS) as client:
        yield client, items, demo_settings


@pytest.mark.parametrize("demo,synthetic", [(False, False), (True, False), (False, True), (True, True)])
def test_modes(demo, synthetic, tmp_path):
    app = create_app(Settings(demo_mode=demo, synthetic_demo_mode=synthetic,
                              runtime_db_path=tmp_path / "missing.sqlite"))
    assert isinstance(app.state.company_repository,
                      SyntheticCompanyRepository if demo and synthetic else UnavailableCompanyRepository)
    with TestClient(app, headers=HEADERS) as client:
        response = client.get("/api/v1/companies")
        assert response.status_code == (200 if demo and synthetic else 503 if demo else 401)
        assert client.get("/api/v1/health").status_code == 200
        assert_envelope(client.get("/api/v1/ready"), 503, "http_503")
        assert client.get("/api/v1/news", params={"company_id": IDS[0]}).status_code == (503 if demo else 401)
    assert not (tmp_path / "missing.sqlite").exists()


def test_settings_default_environment_and_catalog_conflict(monkeypatch, tmp_path):
    monkeypatch.delenv("SYNTHETIC_DEMO_MODE", raising=False)
    monkeypatch.delenv("CATALOG_DB_PATH", raising=False)
    assert Settings().synthetic_demo_mode is False
    assert load_settings().synthetic_demo_mode is False
    monkeypatch.setenv("SYNTHETIC_DEMO_MODE", "true")
    assert load_settings().synthetic_demo_mode is True
    for demo in (False, True):
        with pytest.raises(ValidationError):
            Settings(demo_mode=demo, synthetic_demo_mode=True, catalog_db_path=tmp_path / "catalog.sqlite")
    monkeypatch.setenv("SYNTHETIC_DEMO_MODE", "invalid")
    with pytest.raises(ValidationError):
        load_settings()


def test_profiles_are_artificial_filtered_unique_and_isolated():
    repository = SyntheticCompanyRepository()
    profiles = repository.get_by_ids(tuple(IDS + IDS + ["U_OTHER"]))
    assert [item.company_id for item in profiles] == IDS
    assert len({item.okved_code for item in profiles}) == 3
    assert len({item.product_flags.loa for item in profiles}) == 3
    for item in profiles:
        assert "Синтетическая" in item.display_name
        assert item.revenue_amount is item.group_id is item.city is item.region is None
        assert item.is_large_business is True
        assert "синтетический тестовый флаг" in " ".join(item.data_quality.warnings)
    profiles[0].data_quality.warnings.clear()
    assert repository.get_by_ids((IDS[0],))[0].data_quality.warnings
    assert repository.get_by_ids(("U_OTHER",)) == []


@pytest.mark.parametrize("actor,role", [("demo_ceo", "ceo"), ("demo_cfo", "cfo")])
def test_actors_companies_and_company_access(demo_api, actor, role):
    client, _, _ = demo_api
    headers = {"X-Demo-Actor-Id": actor}
    me = client.get("/api/v1/me", headers=headers).json()
    assert me["role"] == role and me["allowed_company_ids"] == IDS
    assert [p["company_id"] for p in client.get("/api/v1/companies", headers=headers).json()["items"]] == IDS
    for company in IDS:
        assert client.get(f"/api/v1/companies/{company}", headers=headers).status_code == 200
    for path in ("/api/v1/companies/U_OTHER", "/api/v1/news?company_id=U_OTHER"):
        assert_envelope(client.get(path, headers=headers), 403, "company_access_denied")
    for query in ("role=cfo", "allowed_company_ids=U_OTHER", "actor_id=demo_cfo"):
        assert_envelope(client.get(f"/api/v1/news?company_id=U_10101&{query}"), 422, "validation_error")


@pytest.mark.parametrize("actor", [None, "unknown", "ceo"])
def test_actor_required_before_runtime_and_validation(actor):
    headers = {} if actor is None else {"X-Demo-Actor-Id": actor}
    with TestClient(create_app(Settings(demo_mode=True, synthetic_demo_mode=True))) as client:
        for path in ("/api/v1/me", "/api/v1/companies", "/api/v1/news?limit=bad", "/api/v1/news/missing"):
            assert_envelope(client.get(path, headers=headers), 401, "http_401")


def test_no_private_input_io_or_database_creation(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("App composition must not open files or SQLite")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", forbidden)
        patch.setattr(sqlite3, "connect", forbidden)
        create_app(Settings(demo_mode=True, synthetic_demo_mode=True, runtime_db_path=tmp_path / "missing.sqlite"))
    env = cli_environment(tmp_path / "missing.sqlite")
    result = subprocess.run([sys.executable, "-c", "import app.main; import app.demo.seed_news"],
                            cwd=BACKEND, env=env, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "missing.sqlite").exists()


def test_seed_offline_stable_dates_topics_and_repeat(demo_settings, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Seed attempted network access")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    saved = seed_news(demo_settings)
    assert len(saved) == len({item.news_id for item in saved}) == 12
    later = demo_news(datetime.now(timezone.utc) + timedelta(days=10))
    assert [n.news_id for n in saved] == [n.news_id for n in later]
    before = database_contents(demo_settings.runtime_db_path)
    # Simulate a later-day seed: existing immutable dates/content must win.
    import app.demo.seed_news as seed_module
    class LaterClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(timezone.utc) + timedelta(days=10)
    monkeypatch.setattr(seed_module, "datetime", LaterClock)
    assert seed_news(demo_settings) == saved
    assert database_contents(demo_settings.runtime_db_path) == before
    assert {n.news_id for n in runtime.NewsRuntimeRepository(demo_settings.runtime_db_path).snapshot()[1]} == {n.news_id for n in saved}
    assert any(n.published_at is None for n in saved)
    for item in saved:
        assert item.source_name == "Synthetic demo source"
        assert item.source_url.startswith("https://example.org/synthetic-demo/v1/")
        assert "Синтетическая" in item.title and "синтетическая" in item.body_text
        assert item.topics == extract_topics(item.title + "\n" + item.body_text)
        assert item.fetched_at.utcoffset() == timedelta(0)
    assert demo_news(saved[0].fetched_at) == saved


@pytest.mark.parametrize("kind", ["foreign", "mixed", "partial", "tampered", "malformed", "schema", "catalog", "missing", "empty", "foreign_schema"])
def test_seed_refuses_unsafe_runtime_unchanged(demo_settings, kind):
    path = demo_settings.runtime_db_path
    repository = runtime.NewsRuntimeRepository(path)
    if kind in ("mixed", "tampered", "malformed"):
        seed_news(demo_settings)
    if kind in ("foreign", "mixed"):
        repository.save(demo_news(datetime.now(timezone.utc))[0].model_copy(update={
            "news_id": "foreign", "source_url": "https://example.org/foreign", "content_fingerprint": "foreign",
        }))
    elif kind == "partial":
        repository.save(demo_news(datetime.now(timezone.utc))[0])
    elif kind in ("tampered", "malformed", "schema"):
        with closing(sqlite3.connect(path)) as connection, connection:
            if kind == "schema":
                connection.execute("PRAGMA user_version=99")
            elif kind == "malformed":
                connection.execute("UPDATE news_items SET item_json='{}'")
            else:
                item = demo_news(datetime.now(timezone.utc))[0]
                connection.execute("UPDATE news_items SET item_json=? WHERE news_id=?", (
                    item.model_copy(update={"title": "altered"}).model_dump_json(), item.news_id,
                ))
    elif kind == "catalog":
        path = path.with_name("catalog.sqlite")
        runtime.initialize_runtime(path)
        demo_settings = demo_settings.model_copy(update={"runtime_db_path": path})
    else:
        path.unlink()
        if kind == "empty":
            path.touch()
        elif kind == "foreign_schema":
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("CREATE TABLE private_data (id INTEGER)")
    before = path.read_bytes() if path.exists() else None
    with pytest.raises((SeedRefused, runtime.RuntimeUnavailable)):
        seed_news(demo_settings)
    assert (path.read_bytes() if path.exists() else None) == before
    if path.exists():
        path.unlink()  # Windows: no leaked SQLite handles on any refusal.


def cli_environment(path):
    return {**os.environ, "DEMO_MODE": "true", "SYNTHETIC_DEMO_MODE": "true",
            "RUNTIME_DB_PATH": str(path), "CATALOG_DB_PATH": "", "PYTHONIOENCODING": "utf-8"}


@pytest.mark.parametrize("changes", [
    {"DEMO_MODE": "false"}, {"SYNTHETIC_DEMO_MODE": "false"},
    {"RUNTIME_DB_PATH": ""}, {"RUNTIME_DB_PATH": "relative.sqlite"},
    {"CATALOG_DB_PATH": "relative.sqlite"},
])
def test_cli_refuses_unsafe_settings_without_private_diagnostics(demo_settings, changes):
    before = database_contents(demo_settings.runtime_db_path)
    result = subprocess.run([sys.executable, "-m", "app.demo.seed_news"], cwd=BACKEND,
                            env={**cli_environment(demo_settings.runtime_db_path), **changes},
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 1
    assert "Seed refused" in result.stderr
    assert "Traceback" not in result.stderr and str(demo_settings.runtime_db_path) not in result.stderr
    assert database_contents(demo_settings.runtime_db_path) == before


def test_seed_guard_and_inserts_share_writer_lock(demo_settings):
    entered, release, writer_started = Event(), Event(), Event()
    repository = runtime.NewsRuntimeRepository(demo_settings.runtime_db_path)
    items = demo_news(datetime.now(timezone.utc))
    def guard(existing):
        assert existing == []
        entered.set()
        assert release.wait(10)
    def writer():
        writer_started.set()
        return repository.save(items[0])
    with ThreadPoolExecutor(max_workers=2) as executor:
        seed = executor.submit(repository.save_many, items, validate_existing=guard)
        assert entered.wait(10)
        write = executor.submit(writer)
        try:
            assert writer_started.wait(10)
            assert not write.done()
        finally:
            release.set()
        assert seed.result(timeout=10) == items
        assert write.result(timeout=10) == items[0]


def test_feed_ranking_all_six_combinations_and_pagination(demo_api):
    client, _, _ = demo_api
    results = {}
    for company in IDS:
        for role in ("ceo", "cfo"):
            headers = {"X-Demo-Actor-Id": f"demo_{role}"}
            query = {"company_id": company, "limit": 5}
            first = client.get("/api/v1/news", params=query, headers=headers).json()
            stamp = first["ranking_as_of"]
            pages = [first] + [client.get("/api/v1/news", params={
                **query, "offset": offset, "ranking_as_of": stamp,
            }, headers=headers).json() for offset in (5, 10)]
            assert [len(page["items"]) for page in pages] == [5, 5, 2]
            assert all(page["ranking_as_of"] == stamp and page["total"] == 12 for page in pages)
            rows = [row for page in pages for row in page["items"]]
            assert len({row["news"]["news_id"] for row in rows}) == 12
            assert all(row["role"] == role and row["company_id"] == company for row in rows)
            assert all(row["rank_score"] == sum(reason["points"] for reason in row["relevance_reasons"]) for row in rows)
            assert all(row["ranking_version"] == "ranker_v1" for row in rows)
            repeat = client.get("/api/v1/news", params={**query, "ranking_as_of": stamp}, headers=headers).json()
            assert repeat == first
            results[company, role] = {row["news"]["source_url"].rsplit("/", 1)[1]: row for row in rows}
    rates = [results[company, "cfo"]["rates"] for company in IDS]
    assert [r["rank_score"] for r in rates] == [4, 7, 4]
    assert results[IDS[0], "cfo"]["rates"]["rank_score"] - results[IDS[0], "ceo"]["rates"]["rank_score"] == 2
    for company, slug in zip(IDS, ("retail", "transport", "construction")):
        assert any(r["feature"] == "industry_match" for r in results[company, "ceo"][slug]["relevance_reasons"])
    assert_envelope(client.get("/api/v1/news?company_id=U_10101&limit=0"), 422, "validation_error")


@pytest.mark.parametrize("established_snapshot", [False, True])
def test_news_detail_exact_json_reload_and_no_snapshot_mutation(demo_api, monkeypatch, established_snapshot):
    client, items, settings = demo_api
    if established_snapshot:
        client.get("/api/v1/news?company_id=U_10101")
    before = database_contents(settings.runtime_db_path)
    def forbidden(*args, **kwargs):
        pytest.fail("Detail must not load snapshot")
    monkeypatch.setattr(runtime.NewsRuntimeRepository, "snapshot", forbidden)
    for item in items:
        for _ in range(2):
            response = client.get(f"/api/v1/news/{item.news_id}")
            assert response.status_code == 200
            assert response.json() == item.model_dump(mode="json")
    assert_envelope(client.get("/api/v1/news/missing"), 404, "http_404")
    assert_envelope(client.get("/api/v1/news/%27%20OR%201=1--"), 404, "http_404")
    assert database_contents(settings.runtime_db_path) == before
    settings.runtime_db_path.unlink()


@pytest.mark.parametrize("kind", ["missing", "corrupt", "schema", "json", "index", "busy"])
def test_detail_runtime_failures_are_safe_503(demo_api, kind, monkeypatch, caplog):
    client, items, settings = demo_api
    path = settings.runtime_db_path
    private = "private-synthetic-diagnostic"
    blocker = None
    if kind == "missing":
        path.unlink()
    elif kind == "corrupt":
        path.write_bytes(private.encode())
    elif kind in ("schema", "json", "index"):
        with closing(sqlite3.connect(path)) as connection, connection:
            if kind == "schema":
                connection.execute("PRAGMA user_version=99")
            elif kind == "json":
                connection.execute("UPDATE news_items SET item_json=?", (private,))
            else:
                connection.execute("UPDATE news_items SET fetched_at='wrong'")
    else:
        monkeypatch.setattr(runtime, "BUSY_TIMEOUT_MS", 20)
        blocker = sqlite3.connect(path)
        blocker.execute("BEGIN IMMEDIATE")
    try:
        response = client.get(f"/api/v1/news/{items[0].news_id}")
        assert_envelope(response, 503, "http_503")
        assert str(path) not in response.text + caplog.text
        assert private not in response.text + caplog.text
    finally:
        if blocker:
            blocker.close()
    if path.exists():
        path.unlink()


def test_detail_safe_unexpected_500(demo_api, monkeypatch, caplog):
    client, items, _ = demo_api
    def broken(*args):
        raise RuntimeError("private-synthetic-exception /private/runtime.sqlite")
    monkeypatch.setattr(runtime.NewsRuntimeRepository, "get_by_id", broken)
    response = client.get(f"/api/v1/news/{items[0].news_id}")
    assert_envelope(response, 500, "internal_error")
    assert "private-synthetic-exception" not in response.text + caplog.text


def test_detail_independent_of_company_catalog_and_openapi(demo_settings):
    item = seed_news(demo_settings)[0]
    settings = demo_settings.model_copy(update={"synthetic_demo_mode": False})
    with TestClient(create_app(settings), headers=HEADERS) as client:
        assert client.get("/api/v1/companies").status_code == 503
        assert client.get(f"/api/v1/news/{item.news_id}").json() == item.model_dump(mode="json")
        schema = client.get("/openapi.json").json()
        operation = schema["paths"]["/api/v1/news/{news_id}"]["get"]
        assert {p["name"] for p in operation["parameters"]} == {"news_id", "X-Demo-Actor-Id"}
        assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/NewsItem"}
        for status in ("401", "404", "422", "500", "503"):
            assert operation["responses"][status]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}
    with TestClient(create_app(settings.model_copy(update={"demo_mode": False}))) as client:
        assert_envelope(client.get(f"/api/v1/news/{item.news_id}", headers=HEADERS), 401, "http_401")


def test_uvicorn_cli_local_demo_and_disabled_mode(tmp_path):
    path = tmp_path / "runtime.sqlite"
    env = cli_environment(path)
    for args in (("app.storage.news_runtime", "--init"), ("app.demo.seed_news",), ("app.demo.seed_news",)):
        result = subprocess.run([sys.executable, "-m", *args], cwd=BACKEND, env=env,
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
    for synthetic in (True, False):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        log_path = tmp_path / f"uvicorn-{synthetic}.log"
        with log_path.open("w", encoding="utf-8") as output:
            process = subprocess.Popen([
                sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                "--port", str(port), "--workers", "1", "--no-access-log",
            ], cwd=BACKEND, env={**env, "SYNTHETIC_DEMO_MODE": str(synthetic).lower()},
                stdout=output, stderr=subprocess.STDOUT)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=2, trust_env=False) as client:
                deadline = time.monotonic() + 10
                while True:
                    assert process.poll() is None, "Uvicorn exited before health"
                    try:
                        assert client.get("/api/v1/health").status_code == 200
                        break
                    except httpx.TransportError:
                        assert time.monotonic() < deadline, "Uvicorn startup timeout"
                        time.sleep(0.05)
                assert client.get("/api/v1/ready").status_code == (200 if synthetic else 503)
                assert "/api/v1/news/{news_id}" in client.get("/openapi.json").json()["paths"]
                assert client.get("/api/v1/companies", headers=HEADERS).status_code == (200 if synthetic else 503)
                if not synthetic:
                    assert client.get("/api/v1/news?company_id=U_10101", headers=HEADERS).status_code == 503
                    continue
                for actor in ("demo_ceo", "demo_cfo"):
                    headers = {"X-Demo-Actor-Id": actor}
                    assert client.get("/api/v1/me", headers=headers).json()["role"] == actor[5:]
                    assert client.get("/api/v1/companies", headers=headers).json()["total"] == 3
                    for company in IDS:
                        first = client.get("/api/v1/news", params={"company_id": company, "limit": 5}, headers=headers).json()
                        pages = [first] + [client.get("/api/v1/news", params={
                            "company_id": company, "limit": 5, "offset": offset, "ranking_as_of": first["ranking_as_of"],
                        }, headers=headers).json() for offset in (5, 10)]
                        assert [len(p["items"]) for p in pages] == [5, 5, 2]
                        assert all(p["total"] == 12 and p["ranking_as_of"] == first["ranking_as_of"] for p in pages)
                        item = first["items"][0]["news"]
                        for _ in range(2):
                            assert client.get(f"/api/v1/news/{item['news_id']}", headers=headers).json() == item
                for url, status in (("/api/v1/news/missing", 404), ("/api/v1/news?company_id=U_OTHER", 403),
                                    ("/api/v1/news?company_id=U_10101&limit=0", 422)):
                    assert client.get(url, headers=HEADERS).status_code == status
                assert client.get("/api/v1/news/missing").status_code == 401
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        assert "Traceback" not in log_path.read_text(encoding="utf-8")
    path.unlink()
