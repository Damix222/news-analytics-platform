import os
from pathlib import Path
import re
import subprocess
import sys

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, field_validator
import pytest
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.main import create_app

SENSITIVE = "test-sensitive-marker-do-not-return"


def assert_envelope(response, status, code):
    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    payload = response.json()
    assert set(payload) == {"error", "request_id"}
    assert set(payload["error"]) == {"code", "message", "details"}
    assert payload["error"]["code"] == code
    assert isinstance(payload["error"]["message"], str)
    assert payload["error"]["message"]
    assert re.fullmatch(r"req_[0-9a-f]{32}", payload["request_id"])
    return payload


def test_health(client):
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_openapi(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert schema["openapi"].startswith("3.")
    assert schema["info"]["title"]
    assert set(schema["paths"]) == {
        "/api/v1/health", "/api/v1/ready", "/api/v1/me", "/api/v1/capabilities",
        "/api/v1/companies", "/api/v1/companies/{company_id}",
        "/api/v1/companies/{company_id}/graph",
        "/api/v1/news", "/api/v1/news/import", "/api/v1/news/{news_id}", "/api/v1/news/{news_id}/ranking",
        "/api/v1/analyses", "/api/v1/analyses/{analysis_id}", "/api/v1/analyses/{analysis_id}/trace",
        "/api/v1/analyses/{analysis_id}/questions", "/api/v1/analyses/{analysis_id}/questions/{question_id}",
        "/api/v1/bank/evidence/{evidence_id}",
    }
    operation = schema["paths"]["/api/v1/health"]["get"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/HealthResponse"
    }
    health_schema = schema["components"]["schemas"]["HealthResponse"]
    assert health_schema["properties"]["status"]["const"] == "ok"
    for status in ("422", "500", "default"):
        assert operation["responses"][status]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorResponse"
        }


@pytest.mark.parametrize("exception_class", [HTTPException, StarletteHTTPException])
def test_http_exception(application, client, exception_class):
    @application.get("/_test/http")
    async def fail():
        raise exception_class(status_code=403, detail={"secret": SENSITIVE})

    payload = assert_envelope(client.get("/_test/http"), 403, "http_403")
    assert payload["error"]["message"] == "Доступ запрещён"
    assert payload["error"]["details"] is None
    assert SENSITIVE not in str(payload)


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (401, {"WWW-Authenticate": "Bearer"}),
        (429, {"Retry-After": "10"}),
    ],
)
def test_http_protocol_headers(application, client, status, headers):
    @application.get("/_test/headers")
    async def fail():
        raise HTTPException(
            status_code=status,
            detail=SENSITIVE,
            headers={**headers, "Content-Length": "99999"},
        )

    response = client.get("/_test/headers")
    assert_envelope(response, status, f"http_{status}")
    for name, value in headers.items():
        assert response.headers[name] == value
    assert int(response.headers["content-length"]) == len(response.content)
    assert SENSITIVE not in response.text


