"""FastAPI + real ranker + temporary runtime + synthetic CompanyRepository."""

from contextlib import closing
from datetime import timedelta, timezone
import sqlite3

from fastapi.testclient import TestClient
import pytest

from app.api.dependencies import get_company_repository
from app.config import Settings
from app.contracts import NewsPage
from app.main import create_app
from app.modules.companies.repository import UnavailableCompanyRepository
from app.modules.errors import CatalogUnavailable
from app.modules.news import feed
from app.modules.news.ranking import rank_news
from app.storage.news_runtime import NewsRuntimeRepository
from support.news_fixtures import (
    BASE, news_repository, runtime_clock, runtime_path, synthetic_news,  # noqa: F401
)
from support.sqlite_fixtures import sqlite_profiles  # noqa: F401
from test_core import assert_envelope

HEADER = {"X-Demo-Actor-Id": "demo_ceo"}


class SyntheticCompanyRepository:
    def __init__(self, profiles):
        self.profiles = profiles
        self.calls = []
        self.error = None

    def get_by_ids(self, ids):
        self.calls.append(ids)
        if self.error:
            raise self.error
        return [p for p in self.profiles if p.company_id in ids]


@pytest.fixture
def news_api(runtime_path, news_repository, runtime_clock, sqlite_profiles):
    for profile in sqlite_profiles:
        profile.product_flags.loa = True
        profile.okved_code = "47.71"
    companies = SyntheticCompanyRepository(sqlite_profiles)
    app = create_app(Settings(demo_mode=True, runtime_db_path=runtime_path))
    app.dependency_overrides[get_company_repository] = lambda: companies
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, companies, app.state.news_repository, app


@pytest.mark.parametrize("actor,role,score", [
    ("demo_ceo", "ceo", 5), ("demo_cfo", "cfo", 7),
])
def test_actor_role_real_ranker_and_exact_wire(news_api, actor, role, score):
    client, companies, repository, _ = news_api
    original = repository.save(synthetic_news())
    response = client.get("/api/v1/news", params={"company_id": "U_10101"},
                          headers={"X-Demo-Actor-Id": actor})
    assert response.status_code == 200
    page = NewsPage.model_validate(response.json())
    assert (page.total, page.limit, page.offset) == (1, 20, 0)
    assert page.ranking_version == "ranker_v1"
    assert page.ranking_as_of == BASE
    row = page.items[0]
    assert row.news == original
    assert row.rank_score == score == sum(r.points for r in row.relevance_reasons)
    assert row.role == role and row.company_id == "U_10101"
    features = {r.feature for r in row.relevance_reasons}
    assert ("role_priority" in features) == (role == "cfo")
    assert not features & {"counterparty_match", "region_match"}
    assert all(r.source_ref for r in row.relevance_reasons)
    assert companies.calls == [("U_10101",)]
    assert set(response.json()) == set(NewsPage.model_fields)
    assert "first_seen_at" not in response.text


@pytest.mark.parametrize("actor", [None, "unknown", "demo_ceo ", "ceo"])
@pytest.mark.parametrize("params", [{"company_id": "U_10101"}, {"limit": "bad"}])
def test_authentication_precedes_query_and_storage(news_api, monkeypatch, actor, params):
    client, companies, repository, _ = news_api

    def forbidden(*args):
        pytest.fail("Unauthenticated request reached runtime")

    monkeypatch.setattr(repository, "snapshot", forbidden)
    headers = {} if actor is None else {"X-Demo-Actor-Id": actor}
    assert_envelope(client.get("/api/v1/news", params=params, headers=headers), 401, "http_401")
    assert companies.calls == []


@pytest.mark.parametrize("scope", ["company", "group"])
def test_forbidden_company_precedes_profile_runtime_and_ranker(news_api, monkeypatch, scope):
    client, companies, repository, _ = news_api

    def forbidden(*args):
        pytest.fail("Forbidden company reached news read/ranker")

    monkeypatch.setattr(repository, "snapshot", forbidden)
    monkeypatch.setattr(feed, "rank_news", forbidden)
    response = client.get("/api/v1/news", params={
        "company_id": "U_FORBIDDEN", "scope": scope,
    }, headers=HEADER)
    assert_envelope(response, 403, "company_access_denied")
    assert companies.calls == []


def test_allowed_group_is_409_before_storage(news_api, monkeypatch):
    client, companies, repository, _ = news_api
    monkeypatch.setattr(repository, "snapshot", lambda *args: pytest.fail("Group read runtime"))
    assert_envelope(client.get("/api/v1/news", params={
        "company_id": "U_10101", "scope": "group",
    }, headers=HEADER), 409, "group_analysis_not_enabled")
    assert companies.calls == []


