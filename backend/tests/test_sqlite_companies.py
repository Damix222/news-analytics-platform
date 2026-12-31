"""FastAPI -> real access/service -> test repository -> synthetic SQLite -> DTO.

This is not evidence that the three demo profiles exist in the private catalog.
"""

from contextlib import closing
from hashlib import sha256
import sqlite3

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.api.dependencies import get_company_repository, get_current_actor
from app.config import Settings, load_settings
from app.contracts import ActorContext, CompanyPage, CompanyProfile
from app.main import create_app
from app.modules.companies.repository import CompanyRepository, UnavailableCompanyRepository
from app.modules.errors import CatalogUnavailable
from support.sqlite_company_repository import SqliteTestCompanyRepository
from support.sqlite_fixtures import (
    DEMO_IDS, EXACT_REVENUE, sqlite_catalog, sqlite_profiles,  # noqa: F401
)
from test_core import assert_envelope

HEADER = {"X-Demo-Actor-Id": "demo_ceo"}


@pytest.fixture
def sqlite_connections(sqlite_catalog, monkeypatch):
    """Observe actual connection closure, including worker-thread HTTP failures."""
    opened = []
    real_connect = sqlite3.connect

    class ObservedConnection(sqlite3.Connection):
        closed = False

        def close(self):
            super().close()
            self.closed = True

    def connect(*args, **kwargs):
        connection = real_connect(*args, **kwargs, factory=ObservedConnection)
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    yield opened
    assert all(connection.closed for connection in opened)


@pytest.fixture
def sqlite_api(sqlite_catalog, sqlite_connections):
    repository = SqliteTestCompanyRepository(sqlite_catalog)
    app = create_app(Settings(demo_mode=True, catalog_db_path=sqlite_catalog))
    app.dependency_overrides[get_company_repository] = lambda: repository
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, repository, app, sqlite_connections


@pytest.mark.parametrize("actor_id,role", [("demo_ceo", "ceo"), ("demo_cfo", "cfo")])
def test_demo_actors_read_all_three_sqlite_profiles(sqlite_api, sqlite_profiles, actor_id, role):
    client, _, _, opened = sqlite_api
    headers = {"X-Demo-Actor-Id": actor_id}
    me = client.get("/api/v1/me", headers=headers)
    assert me.status_code == 200
    assert ActorContext.model_validate(me.json()).model_dump() == {
        "actor_id": actor_id, "role": role,
        "allowed_company_ids": list(DEMO_IDS), "demo": True,
    }
    assert not opened
    for company_id in DEMO_IDS:
        response = client.get(f"/api/v1/companies/{company_id}", headers=headers)
        assert response.status_code == 200
        expected = next(p for p in sqlite_profiles if p.company_id == company_id)
        assert response.json() == expected.model_dump(mode="json")
        assert CompanyProfile.model_validate(response.json()) == expected
    page = client.get("/api/v1/companies?large_only=false", headers=headers)
    assert page.status_code == 200
    assert [p["company_id"] for p in page.json()["items"]] == list(DEMO_IDS)
    assert page.json()["total"] == 3
    assert len(opened) == 4
    assert all(c.closed for c in opened)


@pytest.mark.parametrize("actor_id", [None, "unknown"])
@pytest.mark.parametrize("endpoint", ["/me", "/companies", "/companies/U_10101"])
def test_missing_or_unknown_actor_never_opens_sqlite(sqlite_api, actor_id, endpoint):
    client, _, _, opened = sqlite_api
    headers = {} if actor_id is None else {"X-Demo-Actor-Id": actor_id}
    assert_envelope(client.get("/api/v1" + endpoint, headers=headers), 401, "http_401")
    assert not opened


@pytest.mark.parametrize("actor_id", ["demo_ceo", "demo_cfo"])
def test_disabled_demo_rejects_headers_with_sqlite_injected(sqlite_api, actor_id):
    _, repository, _, opened = sqlite_api
    app = create_app(Settings(demo_mode=False, catalog_db_path=repository.path))
    app.dependency_overrides[get_company_repository] = lambda: repository
    with TestClient(app) as client:
        for endpoint in ("/me", "/companies", "/companies/U_10101"):
            assert_envelope(client.get("/api/v1" + endpoint, headers={
                "X-Demo-Actor-Id": actor_id,
            }), 401, "http_401")
    assert not opened


def test_access_and_query_permissions_checked_before_sqlite(sqlite_api):
    client, _, _, opened = sqlite_api
    params = {"role": "cfo", "actor_id": "demo_cfo", "allowed_company_ids": "U_TEST_OUTSIDE"}
    me = client.get("/api/v1/me", headers=HEADER, params=params)
    assert me.status_code == 200
    assert me.json()["role"] == "ceo"
    assert me.json()["allowed_company_ids"] == list(DEMO_IDS)
    denied = client.get("/api/v1/companies/U_TEST_OUTSIDE", headers=HEADER, params=params)
    assert_envelope(denied, 403, "company_access_denied")
    assert_envelope(client.get("/api/v1/companies", headers=HEADER, params=params),
                    422, "validation_error")
    assert not opened


