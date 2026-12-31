"""NEWS-WHY-02: GET /news/{news_id}/ranking is exactly one GET /news row, read by key."""

from contextlib import closing
from datetime import timedelta
import sqlite3

import pytest

from app.contracts import RankedNews
from app.modules.errors import CatalogUnavailable
from app.modules.news import feed
from app.modules.news.ranking import rank_one
from support.news_fixtures import (
    BASE, news_repository, runtime_clock, runtime_path, synthetic_news,  # noqa: F401
)
from support.sqlite_fixtures import sqlite_profiles  # noqa: F401
from test_core import assert_envelope
from test_news_api import HEADER, news_api  # noqa: F401


def ranking(client, news_id, params=None, headers=HEADER):
    return client.get(f"/api/v1/news/{news_id}/ranking",
                      params={"company_id": "U_10101", **(params or {})}, headers=headers)


def forbid_reads(monkeypatch, repository):
    def forbidden(*args, **kwargs):
        pytest.fail("Request reached the news runtime or ranker")

    for name in ("snapshot", "snapshot_item"):
        monkeypatch.setattr(repository, name, forbidden)
    monkeypatch.setattr(feed, "rank_one", forbidden)


@pytest.mark.parametrize("actor", ["demo_ceo", "demo_cfo"])
def test_every_row_matches_the_feed_for_the_same_snapshot(news_api, runtime_clock, actor):
    client, _, repository, _ = news_api
    headers = {"X-Demo-Actor-Id": actor}
    repository.save_many([
        synthetic_news(1, title="Синтетический спорт", published_at=None),
        synthetic_news(2, title="Синтетическая розничная торговля"),
        synthetic_news(3, published_at=(BASE - timedelta(days=10)).isoformat()),
        synthetic_news(4, title="Синтетический спорт 4", published_at=(BASE + timedelta(days=1)).isoformat()),
    ])
    page = client.get("/api/v1/news", params={"company_id": "U_10101", "limit": 100}, headers=headers).json()
    snapshot = page["ranking_as_of"]
    # Later imports must not change the answer for an issued snapshot.
    runtime_clock["now"] += timedelta(hours=1)
    late = repository.save_many([
        synthetic_news(8, fetched_at=runtime_clock["now"].isoformat()),
        synthetic_news(9, title="Синтетическая розничная торговля 9"),  # backdated fetched_at
    ])
    assert len(page["items"]) == 4
    for row in page["items"]:
        response = ranking(client, row["news"]["news_id"], {"ranking_as_of": snapshot}, headers)
        assert response.status_code == 200
        assert response.json() == row
        RankedNews.model_validate(response.json())
    for item in late:
        assert_envelope(ranking(client, item.news_id, {"ranking_as_of": snapshot}, headers), 404, "http_404")
        assert ranking(client, item.news_id, headers=headers).status_code == 200


def test_reads_one_row_and_reuses_rank_one(news_api, monkeypatch):
    client, companies, repository, _ = news_api
    original = repository.save(synthetic_news())
    calls = []

    def observed(item, company, role, ranking_as_of):
        calls.append((item, company.company_id, role, ranking_as_of))
        return rank_one(item, company, role, ranking_as_of)

    monkeypatch.setattr(repository, "snapshot", lambda *args: pytest.fail("Full feed read"))
    monkeypatch.setattr(feed, "rank_news", lambda *args: pytest.fail("Full feed ranking"))
    monkeypatch.setattr(feed, "rank_one", observed)
    response = ranking(client, original.news_id)
    assert response.status_code == 200
    assert calls == [(original, "U_10101", "ceo", BASE)]
    assert response.json()["role"] == "ceo" and response.json()["company_id"] == "U_10101"
    assert companies.calls == [("U_10101",)]
    assert "first_seen_at" not in response.text


def test_issues_a_snapshot_like_the_feed(news_api, runtime_clock):
    client, _, repository, _ = news_api
    first = repository.save(synthetic_news(1))
    assert ranking(client, first.news_id).status_code == 200
    snapshot = BASE.isoformat()  # the frozen clock: the snapshot the call above issued
    # Imported at the same clock reading: it is after the issued snapshot, as for GET /news.
    late = repository.save(synthetic_news(2))
    assert_envelope(ranking(client, late.news_id, {"ranking_as_of": snapshot}), 404, "http_404")
    feed_page = client.get("/api/v1/news", params={"company_id": "U_10101", "ranking_as_of": snapshot},
                           headers=HEADER).json()
    assert [row["news"]["news_id"] for row in feed_page["items"]] == [first.news_id]


