"""FE-QA-TEXTS: GET /capabilities exposes only the analysis mode from Settings."""

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.contracts import Capabilities
from app.main import create_app
from test_core import assert_envelope

HEADER = {"X-Demo-Actor-Id": "demo_ceo"}
SECRETS = ("sk-test-capabilities-secret", "llm.example.invalid", "model-capabilities-test")


@pytest.fixture(autouse=True)
def llm_env(monkeypatch):
    # Even with provider settings present, none of them may reach the response.
    monkeypatch.setenv("LLM_API_KEY", SECRETS[0])
    monkeypatch.setenv("LLM_BASE_URL", f"https://{SECRETS[1]}/v1")
    monkeypatch.setenv("LLM_MODEL_ID", SECRETS[2])


@pytest.mark.parametrize("mode", ["disabled", "mock", "live"])
@pytest.mark.parametrize("actor_id", ["demo_ceo", "demo_cfo"])
def test_capabilities_reports_server_mode_only(mode, actor_id):
    with TestClient(create_app(Settings(demo_mode=True, analysis_execution_mode=mode))) as client:
        response = client.get("/api/v1/capabilities", headers={"X-Demo-Actor-Id": actor_id})
    assert response.status_code == 200
    assert response.json() == {"analysis_execution_mode": mode}
    assert Capabilities.model_validate(response.json()).analysis_execution_mode == mode
    for secret in SECRETS:
        assert secret not in response.text


@pytest.mark.parametrize("demo_mode", [False, True])
@pytest.mark.parametrize("actor_id", [None, "unknown", "", "demo_ceo "])
def test_capabilities_requires_actor_like_me(demo_mode, actor_id):
    headers = {} if actor_id is None else {"X-Demo-Actor-Id": actor_id}
    with TestClient(create_app(Settings(demo_mode=demo_mode, analysis_execution_mode="mock"))) as client:
        response = client.get("/api/v1/capabilities", headers=headers)
        me = client.get("/api/v1/me", headers=headers)
    assert response.status_code == me.status_code == 401
    assert_envelope(response, 401, "http_401")
    assert "mock" not in response.text


def test_capabilities_ignores_client_hints():
    with TestClient(create_app(Settings(demo_mode=True, analysis_execution_mode="disabled"))) as client:
        response = client.get("/api/v1/capabilities", headers=HEADER,
                              params={"analysis_execution_mode": "live"})
    assert response.json() == {"analysis_execution_mode": "disabled"}


def test_capabilities_dto_forbids_extra_fields():
    assert set(Capabilities.model_fields) == {"analysis_execution_mode"}
    with pytest.raises(ValueError):
        Capabilities.model_validate({"analysis_execution_mode": "mock", "llm_model_id": "x"})
    with pytest.raises(ValueError):
        Capabilities.model_validate({"analysis_execution_mode": "replay"})


def test_capabilities_openapi():
    with TestClient(create_app(Settings())) as client:
        operation = client.get("/openapi.json").json()["paths"]["/api/v1/capabilities"]["get"]
    content = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert content == {"$ref": "#/components/schemas/Capabilities"}
    assert operation["responses"]["401"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse",
    }
