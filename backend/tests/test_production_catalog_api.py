"""Production wiring/HTTP/ranker and Uvicorn, using synthetic CAT-01 catalogs."""

import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import httpx
import pytest

from app.config import Settings, load_settings
from app.contracts import CompanyProfile, NewsPage
from app.main import create_app
from app.modules.companies.sqlite_repository import SqliteCompanyRepository
from app.modules.news import feed
from app.modules.news.ranking import rank_news
from app.storage.news_runtime import NewsRuntimeRepository
from support.catalog_fixtures import (
    EXACT, IDS, catalog_path, checksum, company, make_catalog, mutate,  # noqa: F401
)
from support.news_fixtures import BASE, runtime_clock, runtime_path, synthetic_news  # noqa: F401
from test_core import assert_envelope

HEADER = {"X-Demo-Actor-Id": "demo_ceo"}
BACKEND = Path(__file__).resolve().parents[1]


def settings(path, runtime=None, **changes):
    return Settings(demo_mode=True, catalog_db_path=path,
                    catalog_expected_sha256=checksum(path), runtime_db_path=runtime, **changes)


@pytest.fixture
def catalog_api(catalog_path, runtime_path):
    app = create_app(settings(catalog_path, runtime_path))
    assert isinstance(app.state.company_repository, SqliteCompanyRepository)
    assert not app.dependency_overrides
    with TestClient(app) as client:
        yield client, app


@pytest.mark.parametrize("actor,role", [("demo_ceo", "ceo"), ("demo_cfo", "cfo")])
def test_actors_three_profiles_and_pagination(catalog_api, actor, role):
    client, _ = catalog_api
    headers = {"X-Demo-Actor-Id": actor}
    me = client.get("/api/v1/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["allowed_company_ids"] == list(IDS)
    assert me.json()["role"] == role
    for key in IDS:
        response = client.get(f"/api/v1/companies/{key}", headers=headers)
        assert response.status_code == 200
        assert CompanyProfile.model_validate(response.json()).company_id == key
    assert client.get("/api/v1/companies", headers=headers).json()["total"] == 1
    for offset, expected in ((0, IDS[0]), (1, IDS[1]), (2, IDS[2])):
        page = client.get("/api/v1/companies", params={
            "large_only": False, "limit": 1, "offset": offset,
        }, headers=headers).json()
        assert (page["total"], page["limit"], page["offset"]) == (3, 1, offset)
        assert [row["company_id"] for row in page["items"]] == [expected]
    assert client.get("/api/v1/companies/U_10101", headers=headers).json()["revenue_amount"] == EXACT


@pytest.mark.parametrize("actor,status", [(None, 401), ("unknown", 401), ("demo_ceo", 403), ("demo_cfo", 403)])
@pytest.mark.parametrize("endpoint", ["/companies/U_999999", "/news?company_id=U_999999"])
def test_access_precedes_all_catalog_io(catalog_api, monkeypatch, actor, status, endpoint):
    client, _ = catalog_api
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: pytest.fail("Denied request opened SQLite"))
    headers = {} if actor is None else {"X-Demo-Actor-Id": actor}
    assert_envelope(client.get("/api/v1" + endpoint, headers=headers), status,
                    "http_401" if status == 401 else "company_access_denied")


def test_excluded_authorized_is_404_unauthorized_is_403(tmp_path, monkeypatch):
    path = make_catalog(tmp_path, [
        company(IDS[0]), company(IDS[0], CITY="Другой город"), company(IDS[1]),
        company("U_999999"), company("U_999999", CITY="Другой город"),
    ])
    with TestClient(create_app(settings(path))) as client:
        assert_envelope(client.get(f"/api/v1/companies/{IDS[0]}", headers=HEADER), 404, "http_404")
        assert_envelope(client.get(f"/api/v1/companies/{IDS[2]}", headers=HEADER), 404, "http_404")
        assert_envelope(client.get(f"/api/v1/news?company_id={IDS[0]}", headers=HEADER), 404, "http_404")
        page = client.get("/api/v1/companies?large_only=false", headers=HEADER).json()
        assert page["total"] == 1 and page["items"][0]["company_id"] == IDS[1]
        assert client.get("/api/v1/companies", headers=HEADER).json()["total"] == 1
        monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: pytest.fail("Denied SQL"))
        assert_envelope(client.get("/api/v1/companies/U_999999", headers=HEADER), 403, "company_access_denied")


def test_news_uses_sqlite_profile_and_original_ranker(catalog_api, runtime_clock, monkeypatch, catalog_path):
    client, app = catalog_api
    assert app.state.news_repository.path != catalog_path
    saved = app.state.news_repository.save(synthetic_news())
    seen = []
    def observed(*args, **kwargs):
        seen.append((args, kwargs))
        return rank_news(*args, **kwargs)
    monkeypatch.setattr(feed, "rank_news", observed)
    scores = {}
    for key in IDS:
        for role in ("ceo", "cfo"):
            response = client.get("/api/v1/news", params={"company_id": key},
                                  headers={"X-Demo-Actor-Id": f"demo_{role}"})
            assert response.status_code == 200
            page = NewsPage.model_validate(response.json())
            row = page.items[0]
            assert row.news == saved
            scores[key, role] = row.rank_score
            assert row.ranking_version == "ranker_v1"
            assert row.rank_score == sum(reason.points for reason in row.relevance_reasons)
        assert scores[key, "cfo"] - scores[key, "ceo"] == 2
    assert scores[IDS[0], "cfo"] - scores[IDS[2], "cfo"] == 3
    assert len(seen) == 6
    profiles = [next(value for value in (*args, *kwargs.values()) if isinstance(value, CompanyProfile))
                for args, kwargs in seen]
    assert {p.display_name for p in profiles} == {f"Компания {key}" for key in IDS}
    assert client.get(f"/api/v1/news/{saved.news_id}", headers=HEADER).json() == saved.model_dump(mode="json")


