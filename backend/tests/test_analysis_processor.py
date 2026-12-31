"""Internal injection, isolated snapshots and fail-closed result validation."""

from dataclasses import FrozenInstanceError

import pytest

from app.api.v1.analyses import get_analysis_service
from app.contracts import CreateAnalysis
from app.modules.access.service import ActorResolver
from app.modules.ai import builder
from app.modules.analyses import service
from app.modules.analyses.mock_processor import MockAnalysisProcessor
from app.modules.analyses.processor import AnalysisExecutionContext
from app.modules.companies.service import CompanyService
from app.storage.analysis_runtime import AnalysisRuntimeRepository
from test_analysis_api import analysis_api, analysis_settings, wait_terminal


class FakeProcessor:
    def __init__(self, run):
        self.run = run
        self.contexts = []

    def process(self, context):
        self.contexts.append(context)
        return self.run(context)


def candidate(context):
    return builder.build_insight(service.make_request(
        context.analysis_id, context.role, context.company, context.news,
    ))


def inject(app, processor, *, enabled=True):
    instance = service.AnalysisService(
        AnalysisRuntimeRepository(app.state.settings.runtime_db_path),
        app.state.news_repository, app.state.analysis_executor if enabled else None,
        processor=processor,
    )
    app.dependency_overrides[get_analysis_service] = lambda: instance
    return instance


@pytest.mark.parametrize("actor_id", ["demo_ceo", "demo_cfo"])
def test_context_snapshots_and_mock_adapter(analysis_api, monkeypatch, actor_id):
    _, app, body = analysis_api
    actor = ActorResolver(demo_mode=True).resolve(actor_id)
    company = CompanyService(app.state.company_repository).get(actor, body["company_id"])
    news = app.state.news_repository.get_by_id(body["news_id"])
    before = actor.model_dump(), company.model_dump(), news.model_dump()
    context = AnalysisExecutionContext.from_sources("analysis_test", actor, company, news)
    assert context.actor_id == actor_id and context.role == actor.role and context.scope == "company"
    assert context.company == company and context.news == news
    with pytest.raises(FrozenInstanceError):
        context.actor_id = "other"
    context.company.product_flags.loa = not company.product_flags.loa
    context.company.data_quality.warnings.clear()
    context.news.title = "changed"
    assert (actor.model_dump(), company.model_dump(), news.model_dump()) == before
    assert context.company == company and context.news == news
    company.okved_code = "changed"
    news.title = "changed"
    actor.role = "cfo" if actor.role == "ceo" else "ceo"
    assert context.company.model_dump() == before[1]
    assert context.news.model_dump() == before[2]
    assert context.role == before[0]["role"]
    calls = []
    original = builder.build_insight
    def observed(request):
        calls.append(request)
        return original(request)
    monkeypatch.setattr(builder, "build_insight", observed)
    result = MockAnalysisProcessor().process(context)
    assert len(calls) == 1 and calls[0].analysis_id == context.analysis_id
    assert calls[0].role == context.role and result.role == context.role
    assert result.llm_mode == "mock"


def test_fake_processor_result_reaches_verifier_and_storage(analysis_api, monkeypatch):
    client, app, body = analysis_api
    fake = FakeProcessor(candidate)
    instance = inject(app, fake)
    observed = []
    verify = service.verify_insight
    def checked(result, request):
        observed.append((result, request))
        return verify(result, request)
    monkeypatch.setattr(service, "verify_insight", checked)
    response = client.post("/api/v1/analyses", json=body)
    assert response.status_code == 202 and response.json()["status"] == "queued"
    state = wait_terminal(client, response.json()["analysis_id"])
    assert state.status == "completed" and len(fake.contexts) == len(observed) == 1
    context = fake.contexts[0]
    assert context.analysis_id == state.analysis_id and context.actor_id == "demo_ceo"
    assert context.company.company_id == body["company_id"] and context.news.news_id == body["news_id"]
    assert observed[0][0] == state.insight
    assert observed[0][1].analysis_id == state.analysis_id
    assert instance.processor is fake
    traces = client.get(f"/api/v1/analyses/{state.analysis_id}/trace").json()
    assert [t["step_index"] for t in traces["items"]] == [0, 1]
    assert client.get(f"/api/v1/analyses/{state.analysis_id}/trace").json() == traces


