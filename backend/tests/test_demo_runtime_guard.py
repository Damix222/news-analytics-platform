"""No real content is used: 'foreign' means an invented non-demo article."""

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3
from threading import Event

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.demo.seed_news import demo_news, seed_news
from app.demo.news import validate_demo_set
from app.main import create_app
from app.storage.news_runtime import NewsRuntimeRepository, RuntimeUnavailable, initialize_runtime
from test_core import assert_envelope
from test_demo_integration import database_contents, demo_settings  # noqa: F401

HEADERS = {"X-Demo-Actor-Id": "demo_ceo"}
PRIVATE = "invented-foreign-content-must-not-appear"


def foreign_news():
    return demo_news(datetime.now(timezone.utc))[0].model_copy(update={
        "news_id": "foreign", "title": PRIVATE, "body_text": PRIVATE,
        "source_url": "https://example.org/foreign", "source_name": "Invented foreign source",
        "content_fingerprint": "foreign",
    })


@pytest.mark.parametrize("kind", ["empty", "foreign", "partial", "mixed", "modified", "future_foreign"])
@pytest.mark.parametrize("actor", ["demo_ceo", "demo_cfo"])
def test_http_refuses_unverified_runtime_without_seed(demo_settings, kind, actor, caplog):
    repository = NewsRuntimeRepository(demo_settings.runtime_db_path)
    items = demo_news(datetime.now(timezone.utc))
    if kind in ("mixed", "modified", "future_foreign"):
        repository.save_many(items)
    if kind == "partial":
        repository.save(items[0])
    elif kind in ("foreign", "mixed", "future_foreign"):
        item = foreign_news()
        if kind == "future_foreign":
            item.fetched_at += timedelta(days=1)
        repository.save(item)
    elif kind == "modified":
        with closing(sqlite3.connect(demo_settings.runtime_db_path)) as connection, connection:
            changed = items[0].model_copy(update={"summary": PRIVATE})
            connection.execute("UPDATE news_items SET item_json=? WHERE news_id=?",
                               (changed.model_dump_json(), changed.news_id))
    before = database_contents(demo_settings.runtime_db_path)
    with TestClient(create_app(demo_settings)) as client:
        for path in ("/api/v1/news?company_id=U_10101", f"/api/v1/news/{items[0].news_id}",
                     "/api/v1/news/foreign", "/api/v1/news/missing"):
            response = client.get(path, headers={"X-Demo-Actor-Id": actor})
            assert_envelope(response, 503, "http_503")
            assert PRIVATE not in response.text + caplog.text
            assert str(demo_settings.runtime_db_path) not in response.text + caplog.text
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/ready").status_code == 503
    assert database_contents(demo_settings.runtime_db_path) == before
    demo_settings.runtime_db_path.unlink()


def test_seed_enables_previously_rejected_app_without_restart(demo_settings):
    app = create_app(demo_settings)
    with TestClient(app, headers=HEADERS) as client:
        assert_envelope(client.get("/api/v1/news?company_id=U_10101"), 503, "http_503")
        items = seed_news(demo_settings)
        before = database_contents(demo_settings.runtime_db_path)
        detail = client.get(f"/api/v1/news/{items[0].news_id}")
        assert detail.status_code == 200 and detail.json() == items[0].model_dump(mode="json")
        assert database_contents(demo_settings.runtime_db_path) == before
        page = client.get("/api/v1/news?company_id=U_10101&limit=5")
        assert page.status_code == 200 and page.json()["total"] == 12
        assert len(page.json()["items"]) == 5
        assert_envelope(client.get("/api/v1/news/missing"), 404, "http_404")
        assert seed_news(demo_settings) == items


@pytest.mark.parametrize("change", ["foreign_insert", "delete", "replace_file"])
def test_each_read_revalidates_after_success(demo_settings, change):
    items = seed_news(demo_settings)
    repository = NewsRuntimeRepository(demo_settings.runtime_db_path)
    with TestClient(create_app(demo_settings), headers=HEADERS) as client:
        first = client.get("/api/v1/news?company_id=U_10101&limit=5").json()
        assert client.get(f"/api/v1/news/{items[0].news_id}").status_code == 200
        if change == "foreign_insert":
            repository.save(foreign_news())
        elif change == "delete":
            with closing(sqlite3.connect(demo_settings.runtime_db_path)) as connection, connection:
                connection.execute("DELETE FROM news_items WHERE news_id=?", (items[-1].news_id,))
        else:
            replacement = demo_settings.runtime_db_path.with_name("replacement.sqlite")
            initialize_runtime(replacement)
            NewsRuntimeRepository(replacement).save(foreign_news())
            replacement.replace(demo_settings.runtime_db_path)
        before = database_contents(demo_settings.runtime_db_path)
        for path in ("/api/v1/news?company_id=U_10101", f"/api/v1/news/{items[0].news_id}",
                     "/api/v1/news/foreign"):
            assert_envelope(client.get(path), 503, "http_503")
        # A foreign insert later than an issued snapshot must still reject it.
        assert_envelope(client.get("/api/v1/news", params={
            "company_id": "U_10101", "ranking_as_of": first["ranking_as_of"],
        }), 503, "http_503")
        assert database_contents(demo_settings.runtime_db_path) == before


def test_guard_preserves_access_validation_and_default_mode(demo_settings):
    item = NewsRuntimeRepository(demo_settings.runtime_db_path).save(foreign_news())
    with TestClient(create_app(demo_settings)) as client:
        for headers in ({}, {"X-Demo-Actor-Id": "invalid"}):
            assert_envelope(client.get("/api/v1/news/foreign", headers=headers), 401, "http_401")
        assert_envelope(client.get("/api/v1/news?company_id=U_OTHER", headers=HEADERS),
                        403, "company_access_denied")
        assert_envelope(client.get("/api/v1/news?company_id=U_10101&limit=0", headers=HEADERS),
                        422, "validation_error")
    settings = Settings(demo_mode=True, runtime_db_path=demo_settings.runtime_db_path)
    with TestClient(create_app(settings), headers=HEADERS) as client:
        assert client.get("/api/v1/news/foreign").json() == item.model_dump(mode="json")


@pytest.mark.parametrize("operation", ["detail", "snapshot"])
def test_validation_and_read_share_lock_with_concurrent_writer(demo_settings, operation):
    items = seed_news(demo_settings)
    checked, release, writer_started = Event(), Event(), Event()

    def validate(existing):
        validate_demo_set(existing)
        checked.set()
        assert release.wait(10)

    guarded = NewsRuntimeRepository(demo_settings.runtime_db_path, validate_read=validate)

    def write():
        writer_started.set()
        return NewsRuntimeRepository(demo_settings.runtime_db_path).save(foreign_news())

    with ThreadPoolExecutor(max_workers=2) as executor:
        read = executor.submit(guarded.get_by_id, items[0].news_id) if operation == "detail" else executor.submit(guarded.snapshot)
        assert checked.wait(10)
        writer = executor.submit(write)
        try:
            assert writer_started.wait(10)
            assert not writer.done()
        finally:
            release.set()
        result = read.result(timeout=10)
        if operation == "detail":
            assert result == items[0]
        else:
            assert len(result[1]) == 12
        assert writer.result(timeout=10).news_id == "foreign"
    with pytest.raises(RuntimeUnavailable):
        guarded.get_by_id(items[0].news_id)
    demo_settings.runtime_db_path.unlink()