def test_default_filters_do_not_infer_large_business_from_revenue(sqlite_api):
    client, _, _, _ = sqlite_api
    response = client.get("/api/v1/companies", headers=HEADER)
    assert response.status_code == 200
    page = CompanyPage.model_validate(response.json())
    assert (page.total, page.limit, page.offset) == (1, 20, 0)
    assert [p.company_id for p in page.items] == ["U_10101"]
    assert response.json()["items"][0]["revenue_amount"] == "1.25"
    # Explicit false has huge revenue; explicit null never passes large_only.
    response = client.get("/api/v1/companies?large_only=false&limit=100", headers=HEADER)
    assert response.status_code == 200
    assert (response.json()["total"], response.json()["limit"], response.json()["offset"]) == (3, 100, 0)
    assert [p["is_large_business"] for p in response.json()["items"]] == [True, False, None]


@pytest.mark.parametrize("large_only,total,expected", [
    ("true", 2, "U_TEST_SECOND_LARGE"), ("false", 4, "U_20202"),
])
def test_sort_total_and_pagination_follow_filtering(sqlite_api, large_only, total, expected):
    client, _, app, _ = sqlite_api
    # Extra synthetic actor is confined to this test; demo allowlist is unchanged.
    actor = ActorContext(actor_id="test_pagination", role="ceo", demo=True,
                         allowed_company_ids=["U_TEST_SECOND_LARGE", "U_30303", "U_20202",
                                              "U_10101", "U_TEST_MISSING"])
    app.dependency_overrides[get_current_actor] = lambda: actor
    for _ in range(2):
        response = client.get("/api/v1/companies", params={
            "large_only": large_only, "limit": 1, "offset": 1,
        })
        assert response.status_code == 200
        assert response.json() == {
            "items": [client.get(f"/api/v1/companies/{expected}").json()],
            "total": total, "limit": 1, "offset": 1,
        }
    response = client.get("/api/v1/companies", params={"large_only": large_only, "offset": 100})
    assert response.json() == {"items": [], "total": total, "limit": 20, "offset": 100}


@pytest.mark.parametrize("params", [
    {"limit": "0"}, {"limit": "101"}, {"limit": "bad"}, {"offset": "-1"},
    {"offset": "1.5"}, {"large_only": "bad"}, {"role": "cfo"},
    {"allowed_company_ids": "U_TEST_OUTSIDE"},
])
def test_invalid_queries_do_not_read_sqlite(sqlite_api, params):
    client, _, _, opened = sqlite_api
    assert_envelope(client.get("/api/v1/companies", headers=HEADER, params=params),
                    422, "validation_error")
    assert not opened


def test_decimal_strings_nulls_product_flags_and_quality(sqlite_api):
    client, _, _, _ = sqlite_api
    response = client.get("/api/v1/companies/U_20202", headers=HEADER)
    assert response.status_code == 200
    profile = response.json()
    assert profile["revenue_amount"] == EXACT_REVENUE
    assert profile["company_id"] == "U_20202"
    assert profile["okved_code"] == "00.01"
    for key in ("group_id", "client_type", "city", "region", "employee_fns_band",
                "employee_spark_band", "fts_flag", "fts_country_name"):
        assert profile[key] is None
    assert profile["product_flags"] == {
        "rko": True, "gar": False, "loa": None, "lea": False,
        "dep": None, "zpp": True, "factoring": None,
    }
    assert profile["data_quality"] == {
        "profile_complete": False, "warnings": ["Синтетический профиль только для тестов"],
    }
    unknown = client.get("/api/v1/companies/U_30303", headers=HEADER).json()
    assert unknown["revenue_amount"] is None
    assert unknown["is_large_business"] is None


def test_missing_authorized_profile_is_404(sqlite_catalog):
    with closing(sqlite3.connect(sqlite_catalog)) as connection:
        with connection:
            connection.execute("DELETE FROM test_company_profiles WHERE company_id=?", ("U_30303",))
    app = create_app(Settings(demo_mode=True))
    app.dependency_overrides[get_company_repository] = lambda: SqliteTestCompanyRepository(sqlite_catalog)
    with TestClient(app) as client:
        assert_envelope(client.get("/api/v1/companies/U_30303", headers=HEADER), 404, "http_404")
        page = client.get("/api/v1/companies?large_only=false", headers=HEADER)
        assert page.json()["total"] == 2


def test_repository_protocol_duplicates_missing_and_bound_parameters(sqlite_catalog, sqlite_connections):
    repository: CompanyRepository = SqliteTestCompanyRepository(sqlite_catalog)
    result = repository.get_by_ids(("U_20202", "U_10101", "U_20202", "U_TEST_MISSING"))
    assert {p.company_id for p in result} == {"U_10101", "U_20202"}
    assert len(result) == 2
    assert next(p for p in result if p.company_id == "U_20202").is_large_business is False
    assert repository.get_by_ids(("U_30303",))[0].is_large_business is None
    assert repository.get_by_ids(("U_10101') OR 1=1 --",)) == []
    assert repository.get_by_ids(("U_TEST_MISSING",)) == []
    assert all(c.closed for c in sqlite_connections)