def test_request_validation(application, client):
    @application.get("/_test/validation")
    async def validate(count: int):
        return {"count": count}

    response = client.get("/_test/validation", params={"count": SENSITIVE})
    payload = assert_envelope(response, 422, "validation_error")
    assert payload["error"]["details"] == [
        {"location": "query", "message": "Некорректные входные данные"}
    ]
    assert SENSITIVE not in response.text
    # Future parameterized routers must also publish the actual error DTO.
    schema = client.get("/openapi.json").json()
    assert schema["paths"]["/_test/validation"]["get"]["responses"]["422"][
        "content"
    ]["application/json"]["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}


class SensitiveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str

    @field_validator("value")
    @classmethod
    def reject_value(cls, value):
        raise ValueError(f"private validator context: {value}")


def test_validation_does_not_echo_custom_messages_or_extra_keys(application, client):
    @application.post("/_test/body")
    async def validate(payload: SensitiveInput):
        return payload

    response = client.post(
        "/_test/body", json={"value": SENSITIVE, SENSITIVE: "extra"}
    )
    payload = assert_envelope(response, 422, "validation_error")
    assert len(payload["error"]["details"]) == 2
    assert all(issue["location"] == "body" for issue in payload["error"]["details"])
    for forbidden in (SENSITIVE, "private validator", "ValueError", "ctx", "input"):
        assert forbidden not in response.text


def test_malformed_json(application, client):
    @application.post("/_test/json")
    async def validate(payload: SensitiveInput):
        return payload

    response = client.post(
        "/_test/json",
        content='{"value": "' + SENSITIVE,
        headers={"Content-Type": "application/json"},
    )
    payload = assert_envelope(response, 422, "validation_error")
    assert payload["error"]["details"]
    assert SENSITIVE not in response.text


def test_unknown_route(client):
    payload = assert_envelope(client.get("/api/v1/does-not-exist"), 404, "http_404")
    assert payload["error"]["details"] is None


def test_method_not_allowed(client):
    response = client.post("/api/v1/health")
    assert_envelope(response, 405, "http_405")
    assert "GET" in response.headers["allow"]


def test_request_ids_are_unique_and_not_trusted_from_client(client):
    responses = [
        client.get("/missing", headers={"X-Request-ID": "req_client_supplied"})
        for _ in range(3)
    ]
    ids = [assert_envelope(r, 404, "http_404")["request_id"] for r in responses]
    assert len(set(ids)) == 3
    assert "req_client_supplied" not in ids


def test_unexpected_exception_is_safe(application, client, caplog):
    @application.get("/_test/internal")
    async def fail():
        raise RuntimeError(f"{SENSITIVE} /private/runtime.sqlite")

    response = client.get("/_test/internal")
    payload = assert_envelope(response, 500, "internal_error")
    assert payload["error"] == {
        "code": "internal_error",
        "message": "Внутренняя ошибка сервера",
        "details": None,
    }
    for forbidden in (SENSITIVE, "/private", "RuntimeError", "Traceback"):
        assert forbidden not in response.text
        assert forbidden not in caplog.text
    assert payload["request_id"] in caplog.text


def test_explicit_http_500_is_safe(application, client):
    @application.get("/_test/http500")
    async def fail():
        raise HTTPException(status_code=500, detail=SENSITIVE)

    response = client.get("/_test/http500")
    assert_envelope(response, 500, "internal_error")
    assert SENSITIVE not in response.text


def test_production_app_has_no_test_or_unimplemented_routes(client):
    for path in ("/_test/internal",):
        assert_envelope(client.get(path), 404, "http_404")
    assert_envelope(client.get("/api/v1/analyses"), 405, "http_405")
    # GET /news/import remains a detail request for news_id="import".
    assert_envelope(client.get("/api/v1/news/import"), 401, "http_401")
    paths = client.get("/openapi.json").json()["paths"]
    assert "post" in paths["/api/v1/news/import"]
    assert_envelope(client.post("/api/v1/news/import"), 401, "http_401")
    assert "/api/v1/news/refresh" not in paths
    assert_envelope(client.post("/api/v1/news/refresh"), 405, "http_405")


def test_environment_configuration(monkeypatch):
    monkeypatch.setenv("ALFA_APP_NAME", "Backend test")
    # Debug cannot be accidentally enabled through an environment variable.
    monkeypatch.setenv("DEBUG", "true")
    configured = create_app()
    assert configured.openapi()["info"]["title"] == "Backend test"
    assert configured.debug is False


def test_no_external_dependencies_on_fresh_import(tmp_path):
    backend_dir = Path(__file__).resolve().parents[1]
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("LLM_", "ALFA_", "CATALOG_", "RUNTIME_", "DEMO_"))
    }
    code = """
import sys

def forbid_external(event, args):
    if event in {"sqlite3.connect", "socket.getaddrinfo"}:
        raise AssertionError("Unexpected external dependency: " + event)

    if event == "socket.connect":
        address = args[1]

        # Windows asyncio uses loopback sockets for its internal socketpair.
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return

        raise AssertionError("Unexpected external dependency: " + event)

sys.addaudithook(forbid_external)
sys.path.insert(0, sys.argv[1])
from fastapi.testclient import TestClient
from app.main import app

with TestClient(app) as client:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert client.get("/openapi.json").status_code == 200
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(backend_dir)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(tmp_path.iterdir()) == []
