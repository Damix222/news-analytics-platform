"""Real HTTP composition, temporary SQLite, existing mock builder; no LLM."""

from contextlib import closing
import os
import sqlite3
from threading import Event
import time

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.api.dependencies import get_company_repository, get_current_actor
from app.config import Settings, load_settings
from app.contracts import AnalysisStatus, BusinessInsight, CreateAnalysis, TraceResponse
from app.demo.seed_news import seed_news
from app.main import create_app
from app.modules.access.service import ActorResolver
from app.modules.ai import builder
from app.modules.ai.errors import EmptyNews, InsufficientContext
from app.modules.analyses import mock_processor, service
from app.storage import news_runtime as runtime
from app.storage.analysis_runtime import AnalysisRuntimeRepository
from test_core import assert_envelope
from test_analysis_runtime import v1_database

HEADERS = {"X-Demo-Actor-Id": "demo_ceo"}


@pytest.fixture
def analysis_settings(tmp_path):
    path = tmp_path / "runtime.sqlite"
    runtime.initialize_runtime(path)
    settings = Settings(demo_mode=True, synthetic_demo_mode=True, runtime_db_path=path,
                        analysis_execution_mode="mock")
    seed_news(settings)
    return settings


@pytest.fixture
def analysis_api(analysis_settings):
    app = create_app(analysis_settings)
    with TestClient(app, headers=HEADERS, raise_server_exceptions=False) as client:
        item = client.get("/api/v1/news", params={"company_id": "U_10101"}).json()["items"][0]["news"]
        yield client, app, {"company_id": "U_10101", "news_id": item["news_id"], "scope": "company"}