@pytest.mark.parametrize("tamper", ["analysis_id", "company_id", "news_id", "role", "scope",
                                      "live", "bank", "payment", "unknown", "foreign", "text", "invalid"])
def test_fake_cannot_bypass_backend_validation(analysis_api, tamper):
    client, app, body = analysis_api
    def invalid(context):
        result = candidate(context)
        if tamper in {"analysis_id", "company_id", "news_id"}:
            setattr(result, tamper, "other")
        elif tamper == "role":
            result.role = "cfo"
        elif tamper == "scope":
            result.scope = "group"
        elif tamper == "live":
            result.llm_mode = "live"
        elif tamper == "text":
            result.claims[1].text = "invented company fact"
        elif tamper == "invalid":
            result.claims = []
        else:
            old = result.claims[1].source_refs[0]
            new = {"bank": "bank:unreviewed", "payment": "payment:missing",
                   "unknown": f"company:{context.company.company_id}:UNKNOWN",
                   "foreign": "company:OTHER:MAINOKVED_CODE"}[tamper]
            # Keep DTO unions consistent to exercise source resolution itself.
            for claim in result.claims:
                claim.source_refs = sorted(new if ref == old else ref for ref in claim.source_refs)
            for item in [result.event_summary, result.why_relevant, *result.risks, *result.possible_actions]:
                item.source_refs = sorted(new if ref == old else ref for ref in item.source_refs)
        return result
    fake = FakeProcessor(invalid)
    inject(app, fake)
    state = wait_terminal(client, client.post("/api/v1/analyses", json=body).json()["analysis_id"])
    assert state.status == "failed" and state.insight is None
    assert state.error.code == "analysis_execution_failed" and len(fake.contexts) == 1
    traces = client.get(f"/api/v1/analyses/{state.analysis_id}/trace").json()["items"]
    assert [t["status"] for t in traces] == ["succeeded", "failed"]
    assert all(t["finished_at"] for t in traces)


def test_processor_exception_is_safe_and_trace_closed(analysis_api):
    client, app, body = analysis_api
    def fail(context):
        context.company.okved_code = "mutated"
        raise RuntimeError("private-prompt-secret-sqlite-path")
    inject(app, FakeProcessor(fail))
    state = wait_terminal(client, client.post("/api/v1/analyses", json=body).json()["analysis_id"])
    assert state.status == "failed" and state.error.code == "analysis_execution_failed"
    traces = client.get(f"/api/v1/analyses/{state.analysis_id}/trace").json()["items"]
    assert len(traces) == 1 and traces[0]["status"] == "failed" and traces[0]["finished_at"]
    assert "private-prompt-secret-sqlite-path" not in str(state.model_dump()) + str(traces)
    assert CompanyService(app.state.company_repository).get(
        ActorResolver(demo_mode=True).resolve("demo_ceo"), body["company_id"],
    ).okved_code != "mutated"


def test_disabled_injection_cannot_create_job(analysis_api):
    client, app, body = analysis_api
    fake = FakeProcessor(lambda _: pytest.fail("Disabled processor executed"))
    instance = inject(app, fake, enabled=False)
    actor = ActorResolver(demo_mode=True).resolve("demo_ceo")
    with pytest.raises(service.AnalysisExecutionDisabled):
        instance.create(actor, CreateAnalysis(**body), CompanyService(app.state.company_repository))
    assert fake.contexts == []
    assert client.post("/api/v1/analyses", json=body).status_code == 503


def test_default_processor_is_mock(analysis_api):
    _, app, _ = analysis_api
    instance = service.AnalysisService(AnalysisRuntimeRepository(app.state.settings.runtime_db_path),
                                       app.state.news_repository, app.state.analysis_executor)
    assert isinstance(instance.processor, MockAnalysisProcessor)
