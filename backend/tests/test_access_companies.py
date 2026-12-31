"""Synthetic repositories only; no real catalog schema or private files needed."""

from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.api.dependencies import get_company_repository, get_current_actor
from app.config import Settings, load_settings
from app.contracts import ActorContext, CompanyPage, CompanyProfile
from app.main import create_app
from app.modules.access import ActorResolver
from app.modules.companies.service import CompanyService
from app.modules.errors import CatalogUnavailable, CompanyAccessDenied
from test_core import assert_envelope

ALLOWLIST = ["U_10101", "U_20202", "U_30303"]
HEADER = {"X-Demo-Actor-Id": "demo_ceo"}


@pytest.mark.parametrize("actor_id,role", [("demo_ceo", "ceo"), ("demo_cfo", "cfo")])
def test_demo_actor(actor_id, role):
    with TestClient(create_app(Settings(demo_mode=True))) as client:
        response = client.get("/api/v1/me", headers={"X-Demo-Actor-Id": actor_id})
    assert response.status_code == 200
    assert ActorContext.model_validate(response.json()).model_dump() == {
        "actor_id": actor_id, "role": role, "allowed_company_ids": ALLOWLIST, "demo": True,
    }


@pytest.mark.parametrize("demo_mode", [False, True])
@pytest.mark.parametrize("actor_id", [None, "unknown", "", "ceo", "demo_ceo ", "demo_ceo,demo_cfo"])
@pytest.mark.parametrize("path", ["/me", "/companies", "/companies/U_10101"])
def test_invalid_actor(demo_mode, actor_id, path):
    app = create_app(Settings(demo_mode=demo_mode))

    def forbidden_repository():
        pytest.fail("Unauthenticated request resolved a repository")

    app.dependency_overrides[get_company_repository] = forbidden_repository
    with TestClient(app) as client:
        headers = {} if actor_id is None else {"X-Demo-Actor-Id": actor_id}
        assert_envelope(client.get("/api/v1" + path, headers=headers), 401, "http_401")


@pytest.mark.parametrize("actor_id", ["demo_ceo", "demo_cfo"])
def test_demo_header_cannot_authorize_when_disabled(actor_id):
    with TestClient(create_app(Settings())) as client:
        for path in ("/me", "/companies", "/companies/U_10101"):
            assert_envelope(client.get("/api/v1" + path, headers={
                "X-Demo-Actor-Id": actor_id,
            }), 401, "http_401")


def test_actor_profiles_are_isolated():
    resolver = ActorResolver(demo_mode=True)
    actor = resolver.resolve("demo_ceo")
    actor.role = "cfo"
    actor.allowed_company_ids.append("U_SECRET")
    assert resolver.resolve("demo_ceo").role == "ceo"
    assert resolver.resolve("demo_cfo").allowed_company_ids == ALLOWLIST
    assert resolver.resolve("demo_ceo").allowed_company_ids == ALLOWLIST


def test_client_cannot_supply_role_or_permissions():
    with TestClient(create_app(Settings(demo_mode=True))) as client:
        result = client.get("/api/v1/me", headers=HEADER, params={
            "actor_id": "demo_cfo", "role": "cfo", "allowed_company_ids": "U_SECRET",
        })
        assert result.json()["role"] == "ceo"
        assert result.json()["allowed_company_ids"] == ALLOWLIST
        body_attempt = client.request("GET", "/api/v1/me", headers=HEADER, json={
            "actor_id": "demo_cfo", "role": "cfo", "allowed_company_ids": ["U_SECRET"],
        })
        assert body_attempt.json() == result.json()
        denied = client.get("/api/v1/companies/U_SECRET", headers=HEADER, params={
            "actor_id": "demo_cfo", "role": "ceo", "allowed_company_ids": "U_SECRET",
        })
        assert_envelope(denied, 403, "company_access_denied")


class SyntheticRepository:
    def __init__(self, profiles):
        self.profiles = profiles
        self.calls = []

    def get_by_ids(self, company_ids):
        self.calls.append(company_ids)
        # Reverse order on purpose: service owns deterministic pagination.
        return [p for p in reversed(self.profiles) if p.company_id in company_ids]


@pytest.fixture
def company_api(contract_json):
    full = contract_json("company-full")
    partial = contract_json("company-partial")
    profiles = [
        CompanyProfile.model_validate({**full, "company_id": "U_DEMO_A", "revenue_amount": "1.25", "is_large_business": True}),
        CompanyProfile.model_validate({**full, "company_id": "U_DEMO_B", "is_large_business": False}),
        CompanyProfile.model_validate({**partial, "company_id": "U_DEMO_C", "is_large_business": None}),
        CompanyProfile.model_validate({**full, "company_id": "U_DEMO_D", "is_large_business": True}),
        CompanyProfile.model_validate({**full, "company_id": "U_SECRET", "is_large_business": True}),
    ]
    actor = ActorContext(actor_id="synthetic", role="ceo", demo=True,
                         allowed_company_ids=["U_DEMO_D", "U_DEMO_C", "U_DEMO_B", "U_DEMO_A", "U_MISSING"])
    repo = SyntheticRepository(profiles)
    app = create_app(Settings(demo_mode=True))
    app.dependency_overrides[get_current_actor] = lambda: actor.model_copy(deep=True)
    app.dependency_overrides[get_company_repository] = lambda: repo
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, repo, actor, app