@pytest.mark.parametrize("kind", ["missing", "checksum", "no_hash", "format", "value", "schema"])
def test_unverified_catalog_safe_503_health_still_200(catalog_path, kind, caplog):
    config = settings(catalog_path)
    if kind == "missing":
        catalog_path.unlink()
    elif kind in ("checksum", "no_hash", "format"):
        config = config.model_copy(update={"catalog_expected_sha256": {
            "checksum": "0" * 64, "no_hash": None, "format": "not-a-checksum",
        }[kind]})
    else:
        mutate(catalog_path, "UPDATE companies SET warnings_json='secret-broken'" if kind == "value"
               else "DROP TABLE catalog_meta")
        config = settings(catalog_path)
    with TestClient(create_app(config)) as client:
        response = client.get("/api/v1/companies", headers=HEADER)
        assert_envelope(response, 503, "http_503")
        assert str(catalog_path) not in response.text + caplog.text
        assert "secret-broken" not in response.text + caplog.text
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/ready").status_code == 503


def test_openapi_unchanged_readiness_and_corrupt_runtime(catalog_api, runtime_path):
    client, _ = catalog_api
    assert client.get("/api/v1/companies", headers=HEADER).status_code == 200
    assert client.get("/api/v1/ready").status_code == 200
    assert client.get("/openapi.json").json() == create_app(Settings()).openapi()
    runtime_path.write_bytes(b"invalid runtime")
    assert client.get("/api/v1/ready").status_code == 503
    assert client.get("/api/v1/news?company_id=U_10101", headers=HEADER).status_code == 503


def test_config_expected_checksum_from_environment(monkeypatch):
    monkeypatch.delenv("CATALOG_EXPECTED_SHA256", raising=False)
    assert load_settings().catalog_expected_sha256 is None
    monkeypatch.setenv("CATALOG_EXPECTED_SHA256", "a" * 64)
    assert load_settings().catalog_expected_sha256 == "a" * 64


@pytest.mark.parametrize("etl_version", ["0.4.0", "0.4.1"])
def test_verifier_cli_and_actual_uvicorn_smoke(catalog_path, runtime_path, tmp_path, etl_version):
    mutate(catalog_path, "UPDATE catalog_meta SET value=? WHERE key='etl_version'", (etl_version,))
    NewsRuntimeRepository(runtime_path).save(synthetic_news())
    env = {**os.environ, "DEMO_MODE": "true", "SYNTHETIC_DEMO_MODE": "false",
           "CATALOG_DB_PATH": str(catalog_path), "CATALOG_EXPECTED_SHA256": checksum(catalog_path),
           "RUNTIME_DB_PATH": str(runtime_path), "ANALYSIS_EXECUTION_MODE": "mock"}
    for expected, status in ((env["CATALOG_EXPECTED_SHA256"], 0), ("0" * 64, 1), ("bad", 1), ("", 1)):
        result = subprocess.run([sys.executable, "-m", "app.storage.verify_catalog"],
                                env={**env, "CATALOG_EXPECTED_SHA256": expected}, cwd=BACKEND,
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == status
        assert str(catalog_path) not in result.stdout + result.stderr
        if status == 0:
            assert f"schema_version=1 etl_version={etl_version} " in result.stdout
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    log = tmp_path / "uvicorn.log"
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen([
            sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
            "--port", str(port), "--workers", "1", "--no-access-log",
        ], env=env, cwd=BACKEND, stdout=output, stderr=subprocess.STDOUT)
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
                    time.sleep(0.05)
            assert client.get("/openapi.json").status_code == 200
            assert client.get("/api/v1/ready").status_code == 200
            assert client.get("/api/v1/me", headers=HEADER).status_code == 200
            for key in IDS:
                assert client.get(f"/api/v1/companies/{key}", headers=HEADER).status_code == 200
                for actor in ("demo_ceo", "demo_cfo"):
                    response = client.get("/api/v1/news", params={"company_id": key},
                                          headers={"X-Demo-Actor-Id": actor})
                    assert response.status_code == 200 and response.json()["total"] == 1
                    news_id = response.json()["items"][0]["news"]["news_id"]
                    headers = {"X-Demo-Actor-Id": actor}
                    accepted = client.post("/api/v1/analyses", headers=headers,
                                           json={"company_id": key, "news_id": news_id})
                    assert accepted.status_code == 202
                    analysis_id = accepted.json()["analysis_id"]
                    deadline = time.monotonic() + 8
                    while True:
                        state = client.get(f"/api/v1/analyses/{analysis_id}", headers=headers).json()
                        if state["status"] in ("completed", "failed"):
                            break
                        assert time.monotonic() < deadline
                        time.sleep(.02)
                    assert state["status"] == "completed" and state["llm_mode"] == "mock"
                    assert state["insight"]["company_id"] == key
                    trace = client.get(f"/api/v1/analyses/{analysis_id}/trace", headers=headers)
                    assert trace.status_code == 200 and len(trace.json()["items"]) == 2
            assert client.get("/api/v1/companies").status_code == 401
            assert client.get("/api/v1/companies/U_999999", headers=HEADER).status_code == 403
    finally:
        process.terminate()
        process.wait(timeout=10)
    assert str(catalog_path) not in log.read_text(encoding="utf-8")
    catalog_path.unlink()
    runtime_path.unlink()
