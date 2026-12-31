"""HTTP import through the real importer/SSRF policy and SQLite, invented HTML only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from functools import partial
from http.client import IncompleteRead
import sqlite3
from threading import Barrier, Lock

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.contracts import NewsItem, NewsPage
from app.demo.news import demo_news
from app.main import create_app
from app.modules.news import url_import
from app.modules.news.http_client import fetch_public
from app.storage import news_runtime
from support.catalog_fixtures import catalog_path, checksum  # noqa: F401
from support.news_fixtures import BASE, runtime_clock, runtime_path  # noqa: F401
from test_core import assert_envelope

URL = "/api/v1/news/import"
ARTICLE = "https://www.cbr.ru/press/synthetic-http-01"
HEADER = {"X-Demo-Actor-Id": "demo_ceo"}
HTML = ("<html><title>Синтетический тест: ключевая ставка</title>"
        f'<meta property="article:published_time" content="{(BASE - timedelta(days=1)).isoformat()}">'
        "<article>Учебная заметка о ставках и кредитовании. Это вымышленный текст.</article></html>").encode()


class FakeResponse:
    def __init__(self, status=200, headers=None, body=HTML):
        self.status, self.headers, self.body = status, headers or {"Content-Type": "text/html"}, body

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, size):
        chunk, self.body = self.body[:size], self.body[size:]
        return chunk


class FakeSite:
    def __init__(self):
        self.calls = []
        self.lock = Lock()
        self.addresses = ["8.8.8.8"]
        self.reply = lambda target: FakeResponse()
        self.barrier = None

    def resolve(self, *args, **kwargs):
        return [(2, 1, 6, "", (address, 443)) for address in self.addresses]

    def connection(self, host, ip, timeout):
        site = self

        class Connection:
            sock = None

            def request(self, method, target, headers):
                self.target = target
                with site.lock:
                    site.calls.append((host, ip, target))

            def getresponse(self):
                if site.barrier:
                    site.barrier.wait(timeout=15)
                return site.reply(self.target)

            def close(self):
                pass

        return Connection()

    def fetch(self, url, hosts):
        # Only DNS answers and sockets are fake. All validation, pin selection,
        # redirect handling, response limits and HTML extraction remain real.
        return fetch_public(url, hosts, resolver=self.resolve, connection_factory=self.connection)


@pytest.fixture
def site(monkeypatch):
    site = FakeSite()
    monkeypatch.setattr(url_import, "import_url", partial(url_import.import_url, fetcher=site.fetch))
    monkeypatch.setattr(url_import, "utc_now", lambda: (BASE - timedelta(hours=1)).isoformat())
    return site


@pytest.fixture
def import_api(runtime_path, catalog_path, site):
    app = create_app(Settings(demo_mode=True, runtime_db_path=runtime_path,
                              catalog_db_path=catalog_path,
                              catalog_expected_sha256=checksum(catalog_path)))
    assert not app.dependency_overrides
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, app


def post(client, url=ARTICLE, headers=HEADER):
    return client.post(URL, json={"url": url}, headers=headers)


def test_import_detail_feed_duplicate_immutable_and_catalog_untouched(import_api, site, catalog_path):
    client, app = import_api
    before = catalog_path.read_bytes()
    imported = post(client)
    assert imported.status_code == 201
    item = NewsItem.model_validate(imported.json())
    assert item.source_url == ARTICLE and item.body_text
    assert client.get(f"/api/v1/news/{item.news_id}", headers=HEADER).json() == imported.json()
    for actor, score in (("demo_ceo", 5), ("demo_cfo", 7)):
        page = client.get("/api/v1/news", params={"company_id": "U_10101"},
                          headers={"X-Demo-Actor-Id": actor})
        assert page.status_code == 200
        ranked = NewsPage.model_validate(page.json()).items[0]
        assert ranked.news == item and ranked.rank_score == score
        assert sum(reason.points for reason in ranked.relevance_reasons) == score
    # A new source revision of the same URL must return the original object.
    site.reply = lambda target: FakeResponse(body=HTML.replace("Учебная".encode(), "Изменённая".encode()))
    repeated = post(client)
    assert repeated.status_code == 200 and repeated.json() == imported.json()
    assert app.state.news_repository.snapshot()[1] == [item]
    assert app.state.news_repository.path != catalog_path
    assert catalog_path.read_bytes() == before
    # New alias URL with identical extracted text is also a duplicate.
    site.reply = lambda target: FakeResponse()
    mirrored = post(client, ARTICLE + "-mirror")
    assert mirrored.status_code == 200 and mirrored.json() == imported.json()


def test_concurrent_http_imports_one_201_and_same_saved_winner(import_api, site):
    client, app = import_api
    count = 8
    site.barrier = Barrier(count)
    # The same URL arrives with distinct article revisions at the same time.
    revision_lock = Lock()
    revision = 0

    def reply(target):
        nonlocal revision
        with revision_lock:
            revision += 1
            body = HTML.replace(b"</article>", f" {revision}</article>".encode())
        return FakeResponse(body=body)

    site.reply = reply
    with ThreadPoolExecutor(max_workers=count) as pool:
        responses = list(pool.map(lambda _: post(client), range(count)))
    assert sorted(response.status_code for response in responses) == [200] * 7 + [201]
    assert all(response.json() == responses[0].json() for response in responses)
    assert app.state.news_repository.snapshot()[1] == [NewsItem.model_validate(responses[0].json())]


@pytest.mark.parametrize("actor", [None, "unknown", "demo_ceo "])
@pytest.mark.parametrize("payload", [{"url": ARTICLE}, {"url": "broken"}, {}])
def test_actor_required_before_import_and_runtime(import_api, site, monkeypatch, actor, payload):
    client, app = import_api
    monkeypatch.setattr(app.state.news_repository, "check_available",
                        lambda: pytest.fail("Unauthenticated runtime access"))
    headers = {} if actor is None else {"X-Demo-Actor-Id": actor}
    assert_envelope(client.post(URL, json=payload, headers=headers), 401, "http_401")
    assert not site.calls


@pytest.mark.parametrize("payload", [{}, {"url": ""}, {"url": "not a URL"},
    {"url": "https://www.cbr.ru:bad/"}, {"url": "file:///etc/passwd"},
    {"url": 123}, {"url": ARTICLE, "extra": True}])
def test_invalid_url_422_without_rows(import_api, site, payload):
    client, app = import_api
    assert_envelope(client.post(URL, json=payload, headers=HEADER), 422, "validation_error")
    assert not site.calls and app.state.news_repository.snapshot()[1] == []


@pytest.mark.parametrize("url", ["http://www.cbr.ru/press/", "https://example.org/article",
    "https://localhost/", "https://127.0.0.1/", "https://[::1]/", "https://169.254.169.254/",
    "https://user:secret@www.cbr.ru/", "https://www.cbr.ru:444/", "https://www.cbr.ru.evil.example/"])
def test_forbidden_destinations_403_before_connection(import_api, site, url):
    client, app = import_api
    assert_envelope(post(client, url), 403, "http_403")
    assert not site.calls and app.state.news_repository.snapshot()[1] == []


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fd00::1", "::ffff:127.0.0.1"])
def test_private_dns_answer_403_even_after_public_answer(import_api, site, ip):
    client, app = import_api
    site.addresses.append(ip)
    assert_envelope(post(client), 403, "http_403")
    assert not site.calls and app.state.news_repository.snapshot()[1] == []


@pytest.mark.parametrize("destination", ["https://127.0.0.1/", "https://evil.example/", "http://www.cbr.ru/"])
def test_unsafe_redirect_403_without_second_connection(import_api, site, destination):
    client, app = import_api
    site.reply = lambda target: FakeResponse(302, {"Location": destination})
    assert_envelope(post(client), 403, "http_403")
    assert len(site.calls) == 1 and app.state.news_repository.snapshot()[1] == []


def test_redirect_dns_rebinding_403(import_api, site):
    client, app = import_api

    def reply(target):
        site.addresses = ["127.0.0.1"]
        return FakeResponse(302, {"Location": "/press/redirected"})

    site.reply = reply
    assert_envelope(post(client), 403, "http_403")
    assert len(site.calls) == 1 and app.state.news_repository.snapshot()[1] == []


def test_safe_redirect_uses_final_identity(import_api, site):
    client, _ = import_api
    site.reply = lambda target: (FakeResponse(302, {"Location": "/press/final"})
                                if target != "/press/final" else FakeResponse())
    response = post(client)
    assert response.status_code == 201 and response.json()["source_url"] == "https://www.cbr.ru/press/final"
    assert post(client, "https://www.cbr.ru/press/final").status_code == 200


@pytest.mark.parametrize("kind", ["http403", "http500", "timeout", "protocol", "empty", "encoding",
    "mime", "size", "truncated", "redirect_loop", "dns"])
def test_external_failure_502_no_fake_news_or_sensitive_errors(import_api, site, kind, caplog):
    client, app = import_api

    def reply(target):
        if kind == "timeout":
            raise TimeoutError("secret-marker upstream timeout")
        if kind == "protocol":
            raise IncompleteRead(b"secret-marker")
        return {
            "http403": lambda: FakeResponse(403),
            "http500": lambda: FakeResponse(500),
            "empty": lambda: FakeResponse(body=b"<title>secret-marker</title>"),
            "encoding": lambda: FakeResponse(body=b"\xff"),
            "mime": lambda: FakeResponse(headers={"Content-Type": "application/pdf"}),
            "size": lambda: FakeResponse(headers={"Content-Type": "text/html", "Content-Length": str(6 * 1024 * 1024)}),
            "truncated": lambda: FakeResponse(headers={"Content-Type": "text/html", "Content-Length": "99999"}),
            "redirect_loop": lambda: FakeResponse(302, {"Location": ARTICLE}),
        }[kind]()

    site.reply = reply
    if kind == "dns":
        site.addresses = []
    response = post(client)
    assert_envelope(response, 502, "http_502")
    assert "secret-marker" not in response.text + caplog.text
    assert app.state.news_repository.snapshot()[1] == []


@pytest.mark.parametrize("kind", ["missing", "corrupt", "locked", "unowned"])
def test_runtime_unavailable_503_before_source(import_api, site, runtime_path, monkeypatch, kind):
    client, app = import_api
    if kind == "locked":
        with closing(sqlite3.connect(runtime_path)) as blocker:
            monkeypatch.setattr(news_runtime, "BUSY_TIMEOUT_MS", 20)
            blocker.execute("BEGIN IMMEDIATE")
            try:
                assert_envelope(post(client), 503, "http_503")
            finally:
                blocker.rollback()
    else:
        if kind == "missing":
            runtime_path.unlink()
        elif kind == "corrupt":
            runtime_path.write_bytes(b"secret-marker corrupt database")
        else:
            app.state.runtime_owned = False
        assert_envelope(post(client), 503, "http_503")
    assert not site.calls


def test_runtime_lost_during_download_503_without_news(import_api, site):
    client, app = import_api

    def reply(target):
        app.state.runtime_owned = False
        return FakeResponse()

    site.reply = reply
    assert_envelope(post(client), 503, "http_503")
    app.state.runtime_owned = True
    assert app.state.news_repository.snapshot()[1] == []


def test_ambiguous_identity_503_rolls_back(import_api, site):
    client, app = import_api
    first = post(client).json()
    site.reply = lambda target: FakeResponse(body=HTML.replace(b"</article>", b" changed</article>"))
    second = post(client, ARTICLE + "-second").json()
    # URL identifies the first row, content fingerprint identifies the second.
    assert_envelope(post(client), 503, "http_503")
    rows = app.state.news_repository.snapshot()[1]
    assert {row.news_id for row in rows} == {first["news_id"], second["news_id"]}
    assert app.state.news_repository.get_by_id(first["news_id"]).model_dump(mode="json") == first


def test_protected_synthetic_demo_refuses_import_before_network(runtime_path, site):
    original = demo_news(BASE)
    news_runtime.NewsRuntimeRepository(runtime_path).save_many(original)
    app = create_app(Settings(demo_mode=True, synthetic_demo_mode=True, runtime_db_path=runtime_path))
    with TestClient(app) as client:
        assert_envelope(post(client), 403, "http_403")
        assert not site.calls
        assert {n.news_id for n in app.state.news_repository.snapshot()[1]} == {n.news_id for n in original}


def test_openapi_import_uses_existing_contracts_and_real_statuses(import_api):
    client, _ = import_api
    schema = client.get("/openapi.json").json()
    operation = schema["paths"][URL]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/NewsImportRequest"}
    for status in ("200", "201"):
        assert operation["responses"][status]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/NewsItem"}
    for status in ("401", "403", "422", "502", "503"):
        assert operation["responses"][status]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}
    assert "/api/v1/news/refresh" not in schema["paths"]
    assert "/api/v1/jobs/{job_id}" not in schema["paths"]
