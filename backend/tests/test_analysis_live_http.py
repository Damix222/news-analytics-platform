"""Live HTTP lifecycle with fake provider and temporary runtime; no network."""
from threading import Event

from fastapi.testclient import TestClient
import pytest

from app.contracts import CreateAnalysis
from app.main import create_app
from app.modules.access.service import ActorResolver
from app.modules.ai import llm_provider, orchestrator
from app.modules.ai.errors import LLMProviderError
from app.storage.analysis_runtime import AnalysisRuntimeRepository
from test_analysis_api import analysis_settings, HEADERS, wait_terminal
from support.llm_answers import labelled


@pytest.fixture
def live_api(analysis_settings, monkeypatch):
    calls = []
    class FakeProvider:
        def complete(self, **kwargs):
            calls.append(kwargs)
            return labelled(why="Возможно изменение условий финансирования; масштаб эффекта не подтверждён.")
    monkeypatch.setattr(llm_provider, "build_provider_from_env", FakeProvider)
    settings = analysis_settings.model_copy(update={"analysis_execution_mode": "live"})
    app = create_app(settings)
    with TestClient(app, headers=HEADERS) as client:
        news = client.get("/api/v1/news", params={"company_id": "U_10101"}).json()["items"][0]["news"]
        yield client, app, {"company_id": "U_10101", "news_id": news["news_id"]}, calls


def test_live_http_persisted_and_restart(live_api):
    client, app, body, calls = live_api
    response = client.post("/api/v1/analyses", json=body)
    assert response.status_code == 202 and response.json()["status"] == "queued"
    assert response.json()["llm_mode"] == "live"
    aid = response.json()["analysis_id"]
    state = wait_terminal(client, aid)
    assert state.status == "completed", state.error
    assert state.llm_mode == state.insight.llm_mode == "live" and len(calls) == 1
    assert state.insight.bank_position.status == "not_found" and not state.insight.graph_highlights
    assert any(c.text.startswith("Возможно изменение") for c in state.insight.claims)
    trace = client.get(f"/api/v1/analyses/{aid}/trace").json()
    items = trace["items"]
    assert len(items) >= 7
    assert [t["step_index"] for t in items] == list(range(len(items)))
    assert len({t["trace_id"] for t in items}) == len(items)
    assert all(t["analysis_id"] == aid and t["finished_at"] >= t["started_at"] for t in items)
    assert any(t["tool_name"] == "llm_complete" and t["status"] == "succeeded" for t in items)
    for suffix in ("", "/trace"):
        assert client.get(f"/api/v1/analyses/{aid}{suffix}", headers={"X-Demo-Actor-Id": "demo_cfo"}).status_code == 404
    # New app after releasing the first lifespan's runtime lease.
    client.__exit__(None, None, None)
    with TestClient(create_app(app.state.settings), headers=HEADERS) as restarted:
        assert restarted.get(f"/api/v1/analyses/{aid}").json() == state.model_dump(mode="json")
        assert restarted.get(f"/api/v1/analyses/{aid}/trace").json() == trace


def test_live_running_trace_and_duplicate(live_api, monkeypatch):
    client, app, body, _ = live_api
    entered, release = Event(), Event()
    class BlockingProvider:
        def complete(self, **kwargs):
            entered.set()
            assert release.wait(10)
            return labelled(why="Изменение условий возможно, но его масштаб неизвестен.")
    monkeypatch.setattr(llm_provider, "build_provider_from_env", BlockingProvider)
    try:
        queued = client.post("/api/v1/analyses", json=body).json()
        assert entered.wait(3)
        aid = queued["analysis_id"]
        assert client.get(f"/api/v1/analyses/{aid}").json()["status"] == "running"
        items = client.get(f"/api/v1/analyses/{aid}/trace").json()["items"]
        step = next(t for t in items if t["tool_name"] == "llm_complete")
        assert step["status"] == "started" and step["finished_at"] is None
        assert client.post("/api/v1/analyses", json=body).status_code == 409
    finally:
        release.set()
    assert wait_terminal(client, aid).status == "completed"