def test_list_filters_access_and_precomputed_business_flag(company_api):
    client, repo, actor, _ = company_api
    response = client.get("/api/v1/companies")
    assert response.status_code == 200
    page = CompanyPage.model_validate(response.json())
    assert [p.company_id for p in page.items] == ["U_DEMO_A", "U_DEMO_D"]
    assert (page.total, page.limit, page.offset) == (2, 20, 0)
    assert repo.calls == [tuple(sorted(actor.allowed_company_ids))]
    # Tiny revenue with agreed true flag qualifies; huge false/unknown does not.
    assert response.json()["items"][0]["revenue_amount"] == "1.25"


@pytest.mark.parametrize("large_only,total,expected", [
    (True, 2, "U_DEMO_D"), (False, 4, "U_DEMO_B"),
])
def test_pagination_after_filters(company_api, large_only, total, expected):
    client, _, _, _ = company_api
    response = client.get("/api/v1/companies", params={
        "large_only": str(large_only).lower(), "limit": 1, "offset": 1,
    })
    assert response.status_code == 200
    page = CompanyPage.model_validate(response.json())
    assert [p.company_id for p in page.items] == [expected]
    assert (page.total, page.limit, page.offset) == (total, 1, 1)
    assert client.get("/api/v1/companies", params={"offset": 100}).json() == {
        "items": [], "total": 2, "limit": 20, "offset": 100,
    }


@pytest.mark.parametrize("params", [
    {"limit": 0}, {"limit": 101}, {"limit": "bad"}, {"offset": -1},
    {"offset": "1.5"}, {"large_only": "bad"}, {"role": "cfo"},
    {"allowed_company_ids": "U_SECRET"}, {"actor_id": "demo_cfo"},
])
def test_invalid_queries(company_api, params):
    client, repo, _, _ = company_api
    response = client.get("/api/v1/companies", params=params)
    assert_envelope(response, 422, "validation_error")
    assert not repo.calls


@pytest.mark.parametrize("company_id", ["U_DEMO_A", "U_DEMO_C", "U_DEMO_D"])
def test_profile_wire_types_and_partial_profile(company_api, company_id):
    client, repo, _, _ = company_api
    response = client.get("/api/v1/companies/" + company_id)
    assert response.status_code == 200
    profile = CompanyProfile.model_validate(response.json())
    assert profile == next(p for p in repo.profiles if p.company_id == company_id)
    assert repo.calls == [(company_id,)]
    assert response.json() == profile.model_dump(mode="json")
    assert isinstance(response.json()["company_id"], str)
    if company_id == "U_DEMO_A":
        assert response.json()["revenue_amount"] == "1.25"
        assert isinstance(response.json()["okved_code"], str)
    elif company_id == "U_DEMO_C":
        assert profile.data_quality.profile_complete is False
        assert profile.data_quality.warnings
        assert None in profile.product_flags.model_dump().values()
    else:
        assert response.json()["revenue_amount"] == "123456789012345678901234567890.123456789"
        assert response.json()["okved_code"] == "01.11"


def test_domain_error_request_ids_are_unique(company_api):
    client, _, _, _ = company_api
    ids = []
    for _ in range(3):
        response = client.get("/api/v1/companies/U_SECRET", headers={"X-Request-ID": "untrusted"})
        payload = assert_envelope(response, 403, "company_access_denied")
        assert payload["error"]["message"] == "Нет доступа к указанной компании"
        assert payload["error"]["details"] is None
        ids.append(payload["request_id"])
    assert len(set(ids)) == 3


def test_access_is_checked_before_repository_resolution(company_api):
    client, repo, actor, app = company_api

    def forbidden_repository():
        pytest.fail("Access denied must happen before repository resolution")

    app.dependency_overrides[get_company_repository] = forbidden_repository
    assert_envelope(client.get("/api/v1/companies/U_SECRET"), 403, "company_access_denied")
    assert not repo.calls
    # Application callers also get the same check without any HTTP dependency.
    with pytest.raises(CompanyAccessDenied):
        CompanyService(repo).get(actor, "U_SECRET")
    assert not repo.calls


def test_missing_authorized_record_is_404(company_api):
    client, repo, _, _ = company_api
    assert_envelope(client.get("/api/v1/companies/U_MISSING"), 404, "http_404")
    assert repo.calls == [("U_MISSING",)]


def test_empty_allowed_list(company_api):
    client, repo, _, app = company_api
    app.dependency_overrides[get_current_actor] = lambda: ActorContext(
        actor_id="empty", role="cfo", allowed_company_ids=[], demo=True,
    )
    assert client.get("/api/v1/companies").json() == {
        "items": [], "total": 0, "limit": 20, "offset": 0,
    }
    assert repo.calls == [()]