def test_empty_ids_do_not_open_or_create_storage(tmp_path, monkeypatch):
    def forbidden_connect(*args, **kwargs):
        pytest.fail("Empty IDs opened SQLite")

    monkeypatch.setattr(sqlite3, "connect", forbidden_connect)
    path = tmp_path / "missing.sqlite"
    assert SqliteTestCompanyRepository(path).get_by_ids(()) == []
    assert not path.exists()


@pytest.mark.parametrize("kind", ["missing", "corrupt", "incompatible", "json", "dto", "id_mismatch"])
def test_sqlite_failures_are_safe_503_without_mutation(sqlite_catalog, sqlite_connections, kind, caplog):
    path = sqlite_catalog
    if kind == "missing":
        path.unlink()
    elif kind == "corrupt":
        path.write_bytes(b"synthetic invalid SQLite secret-marker")
    else:
        with closing(sqlite3.connect(path)) as connection:
            with connection:
                if kind == "incompatible":
                    connection.execute("DROP TABLE test_company_profiles")
                    connection.execute("CREATE TABLE unrelated (id TEXT)")
                else:
                    payload = {"json": "not JSON secret-marker", "dto": '{"private":"secret-marker"}',
                               "id_mismatch": '{"company_id":"U_TEST_OUTSIDE"}'}[kind]
                    if kind == "id_mismatch":
                        # Valid DTO, deliberately wrong identity for the selected row.
                        data = connection.execute(
                            "SELECT profile_json FROM test_company_profiles WHERE company_id=?", ("U_10101",)
                        ).fetchone()[0]
                        payload = CompanyProfile.model_validate_json(data).model_copy(
                            update={"company_id": "U_TEST_OUTSIDE"},
                        ).model_dump_json()
                    connection.execute("UPDATE test_company_profiles SET profile_json=? WHERE company_id=?",
                                       (payload, "U_10101"))
    before = {p.name: p.read_bytes() for p in path.parent.iterdir() if p.is_file()}
    repository = SqliteTestCompanyRepository(path)
    with pytest.raises(CatalogUnavailable):
        repository.get_by_ids(("U_10101",))
    app = create_app(Settings(demo_mode=True))
    app.dependency_overrides[get_company_repository] = lambda: repository
    with TestClient(app, raise_server_exceptions=False) as client:
        for endpoint in ("/companies", "/companies/U_10101"):
            response = client.get("/api/v1" + endpoint, headers=HEADER)
            payload = assert_envelope(response, 503, "http_503")
            assert payload["error"]["details"] is None
            for private in (str(path), str(path.parent), "SELECT", "test_company_profiles",
                            "secret-marker", "sqlite3", "ValidationError"):
                assert private not in response.text
                assert private not in caplog.text
        assert client.get("/api/v1/health").status_code == 200
        assert_envelope(client.get("/api/v1/ready"), 503, "http_503")
    assert all(c.closed for c in sqlite_connections)
    assert {p.name: p.read_bytes() for p in path.parent.iterdir() if p.is_file()} == before
    if path.exists():
        path.unlink()  # Includes error paths on Windows.


def test_http_reads_preserve_hash_and_release_windows_handles(sqlite_api, sqlite_catalog):
    client, _, _, opened = sqlite_api
    before = sha256(sqlite_catalog.read_bytes()).digest()
    for endpoint in ("/companies", "/companies?large_only=false", "/companies/U_20202"):
        assert client.get("/api/v1" + endpoint, headers=HEADER).status_code == 200
    assert sha256(sqlite_catalog.read_bytes()).digest() == before
    assert all(c.closed for c in opened)
    assert list(sqlite_catalog.parent.iterdir()) == [sqlite_catalog]
    sqlite_catalog.unlink()


def test_production_default_and_readiness_do_not_use_synthetic_catalog(sqlite_api, sqlite_catalog):
    client, _, _, _ = sqlite_api
    assert client.get("/api/v1/companies", headers=HEADER).status_code == 200
    assert_envelope(client.get("/api/v1/ready"), 503, "http_503")
    app = create_app(Settings(demo_mode=True, catalog_db_path=sqlite_catalog))
    assert isinstance(app.state.company_repository, UnavailableCompanyRepository)
    with TestClient(app) as production:
        assert_envelope(production.get("/api/v1/companies", headers=HEADER), 503, "http_503")
        assert_envelope(production.get("/api/v1/ready"), 503, "http_503")
        assert production.get("/api/v1/health").status_code == 200
        schema = client.get("/openapi.json")
        assert schema.status_code == 200
        assert schema.json() == production.get("/openapi.json").json()


def test_catalog_configuration_uses_existing_absolute_path_setting(sqlite_catalog, monkeypatch):
    monkeypatch.delenv("CATALOG_DB_PATH", raising=False)
    assert load_settings().catalog_db_path is None
    for path in (sqlite_catalog, sqlite_catalog.parent / "missing.sqlite"):
        monkeypatch.setenv("CATALOG_DB_PATH", str(path))
        assert load_settings().catalog_db_path == path
    monkeypatch.setenv("CATALOG_DB_PATH", "relative.sqlite")
    with pytest.raises(ValidationError):
        load_settings()