def wait_terminal(client, analysis_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/analyses/{analysis_id}")
        assert response.status_code == 200, response.text
        state = AnalysisStatus.model_validate(response.json())
        if state.status in ("completed", "failed"):
            return state
        time.sleep(.01)
    pytest.fail("Analysis did not finish")


@pytest.mark.parametrize("actor", ["demo_ceo", "demo_cfo"])
def test_mock_e2e_persisted_result_and_actual_trace(analysis_api, monkeypatch, actor):
    client, app, body = analysis_api
    client.headers.update({"X-Demo-Actor-Id": actor})
    calls = []
    build = builder.build_insight

    def observed(request):
        calls.append(request)
        return build(request)

    monkeypatch.setattr(builder, "build_insight", observed)
    monkeypatch.setenv("LLM_API_KEY", "unused-sensitive-marker")
    response = client.post("/api/v1/analyses", json=body)
    assert response.status_code == 202
    queued = AnalysisStatus.model_validate(response.json())
    assert queued.status == "queued" and queued.insight is None and queued.error is None
    assert queued.llm_mode == "mock" and queued.created_at.utcoffset().total_seconds() == 0
    state = wait_terminal(client, queued.analysis_id)
    assert state.status == "completed" and state.error is None
    insight = BusinessInsight.model_validate(state.insight.model_dump())
    assert insight.role == actor[5:] and insight.bank_position.status == "not_found"
    assert insight.llm_mode == "mock" and not insight.graph_highlights
    assert {c.kind for c in insight.claims} == {"news_fact", "company_fact", "ai_hypothesis"}
    assert len(calls) == 1 and calls[0].analysis_id == queued.analysis_id
    assert calls[0].role == actor[5:]
    assert {f.csv_field: f.value for f in calls[0].company_facts}["CL_PRODUCT_LOA_MARK"] == "0"
    trace = TraceResponse.model_validate(client.get(f"/api/v1/analyses/{queued.analysis_id}/trace").json())
    assert [t.tool_name for t in trace.items] == ["build_insight_mock", "verify_mock_insight"]
    assert [t.step_index for t in trace.items] == [0, 1]
    assert all(t.analysis_id == queued.analysis_id and t.status == "succeeded" and t.finished_at
               for t in trace.items)
    assert trace.items[0].finished_at <= trace.items[1].started_at
    assert "unused-sensitive-marker" not in str(trace.model_dump())
    with closing(sqlite3.connect(app.state.settings.runtime_db_path)) as connection:
        row = connection.execute("SELECT status, insight_json FROM analyses WHERE analysis_id=?",
                                 (queued.analysis_id,)).fetchone()
        assert row[0] == "completed" and BusinessInsight.model_validate_json(row[1]) == insight
    for _ in range(2):
        assert AnalysisStatus.model_validate(client.get(f"/api/v1/analyses/{queued.analysis_id}").json()) == state
    assert len(calls) == 1
    other = "demo_cfo" if actor == "demo_ceo" else "demo_ceo"
    for suffix in ("", "/trace"):
        assert_envelope(client.get(f"/api/v1/analyses/{queued.analysis_id}{suffix}",
                                   headers={"X-Demo-Actor-Id": other}), 404, "http_404")


def test_post_returns_while_builder_blocked_and_rejects_active_duplicate(analysis_api, monkeypatch):
    client, app, body = analysis_api
    entered, release = Event(), Event()
    build = builder.build_insight

    def blocked(request):
        entered.set()
        assert release.wait(10)
        return build(request)

    monkeypatch.setattr(builder, "build_insight", blocked)
    try:
        response = client.post("/api/v1/analyses", json=body)
        assert response.status_code == 202
        analysis_id = response.json()["analysis_id"]
        assert entered.wait(2)
        running = client.get(f"/api/v1/analyses/{analysis_id}").json()
        assert running["status"] == "running" and running["insight"] is None
        trace = client.get(f"/api/v1/analyses/{analysis_id}/trace").json()["items"]
        assert len(trace) == 1 and trace[0]["status"] == "started" and trace[0]["finished_at"] is None
        assert_envelope(client.post("/api/v1/analyses", json=body), 409, "analysis_already_active")
        with closing(sqlite3.connect(app.state.settings.runtime_db_path)) as connection:
            assert connection.execute("SELECT count(*) FROM analyses").fetchone()[0] == 1
    finally:
        release.set()
    assert wait_terminal(client, analysis_id).status == "completed"


@pytest.mark.parametrize("actor", [None, "unknown", "demo_ceo "])
def test_invalid_actor_before_body_or_storage(analysis_api, monkeypatch, actor):
    client, app, _ = analysis_api
    client.headers.clear()
    monkeypatch.setattr(app.state.news_repository, "get_by_id", lambda *_: pytest.fail("Unauthorized read"))
    headers = {} if actor is None else {"X-Demo-Actor-Id": actor}
    assert_envelope(client.post("/api/v1/analyses", json={}, headers=headers), 401, "http_401")


@pytest.mark.parametrize("change,status,code", [
    ({"company_id": "U_FORBIDDEN"}, 403, "company_access_denied"),
    ({"scope": "group"}, 409, "group_analysis_not_enabled"),
    ({"news_id": "missing"}, 404, "http_404"),
    ({"role": "cfo"}, 422, "validation_error"),
    ({"actor_id": "demo_cfo"}, 422, "validation_error"),
    ({"scope": "bad"}, 422, "validation_error"),
])
def test_post_errors(analysis_api, change, status, code):
    client, _, body = analysis_api
    assert_envelope(client.post("/api/v1/analyses", json={**body, **change}), status, code)


def test_forbidden_company_before_profile_and_news(analysis_api, monkeypatch):
    client, app, body = analysis_api
    monkeypatch.setattr(app.state.company_repository, "get_by_ids", lambda *_: pytest.fail("Profile read"))
    monkeypatch.setattr(app.state.news_repository, "get_by_id", lambda *_: pytest.fail("News read"))
    assert_envelope(client.post("/api/v1/analyses", json={**body, "company_id": "U_FORBIDDEN"}),
                    403, "company_access_denied")


def test_missing_profile(analysis_api):
    client, app, body = analysis_api

    class Missing:
        def get_by_ids(self, ids):
            return []

    app.dependency_overrides[get_company_repository] = Missing
    assert_envelope(client.post("/api/v1/analyses", json=body), 404, "http_404")


@pytest.mark.parametrize("mode", ["disabled", "mock"])
def test_disabled_has_no_hidden_fallback(analysis_settings, monkeypatch, mode):
    settings = analysis_settings.model_copy(update={"analysis_execution_mode": mode})
    monkeypatch.setenv("LLM_MODE", "live")
    app = create_app(settings)
    with TestClient(app, headers=HEADERS) as client:
        news = seed_news(settings)[0]
        body = {"company_id": "U_10101", "news_id": news.news_id}
        response = client.post("/api/v1/analyses", json=body)
        if mode == "disabled":
            assert_envelope(response, 503, "analysis_execution_disabled")
            with closing(sqlite3.connect(settings.runtime_db_path)) as connection:
                assert connection.execute("SELECT count(*) FROM analyses").fetchone()[0] == 0
        else:
            assert response.status_code == 202
            assert wait_terminal(client, response.json()["analysis_id"]).llm_mode == "mock"


@pytest.mark.parametrize("kind", ["missing", "corrupt", "v1", "unknown"])
def test_bad_runtime_does_not_break_health_or_implicitly_migrate(tmp_path, kind):
    path = tmp_path / "runtime.sqlite"
    if kind == "corrupt":
        path.write_bytes(b"invalid")
    elif kind in ("v1", "unknown"):
        v1_database(path)
        if kind == "unknown":
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("PRAGMA user_version=99")
    before = path.read_bytes() if path.exists() else None
    app = create_app(Settings(demo_mode=True, synthetic_demo_mode=True, runtime_db_path=path,
                              analysis_execution_mode="mock"))
    with TestClient(app, headers=HEADERS) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/ready").status_code == 503
        assert_envelope(client.post("/api/v1/analyses", json={"company_id": "U_10101", "news_id": "n"}),
                        503, "http_503")
        assert client.get("/api/v1/analyses/missing").status_code == 503
    assert (path.read_bytes() if path.exists() else None) == before


def test_news_api_preserved_before_and_after_explicit_migration(tmp_path):
    path = v1_database(tmp_path / "runtime.sqlite")
    settings = Settings(demo_mode=True, synthetic_demo_mode=True, runtime_db_path=path,
                        analysis_execution_mode="mock")
    seed_news(settings)
    with TestClient(create_app(settings), headers=HEADERS) as client:
        response = client.get("/api/v1/news", params={"company_id": "U_10101"})
        assert response.status_code == 200
        before = response.json()
        news = before["items"][0]["news"]
        assert client.get(f"/api/v1/news/{news['news_id']}").json() == news
        assert client.post("/api/v1/analyses", json={"company_id": "U_10101", "news_id": news["news_id"]}).status_code == 503
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
    runtime.migrate_runtime_v1_v2(path)
    with TestClient(create_app(settings), headers=HEADERS) as client:
        assert client.get("/api/v1/news", params={
            "company_id": "U_10101", "ranking_as_of": before["ranking_as_of"],
        }).json() == before
        assert client.get(f"/api/v1/news/{news['news_id']}").json() == news
        response = client.post("/api/v1/analyses", json={"company_id": "U_10101", "news_id": news["news_id"]})
        assert response.status_code == 202
        assert wait_terminal(client, response.json()["analysis_id"]).status == "completed"
    path.unlink()


@pytest.mark.parametrize("damage", ["missing", "schema", "locked"])
def test_runtime_failure_after_startup_is_safe_503(analysis_api, monkeypatch, damage):
    client, app, body = analysis_api
    path = app.state.settings.runtime_db_path
    monkeypatch.setattr(runtime, "BUSY_TIMEOUT_MS", 10)
    with closing(sqlite3.connect(path)) as connection:
        if damage == "missing":
            connection.close()
            path.unlink()
        elif damage == "schema":
            connection.execute("DROP INDEX analysis_company_idx")
        else:
            connection.execute("BEGIN IMMEDIATE")
        try:
            for suffix in ("", "/trace"):
                response = client.get(f"/api/v1/analyses/missing{suffix}")
                assert_envelope(response, 503, "http_503")
                assert str(path) not in response.text
            assert_envelope(client.post("/api/v1/analyses", json=body), 503, "http_503")
        finally:
            if damage == "locked":
                connection.rollback()


@pytest.mark.parametrize("failure,code", [
    (EmptyNews("sensitive-private-path"), "news_empty"),
    (InsufficientContext("sensitive-private-path"), "insufficient_context"),
    (RuntimeError("sensitive-private-path"), "analysis_execution_failed"),
])
def test_builder_errors_failed_with_safe_task_error(analysis_api, monkeypatch, failure, code):
    client, _, body = analysis_api

    def fail(_):
        raise failure

    monkeypatch.setattr(builder, "build_insight", fail)
    response = client.post("/api/v1/analyses", json=body)
    state = wait_terminal(client, response.json()["analysis_id"])
    assert state.status == "failed" and state.insight is None and state.error.code == code
    trace = client.get(f"/api/v1/analyses/{state.analysis_id}/trace").json()["items"]
    assert len(trace) == 1 and trace[0]["status"] == "failed" and trace[0]["error_code"] == code
    assert "sensitive-private-path" not in str(state.model_dump()) + str(trace)


@pytest.mark.parametrize("tamper", ["identity", "mode", "bank", "payment", "missing_field", "value", "hypothesis"])
def test_invalid_builder_output_never_completed(analysis_api, monkeypatch, tamper):
    client, _, body = analysis_api
    build = builder.build_insight

    def invalid(request):
        result = build(request)
        if tamper == "identity":
            result.company_id = "U_OTHER"
        elif tamper == "mode":
            result.llm_mode = "live"
        elif tamper == "hypothesis":
            result.risks[0].epistemic_status = "supported"
        elif tamper == "value":
            result.claims[1].text = "Несуществующий долг"
        else:
            claim = result.claims[1]
            old = claim.source_refs[0]
            new = {"bank": "bank:fake", "payment": "payment:fake",
                   "missing_field": f"company:{request.company_id}:UNKNOWN"}[tamper]
            claim.source_refs = [new]
            if tamper in ("bank", "payment"):
                claim.kind = "bank_analysis" if tamper == "bank" else "payment_fact"
            # Also update hypothesis/item unions so the runtime resolver (not
            # just the DTO union validator) must reject the missing source.
            for c in result.claims:
                c.source_refs = sorted(new if ref == old else ref for ref in c.source_refs)
            for item in [result.event_summary, result.why_relevant, *result.risks, *result.possible_actions]:
                item.source_refs = sorted(new if ref == old else ref for ref in item.source_refs)
        return result

    monkeypatch.setattr(builder, "build_insight", invalid)
    response = client.post("/api/v1/analyses", json=body)
    state = wait_terminal(client, response.json()["analysis_id"])
    assert state.status == "failed" and state.insight is None
    traces = client.get(f"/api/v1/analyses/{state.analysis_id}/trace").json()["items"]
    assert [t["status"] for t in traces] == ["succeeded", "failed"]


def test_empty_confirmed_company_context_fails(analysis_api, monkeypatch):
    client, _, body = analysis_api
    monkeypatch.setattr(mock_processor, "company_facts", lambda _: ())
    response = client.post("/api/v1/analyses", json=body)
    state = wait_terminal(client, response.json()["analysis_id"])
    assert state.status == "failed" and state.error.code == "insufficient_context"


def test_openapi_uses_existing_dtos(analysis_api):
    client, _, _ = analysis_api
    paths = client.get("/openapi.json").json()["paths"]
    for path, method, code, dto in [
        ("/api/v1/analyses", "post", "202", "AnalysisStatus"),
        ("/api/v1/analyses/{analysis_id}", "get", "200", "AnalysisStatus"),
        ("/api/v1/analyses/{analysis_id}/trace", "get", "200", "TraceResponse"),
    ]:
        assert paths[path][method]["responses"][code]["content"]["application/json"]["schema"] == {
            "$ref": f"#/components/schemas/{dto}"}


def test_unknown_analysis_empty_trace_and_current_access(analysis_api):
    client, app, body = analysis_api
    for suffix in ("", "/trace"):
        assert_envelope(client.get(f"/api/v1/analyses/missing{suffix}"), 404, "http_404")
    actor = ActorResolver(demo_mode=True).resolve("demo_ceo")
    repository = AnalysisRuntimeRepository(app.state.settings.runtime_db_path)
    queued = repository.create(actor, CreateAnalysis(**body))
    assert client.get(f"/api/v1/analyses/{queued.analysis_id}/trace").json() == {"items": []}
    assert client.get(f"/api/v1/analyses/{queued.analysis_id}").json()["status"] == "queued"
    actor.allowed_company_ids = []
    app.dependency_overrides[get_current_actor] = lambda: actor
    for suffix in ("", "/trace"):
        assert_envelope(client.get(f"/api/v1/analyses/{queued.analysis_id}{suffix}"), 404, "http_404")


def test_current_profile_changes_invalidate_builder_facts(analysis_api, monkeypatch):
    client, app, body = analysis_api
    original_get = app.state.company_repository.get_by_ids
    changed = False

    def profile(ids):
        profiles = original_get(ids)
        if changed:
            for company in profiles:
                company.okved_code = None
        return profiles

    build = builder.build_insight

    def change_profile(request):
        nonlocal changed
        result = build(request)
        changed = True
        return result

    monkeypatch.setattr(app.state.company_repository, "get_by_ids", profile)
    monkeypatch.setattr(builder, "build_insight", change_profile)
    response = client.post("/api/v1/analyses", json=body)
    assert wait_terminal(client, response.json()["analysis_id"]).status == "failed"


def test_get_verifying_while_actual_validation_blocked(analysis_api, monkeypatch):
    client, _, body = analysis_api
    entered, release = Event(), Event()
    verify = service.verify_insight

    def blocked(*args):
        entered.set()
        assert release.wait(10)
        return verify(*args)

    monkeypatch.setattr(service, "verify_insight", blocked)
    try:
        response = client.post("/api/v1/analyses", json=body)
        analysis_id = response.json()["analysis_id"]
        assert entered.wait(2)
        result = client.get(f"/api/v1/analyses/{analysis_id}").json()
        assert result["status"] == "verifying" and result["insight"] is None
    finally:
        release.set()
    assert wait_terminal(client, analysis_id).status == "completed"


def test_second_http_instance_cannot_serve_runtime_or_recover_active_owner(analysis_api):
    client, app, body = analysis_api
    with TestClient(create_app(app.state.settings), headers=HEADERS) as second:
        assert second.get("/api/v1/health").status_code == 200
        assert second.get("/api/v1/news/missing").status_code == 503
        assert second.post("/api/v1/analyses", json=body).status_code == 503
        with pytest.raises(runtime.RuntimeUnavailable):
            runtime.migrate_runtime_v1_v2(app.state.settings.runtime_db_path)
    assert client.get("/api/v1/news/missing").status_code == 404


@pytest.mark.parametrize("same_name", [False, True])
def test_hardlink_alias_cannot_recover_another_apps_running_analysis(analysis_api, monkeypatch, same_name):
    client, app, body = analysis_api
    path = app.state.settings.runtime_db_path
    directory = path.parent / "alias"
    directory.mkdir()
    alias = directory / (path.name if same_name else "another-runtime.sqlite")
    entered, release = Event(), Event()
    build = builder.build_insight
    recover = AnalysisRuntimeRepository.recover
    recovery_calls = []

    def blocked(request):
        entered.set()
        assert release.wait(15)
        return build(request)

    def observed_recovery(repository):
        recovery_calls.append(repository.path)
        return recover(repository)

    monkeypatch.setattr(builder, "build_insight", blocked)
    # The fixture's first application has already performed its own recovery.
    monkeypatch.setattr(AnalysisRuntimeRepository, "recover", observed_recovery)
    try:
        created = client.post("/api/v1/analyses", json=body)
        assert created.status_code == 202
        analysis_id = created.json()["analysis_id"]
        assert entered.wait(2)
        status_url = f"/api/v1/analyses/{analysis_id}"
        before = client.get(status_url).json()
        trace_before = client.get(f"{status_url}/trace").json()
        assert before["status"] == "running"
        os.link(path, alias)
        assert path.samefile(alias) and path.stat().st_nlink == 2
        settings = app.state.settings.model_copy(update={"runtime_db_path": alias})
        second_app = create_app(settings)
        with TestClient(second_app, headers=HEADERS) as second:
            assert second.get("/api/v1/health").status_code == 200
            assert recovery_calls == []  # Refuse the alias before opening SQLite/recovery.
            assert not second_app.state.runtime_owned
            assert not second_app.state.analysis_ready
            assert_envelope(second.get(status_url), 503, "http_503")
            assert_envelope(second.get("/api/v1/news/missing"), 503, "http_503")
            assert client.get(status_url).json() == before
            assert client.get(f"{status_url}/trace").json() == trace_before
        assert not alias.with_name(alias.name + ".lock").exists()
    finally:
        if alias.exists():
            alias.unlink()
        release.set()
    assert wait_terminal(client, analysis_id).status == "completed"


def test_mode_configuration_is_explicit_and_validated(monkeypatch):
    monkeypatch.delenv("ANALYSIS_EXECUTION_MODE", raising=False)
    assert load_settings().analysis_execution_mode == "disabled"
    monkeypatch.setenv("ANALYSIS_EXECUTION_MODE", "live")
    assert load_settings().analysis_execution_mode == "live"
    monkeypatch.setenv("ANALYSIS_EXECUTION_MODE", "unknown")
    with pytest.raises(ValidationError):
        load_settings()


def test_recovery_and_completed_persistence_across_app_instances(analysis_settings, monkeypatch):
    app = create_app(analysis_settings)
    actor = ActorResolver(demo_mode=True).resolve("demo_ceo")
    repository = AnalysisRuntimeRepository(analysis_settings.runtime_db_path)
    with TestClient(app, headers=HEADERS) as client:
        item = seed_news(analysis_settings)[0]
        body = {"company_id": "U_10101", "news_id": item.news_id}
        completed = wait_terminal(client, client.post("/api/v1/analyses", json=body).json()["analysis_id"])
        completed_trace = client.get(f"/api/v1/analyses/{completed.analysis_id}/trace").json()
        pending = []
        for index, status in enumerate(("queued", "planning", "running", "verifying")):
            other_news = seed_news(analysis_settings)[index + 1]
            state = repository.create(actor, CreateAnalysis(company_id="U_10101", news_id=other_news.news_id))
            if status == "running":
                repository.begin_step(state.analysis_id)
            elif status == "verifying":
                trace = repository.begin_step(state.analysis_id)
                repository.finish_step(trace)
                repository.begin_step(state.analysis_id, verification=True)
            elif status == "planning":
                with closing(sqlite3.connect(analysis_settings.runtime_db_path)) as connection:
                    with connection:
                        connection.execute("UPDATE analyses SET status='planning' WHERE analysis_id=?",
                                           (state.analysis_id,))
            pending.append(state)
    monkeypatch.setattr(builder, "build_insight", lambda *_: pytest.fail("Recovery ran builder"))
    with TestClient(create_app(analysis_settings), headers=HEADERS) as client:
        assert AnalysisStatus.model_validate(client.get(f"/api/v1/analyses/{completed.analysis_id}").json()) == completed
        assert client.get(f"/api/v1/analyses/{completed.analysis_id}/trace").json() == completed_trace
        for previous in pending:
            state = AnalysisStatus.model_validate(client.get(f"/api/v1/analyses/{previous.analysis_id}").json())
            assert state.status == "failed" and state.error.code == "interrupted_by_restart"
            assert state.updated_at >= previous.updated_at and state.insight is None
            traces = client.get(f"/api/v1/analyses/{state.analysis_id}/trace").json()["items"]
            assert [t["step_index"] for t in traces] == list(range(len(traces)))
            assert all(t["status"] != "started" and t["finished_at"] for t in traces)
            if traces:
                assert traces[-1]["status"] == "failed"
                assert traces[-1]["error_code"] == "interrupted_by_restart"
            if len(traces) == 2:
                assert traces[0]["status"] == "succeeded"
    analysis_settings.runtime_db_path.unlink()