def test_unknown_or_not_yet_fetched_news_is_404(news_api):
    client, _, repository, _ = news_api
    assert_envelope(ranking(client, "news_missing"), 404, "http_404")
    future = repository.save(synthetic_news(fetched_at=(BASE + timedelta(days=1)).isoformat()))
    assert_envelope(ranking(client, future.news_id), 404, "http_404")


@pytest.mark.parametrize("actor", [None, "unknown", "ceo"])
def test_authentication_precedes_everything(news_api, monkeypatch, actor):
    client, companies, repository, _ = news_api
    forbid_reads(monkeypatch, repository)
    headers = {} if actor is None else {"X-Demo-Actor-Id": actor}
    assert_envelope(ranking(client, "news_x", headers=headers), 401, "http_401")
    assert companies.calls == []


def test_access_group_and_catalog_precede_runtime(news_api, monkeypatch):
    client, companies, repository, _ = news_api
    forbid_reads(monkeypatch, repository)
    assert_envelope(ranking(client, "news_x", {"company_id": "U_FORBIDDEN"}), 403, "company_access_denied")
    assert_envelope(ranking(client, "news_x", {"scope": "group"}), 409, "group_analysis_not_enabled")
    assert companies.calls == []
    companies.profiles = []
    assert_envelope(ranking(client, "news_x"), 404, "http_404")
    companies.error = CatalogUnavailable("secret SQL /private/catalog.sqlite")
    response = ranking(client, "news_x")
    assert_envelope(response, 503, "http_503")
    assert "secret" not in response.text


@pytest.mark.parametrize("query", [
    {}, {"company_id": "U_10101", "role": "cfo"}, {"company_id": "U_10101", "limit": 1},
    {"company_id": "U_10101", "offset": 0}, {"company_id": "U_10101", "scope": "bad"},
    {"company_id": "U_10101", "allowed_company_ids": "U_FORBIDDEN"},
    {"company_id": "U_10101", "ranking_as_of": "2026-10-20T00:00:00"},
    {"company_id": "U_10101", "ranking_as_of": "bad"},
    {"company_id": "U_10101", "ranking_as_of": "9999-12-31T00:00:00Z"},
])
def test_invalid_query_before_data(news_api, monkeypatch, query):
    client, companies, repository, _ = news_api
    forbid_reads(monkeypatch, repository)
    response = client.get("/api/v1/news/news_x/ranking", params=query, headers=HEADER)
    assert_envelope(response, 422, "validation_error")
    assert companies.calls == []


@pytest.mark.parametrize("kind", ["foreign", "version", "timestamp"])
def test_runtime_failures_are_safe_503(news_api, runtime_path, kind):
    client, _, repository, _ = news_api
    item = repository.save(synthetic_news())
    with closing(sqlite3.connect(runtime_path)) as connection:
        with connection:
            if kind == "foreign":
                connection.execute("DROP TABLE news_items")
            elif kind == "version":
                connection.execute("PRAGMA user_version=999")
            else:
                connection.execute("UPDATE runtime_news_state SET latest_snapshot_at='secret-marker'")
    response = ranking(client, item.news_id)
    assert_envelope(response, 503, "http_503")
    assert "secret-marker" not in response.text and str(runtime_path) not in response.text
    runtime_path.unlink()


def test_openapi_reuses_ranked_news(news_api):
    client, _, _, _ = news_api
    schema = client.get("/openapi.json").json()
    operation = schema["paths"]["/api/v1/news/{news_id}/ranking"]["get"]
    parameters = {p["name"]: p for p in operation["parameters"]}
    assert {"news_id", "company_id", "scope", "ranking_as_of"} <= set(parameters)
    assert parameters["news_id"]["in"] == "path"
    assert parameters["company_id"]["required"] is True
    assert not {"role", "limit", "offset"} & set(parameters)
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/RankedNews",
    }
    for status in ("401", "403", "404", "409", "503"):
        assert status in operation["responses"]