@pytest.mark.parametrize("failure", ["provider", "unexpected", "key"])
def test_live_failure_without_fallback(live_api, monkeypatch, failure):
    client, app, body, calls = live_api
    class FailingProvider:
        def complete(self, **kwargs):
            raise (LLMProviderError if failure == "provider" else RuntimeError)("secret-prompt-marker")
    if failure == "key":
        def missing():
            raise ValueError("secret-prompt-marker")
        monkeypatch.setattr(llm_provider, "build_provider_from_env", missing)
    else:
        monkeypatch.setattr(llm_provider, "build_provider_from_env", FailingProvider)
    aid = client.post("/api/v1/analyses", json=body).json()["analysis_id"]
    state = wait_terminal(client, aid)
    assert state.status == "failed" and state.llm_mode == "live" and state.insight is None
    assert state.error.code == "llm_error" and not calls
    trace = client.get(f"/api/v1/analyses/{aid}/trace").json()
    assert all(t["status"] != "started" and t["finished_at"] for t in trace["items"])
    assert "secret-prompt-marker" not in str(trace) + str(state)


@pytest.mark.parametrize("ref", ["bank:fake", "payment:fake", "news:foreign", "company:OTHER:MAINOKVED_CODE", "company:U_10101:UNKNOWN"])
def test_live_rejects_unconfirmed_sources(live_api, monkeypatch, ref):
    client, app, body, _ = live_api
    original = orchestrator.run_analysis
    def tamper(*args, **kwargs):
        result = original(*args, **kwargs)
        insight = result.insight
        claim = next(c for c in insight.claims if c.kind == "ai_hypothesis")
        old = claim.source_refs[:]
        claim.source_refs = sorted(set([*old, ref]))
        for item in [insight.event_summary, insight.why_relevant, *insight.risks, *insight.opportunities, *insight.possible_actions]:
            if claim.claim_id in item.claim_ids:
                item.source_refs = sorted(set([*item.source_refs, ref]))
        return result
    monkeypatch.setattr(orchestrator, "run_analysis", tamper)
    aid = client.post("/api/v1/analyses", json=body).json()["analysis_id"]
    state = wait_terminal(client, aid)
    assert state.status == "failed" and state.insight is None
    assert state.error.code == "analysis_execution_failed"


def test_live_access_and_server_mode(live_api):
    client, _, body, calls = live_api
    assert client.post("/api/v1/analyses", json=body, headers={"X-Demo-Actor-Id": "invalid"}).status_code == 401
    assert client.post("/api/v1/analyses", json={**body, "company_id": "FORBIDDEN"}).status_code == 403
    assert client.post("/api/v1/analyses", json={**body, "llm_mode": "mock"}).status_code == 422
    assert not calls


@pytest.mark.parametrize("status", ["queued", "running", "verifying"])
def test_live_restart_interrupts_active(live_api, status):
    _, app, body, _ = live_api
    repo = AnalysisRuntimeRepository(app.state.settings.runtime_db_path)
    actor = ActorResolver(demo_mode=True).resolve("demo_ceo")
    queued = repo.create(actor, CreateAnalysis(**body), llm_mode="live")
    from app.contracts import AgentTrace
    from datetime import datetime, timezone
    trace = AgentTrace(trace_id="interrupted", analysis_id=queued.analysis_id, step_index=0,
                       phase="tool_call", tool_name="llm_complete", status="started", summary="LLM",
                       source_refs=[], started_at=datetime.now(timezone.utc), finished_at=None, error_code=None)
    if status != "queued":
        repo.record_live_trace(trace)
    if status == "verifying":
        repo.finish_step(trace)
        repo.begin_step(queued.analysis_id, verification=True)
    repo.recover()
    state = repo.get(queued.analysis_id, actor).state
    assert state.status == "failed" and state.error.code == "interrupted_by_restart"
    assert state.llm_mode == "live"
    traces = repo.traces(queued.analysis_id, actor)
    assert all(t.status != "started" for t in traces)
    if status != "queued":
        assert traces[-1].status == "failed"


@pytest.mark.parametrize("gateway", sorted(llm_provider.ALLOWED_GATEWAYS))
def test_runtime_provider_configuration(monkeypatch, tmp_path, gateway):
    file = tmp_path / ".env"
    file.write_text("LLM_BASE_URL=https://bad.invalid/v1\nLLM_API_KEY=file-key\nLLM_MODEL_ID=bad\n", encoding="utf-8")
    monkeypatch.setattr(llm_provider, "ENV_PATH", file)
    monkeypatch.setenv("LLM_BASE_URL", gateway)
    monkeypatch.setenv("LLM_MODEL_ID", llm_provider.DEFAULT_MODEL)
    monkeypatch.setenv("LLM_API_KEY", "environment-key")
    monkeypatch.setenv("LLM_MAX_RETRIES", "1")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "3")
    provider = llm_provider.build_provider_from_env()
    assert (provider.base_url, provider.api_key, provider.max_retries, provider.timeout_seconds) == (gateway, "environment-key", 1, 3)
    monkeypatch.setenv("LLM_API_KEY", "")
    with pytest.raises(ValueError):
        llm_provider.build_provider_from_env()