@pytest.mark.parametrize("missing", [True, False])
def test_missing_or_unavailable_catalog_precedes_runtime(news_api, monkeypatch, missing):
    client, companies, repository, _ = news_api
    companies.profiles = []
    if not missing:
        companies.error = CatalogUnavailable("secret SQL /private/catalog.sqlite")
    monkeypatch.setattr(repository, "snapshot", lambda *args: pytest.fail("No profile; runtime read"))
    response = client.get("/api/v1/news", params={"company_id": "U_10101"}, headers=HEADER)
    assert_envelope(response, 404 if missing else 503, "http_404" if missing else "http_503")
    assert "secret" not in response.text


@pytest.mark.parametrize("params", [
    {}, {"company_id": "U_10101", "limit": 0}, {"company_id": "U_10101", "limit": 101},
    {"company_id": "U_10101", "offset": -1}, {"company_id": "U_10101", "offset": "1.5"},
    {"company_id": "U_10101", "limit": "bad"}, {"company_id": "U_10101", "scope": "bad"},
    {"company_id": "U_10101", "role": "cfo"},
    {"company_id": "U_10101", "allowed_company_ids": "U_FORBIDDEN"},
    {"company_id": "U_10101", "ranking_as_of": "2026-10-20T00:00:00"},
    {"company_id": "U_10101", "ranking_as_of": "bad"},
    {"company_id": "U_10101", "ranking_as_of": "9999-12-31T00:00:00Z"},
    {"company_id": "U_10101", "ranking_as_of": "1792537200"},
])
def test_invalid_query_before_data(news_api, params, monkeypatch):
    client, companies, repository, _ = news_api
    monkeypatch.setattr(repository, "snapshot", lambda *args: pytest.fail("Invalid query read runtime"))
    assert_envelope(client.get("/api/v1/news", params=params, headers=HEADER), 422, "validation_error")
    assert companies.calls == []


def test_empty_feed_and_offset_beyond_total(news_api, runtime_clock):
    client, _, repository, _ = news_api
    params = {"company_id": "U_10101", "limit": 100, "offset": 1000}
    response = client.get("/api/v1/news", params=params, headers=HEADER)
    assert response.status_code == 200
    page = NewsPage.model_validate(response.json())
    assert (page.items, page.total, page.limit, page.offset) == ([], 0, 100, 1000)
    repository.save(synthetic_news())
    runtime_clock["now"] += timedelta(seconds=1)
    response = client.get("/api/v1/news", params=params, headers=HEADER)
    assert response.status_code == 200 and response.json()["items"] == []
    assert response.json()["total"] == 1


def test_sort_entire_set_then_page_and_late_import(news_api, runtime_clock):
    client, companies, repository, _ = news_api
    # Deliberately insert in reverse relevance/date order; equal dates exercise ID.
    rows = [
        synthetic_news(1, title="Синтетический спорт", published_at=None),
        synthetic_news(2, title="Синтетический спорт 2", published_at=(BASE + timedelta(days=1)).isoformat()),
        synthetic_news(3, title="Синтетическая розничная торговля"),
        synthetic_news(4, title="Синтетическая розничная торговля 4"),
        synthetic_news(5, published_at=(BASE - timedelta(days=10)).isoformat()),
        synthetic_news(6, fetched_at=(BASE + timedelta(days=1)).isoformat()),
        synthetic_news(7, title="Синтетический спорт 7", published_at=None,
                       fetched_at=(BASE - timedelta(hours=2)).isoformat()),
    ]
    repository.save_many(rows)
    params = {"company_id": "U_10101", "limit": 2}
    first = client.get("/api/v1/news", params=params, headers=HEADER)
    assert first.status_code == 200
    snapshot = first.json()["ranking_as_of"]
    expected = rank_news(rows, companies.get_by_ids(("U_10101",))[0], "ceo", BASE)
    assert first.json()["items"] == [r.model_dump(mode="json") for r in expected[:2]]
    assert first.json()["total"] == 6
    # Both a normal new import and a deliberately backdated fetched_at.
    runtime_clock["now"] += timedelta(hours=1)
    repository.save_many([
        synthetic_news(8, fetched_at=runtime_clock["now"].isoformat()),
        synthetic_news(9, title="Синтетическая розничная торговля 9"),
    ])
    all_items = []
    for offset in range(0, 6, 2):
        query = {**params, "offset": offset, "ranking_as_of": snapshot}
        page = client.get("/api/v1/news", params=query, headers=HEADER)
        repeat = client.get("/api/v1/news", params=query, headers=HEADER)
        assert page.json() == repeat.json()
        assert page.json()["ranking_as_of"] == snapshot
        assert page.json()["total"] == 6
        all_items.extend(page.json()["items"])
    assert all_items == [r.model_dump(mode="json") for r in expected]
    assert len({r["news"]["news_id"] for r in all_items}) == 6
    new = client.get("/api/v1/news", params={"company_id": "U_10101"}, headers=HEADER)
    assert new.json()["total"] == 8
    # Historical snapshot in a different timezone denotes exactly the same set.
    local = BASE.astimezone(timezone(timedelta(hours=3))).isoformat()
    response = client.get("/api/v1/news", params={
        "company_id": "U_10101", "ranking_as_of": local,
    }, headers=HEADER)
    assert response.json()["items"] == all_items