@pytest.mark.parametrize("duplicate", [False, True])
def test_repository_contract_violation_fails_closed(company_api, duplicate):
    client, repo, _, _ = company_api
    profile = repo.profiles[0 if duplicate else -1]
    repo.get_by_ids = lambda ids: [profile, profile] if duplicate else [profile]
    assert_envelope(client.get("/api/v1/companies"), 503, "http_503")


def test_catalog_failure_is_safe(company_api, caplog):
    client, repo, _, _ = company_api

    def fail(ids):
        raise CatalogUnavailable("SELECT * FROM companies /private/catalog.sqlite secret-marker")

    repo.get_by_ids = fail
    for path in ("/companies", "/companies/U_DEMO_A"):
        response = client.get("/api/v1" + path)
        assert_envelope(response, 503, "http_503")
        for text in ("SELECT", "/private", "secret-marker"):
            assert text not in response.text
            assert text not in caplog.text


@pytest.mark.parametrize("file_kind", ["unset", "missing", "corrupt", "incompatible"])
def test_unverified_catalog_never_creates_files_or_claims_readiness(tmp_path, file_kind):
    path = tmp_path / "private" / "catalog.sqlite"
    if file_kind in {"corrupt", "incompatible"}:
        path.parent.mkdir()
        if file_kind == "corrupt":
            path.write_bytes(b"synthetic invalid SQLite")
        else:
            # Test-only DDL: deliberately not a production catalog schema.
            with sqlite3.connect(path) as connection:
                connection.execute("CREATE TABLE unrelated (id TEXT)")
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    settings = Settings(demo_mode=True, catalog_db_path=None if file_kind == "unset" else path)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/me", headers=HEADER).status_code == 200
        for endpoint in ("/ready", "/companies", "/companies/U_10101"):
            assert_envelope(client.get("/api/v1" + endpoint, headers=HEADER), 503, "http_503")
        assert_envelope(client.get("/api/v1/companies/U_SECRET", headers=HEADER), 403, "company_access_denied")
    after = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert before == after
    if file_kind in {"unset", "missing"}:
        assert not path.parent.exists()


def test_synthetic_repository_is_not_full_service_readiness(company_api):
    client, _, _, _ = company_api
    assert client.get("/api/v1/companies").status_code == 200
    assert_envelope(client.get("/api/v1/ready"), 503, "http_503")


def test_settings_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.delenv("CATALOG_DB_PATH", raising=False)
    assert load_settings().demo_mode is False
    assert load_settings().catalog_db_path is None
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("CATALOG_DB_PATH", str(tmp_path / "catalog.sqlite"))
    assert load_settings().demo_mode is True
    assert load_settings().catalog_db_path == tmp_path / "catalog.sqlite"
    assert not list(tmp_path.iterdir())
    monkeypatch.setenv("DEMO_MODE", "false")
    assert load_settings().demo_mode is False
    monkeypatch.setenv("DEMO_MODE", "invalid")
    with pytest.raises(ValidationError):
        load_settings()


def test_catalog_path_must_be_absolute():
    with pytest.raises(ValidationError):
        Settings(catalog_db_path=Path("catalog.sqlite"))


def test_openapi_uses_existing_dtos_and_error_envelope():
    with TestClient(create_app(Settings())) as client:
        schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    assert set(paths) == {"/api/v1/" + path for path in (
        "health", "ready", "me", "capabilities", "companies", "companies/{company_id}", "news", "news/import", "news/{news_id}", "news/{news_id}/ranking",
        "companies/{company_id}/graph",
        "analyses", "analyses/{analysis_id}", "analyses/{analysis_id}/trace",
        "analyses/{analysis_id}/questions", "analyses/{analysis_id}/questions/{question_id}",
        "bank/evidence/{evidence_id}",
    )}
    models = schema["components"]["schemas"]
    for path, model in (("/me", "ActorContext"), ("/companies/{company_id}", "CompanyProfile")):
        assert paths["/api/v1" + path]["get"]["responses"]["200"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/" + model,
        }
    operation = paths["/api/v1/companies"]["get"]
    params = {p["name"]: p for p in operation["parameters"]}
    assert params["limit"]["schema"]["default"] == 20
    assert params["limit"]["schema"]["maximum"] == 100
    assert params["offset"]["schema"]["minimum"] == 0
    assert params["large_only"]["schema"]["default"] is True
    assert params["X-Demo-Actor-Id"]["in"] == "header"
    assert "HTTPValidationError" not in models
    assert models["CompanyProfile"]["properties"]["revenue_amount"]["anyOf"][0]["type"] == "string"
    for path, statuses in (("/me", ["401"]), ("/companies", ["401", "422", "503"]),
                           ("/companies/{company_id}", ["401", "403", "404", "503"]), ("/ready", ["503"])):
        for status in statuses:
            assert paths["/api/v1" + path]["get"]["responses"][status]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/ErrorResponse",
            }