@pytest.mark.parametrize("name,value", [("LLM_BASE_URL", "https://evil.test/v1"), ("LLM_MODEL_ID", "bad"), ("LLM_TIMEOUT_SECONDS", "nan"), ("LLM_TIMEOUT_SECONDS", "inf"), ("LLM_MAX_RETRIES", "100000"), ("LLM_MAX_RETRIES", "0")])
def test_runtime_provider_rejects_bad_configuration(monkeypatch, tmp_path, name, value):
    monkeypatch.setattr(llm_provider, "ENV_PATH", tmp_path / "absent")
    monkeypatch.setenv("LLM_BASE_URL", sorted(llm_provider.ALLOWED_GATEWAYS)[0])
    monkeypatch.setenv("LLM_MODEL_ID", llm_provider.DEFAULT_MODEL)
    monkeypatch.setenv("LLM_API_KEY", "fake-key")
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        llm_provider.build_provider_from_env()


def test_live_http_without_key_fails_safely(analysis_settings, monkeypatch, tmp_path):
    monkeypatch.setattr(llm_provider, "ENV_PATH", tmp_path / "absent")
    monkeypatch.setenv("LLM_BASE_URL", sorted(llm_provider.ALLOWED_GATEWAYS)[0])
    monkeypatch.setenv("LLM_MODEL_ID", llm_provider.DEFAULT_MODEL)
    monkeypatch.setenv("LLM_API_KEY", "")
    app = create_app(analysis_settings.model_copy(update={"analysis_execution_mode": "live"}))
    with TestClient(app, headers=HEADERS) as client:
        news = client.get("/api/v1/news", params={"company_id": "U_10101"}).json()["items"][0]["news"]
        response = client.post("/api/v1/analyses", json={"company_id": "U_10101", "news_id": news["news_id"]})
        assert response.status_code == 202
        state = wait_terminal(client, response.json()["analysis_id"])
        assert state.status == "failed" and state.error.code == "llm_error" and state.insight is None


@pytest.mark.parametrize("answer,reason", [
    ("Для U_10101 возможны изменения, масштаб неизвестен.", "contains_digits"),
    ('{"hypothesis": "Непубличный синтетический ответ"}', "structured_response"),
    ("", "empty_response"),
])
def test_live_unusable_answer_reason_persists(live_api, monkeypatch, answer, reason):
    client, app, body, original_calls = live_api
    calls = []
    class UnusableProvider:
        def complete(self, **kwargs):
            calls.append(kwargs)
            return answer
    monkeypatch.setattr(llm_provider, "build_provider_from_env", UnusableProvider)
    response = client.post("/api/v1/analyses", json=body)
    assert response.status_code == 202 and response.json()["llm_mode"] == "live"
    aid = response.json()["analysis_id"]
    state = wait_terminal(client, aid)
    assert state.status == "failed" and state.llm_mode == "live"
    assert state.insight is None and state.error.code == "llm_unusable_answer"
    assert state.error.message == "LLM answer is empty or not plain text"
    # One repeat with a fixed reason; the rejected text is never sent back.
    assert len(calls) == orchestrator.MAX_LLM_ATTEMPTS and not original_calls
    retry = calls[-1]["messages"][-1]["content"]
    assert orchestrator.REJECTION_FEEDBACK[reason] in retry
    assert not answer or answer not in retry
    trace_response = client.get(f"/api/v1/analyses/{aid}/trace")
    assert trace_response.status_code == 200
    trace = trace_response.json()
    step = next(t for t in trace["items"] if t["tool_name"] == "llm_complete")
    assert step["status"] == "failed" and step["error_code"] == "llm_unusable_answer"
    assert step["summary"] == f"Ответ модели AI непригоден: {orchestrator.REJECTION_LABELS[reason]}"
    assert all(t["status"] != "started" and t["finished_at"] for t in trace["items"])
    if answer:
        assert answer not in str(trace) + str(state)
    client.__exit__(None, None, None)
    with TestClient(create_app(app.state.settings), headers=HEADERS) as restarted:
        assert restarted.get(f"/api/v1/analyses/{aid}").json() == state.model_dump(mode="json")
        assert restarted.get(f"/api/v1/analyses/{aid}/trace").json() == trace