def test_existing_ranker_called_once_with_server_context(news_api, monkeypatch):
    client, _, repository, _ = news_api
    original = repository.save(synthetic_news())
    calls = []

    def observed(items, company, role, ranking_as_of):
        calls.append((items, company.company_id, role, ranking_as_of))
        return rank_news(items, company, role, ranking_as_of)

    monkeypatch.setattr(feed, "rank_news", observed)
    response = client.get("/api/v1/news", params={"company_id": "U_10101"}, headers=HEADER)
    assert response.status_code == 200
    assert calls == [([original], "U_10101", "ceo", BASE)]


@pytest.mark.parametrize("kind", [
    "missing", "corrupt", "foreign", "version", "json", "dto", "identity", "timestamp",
])
def test_runtime_failures_are_safe_503(news_api, runtime_path, kind, caplog):
    client, _, repository, _ = news_api
    repository.save(synthetic_news())
    if kind == "missing":
        runtime_path.unlink()
    elif kind == "corrupt":
        runtime_path.write_bytes(b"synthetic corrupt secret-marker")
    else:
        with closing(sqlite3.connect(runtime_path)) as connection:
            with connection:
                if kind == "foreign":
                    connection.execute("DROP TABLE news_items")
                elif kind == "version":
                    connection.execute("PRAGMA user_version=999")
                elif kind == "identity":
                    connection.execute("UPDATE news_items SET source_url='secret-marker'")
                elif kind == "timestamp":
                    connection.execute("UPDATE runtime_news_state SET latest_snapshot_at='secret-marker'")
                else:
                    connection.execute("UPDATE news_items SET item_json=?", (
                        "secret-marker" if kind == "json" else "{}",
                    ))
    response = client.get("/api/v1/news", params={"company_id": "U_10101"}, headers=HEADER)
    assert_envelope(response, 503, "http_503")
    for private in (str(runtime_path), "secret-marker", "SELECT", "news_items", "ValidationError"):
        assert private not in response.text
        assert private not in caplog.text
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/ready").status_code == 503
    if kind == "missing":
        assert not runtime_path.exists()
    else:
        runtime_path.unlink()


def test_unexpected_failure_is_safe_500(news_api, monkeypatch, caplog):
    client, _, repository, _ = news_api

    def explode(*args):
        raise RuntimeError("secret-marker SQL /private/runtime.sqlite")

    monkeypatch.setattr(repository, "snapshot", explode)
    response = client.get("/api/v1/news", params={"company_id": "U_10101"}, headers=HEADER)
    assert_envelope(response, 500, "internal_error")
    assert "secret-marker" not in response.text + caplog.text


@pytest.mark.parametrize("demo", [False, True])
def test_production_has_no_synthetic_company_fallback(runtime_path, demo):
    app = create_app(Settings(demo_mode=demo, runtime_db_path=runtime_path))
    assert isinstance(app.state.company_repository, UnavailableCompanyRepository)
    assert isinstance(app.state.news_repository, NewsRuntimeRepository)
    with TestClient(app) as client:
        response = client.get("/api/v1/news", params={"company_id": "U_10101"}, headers=HEADER)
        assert_envelope(response, 503 if demo else 401, "http_503" if demo else "http_401")
        assert client.get("/api/v1/ready").status_code == 503
        assert client.get("/api/v1/health").status_code == 200


def test_openapi_exposes_existing_query_and_response(news_api):
    client, _, _, _ = news_api
    schema = client.get("/openapi.json").json()
    operation = schema["paths"]["/api/v1/news"]["get"]
    parameters = {p["name"]: p for p in operation["parameters"]}
    assert parameters["company_id"]["in"] == "query"
    assert parameters["company_id"]["required"] is True
    assert parameters["limit"]["schema"]["default"] == 20
    assert parameters["limit"]["schema"]["maximum"] == 100
    assert parameters["scope"]["schema"]["default"] == "company"
    assert "role" not in parameters
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/NewsPage",
    }
    assert set(schema["components"]["schemas"]["NewsPage"]["properties"]) == set(NewsPage.model_fields)
    assert "post" in schema["paths"]["/api/v1/news/import"]
