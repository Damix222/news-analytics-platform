"""Independent paired context checks. All profiles/news/provider replies are synthetic.

The API may say llm_mode=live; these tests NEVER call an external model.
Semantic quality of a real model is deliberately not scored here.
"""

from dataclasses import replace

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.contracts import CompanyProfile, TraceResponse
from app.main import create_app
from app.modules.ai import CompanyFact, InsightRequest, NewsInput, llm_provider, run_analysis
from app.modules.analyses.mock_processor import company_facts
from app.modules.news.service import to_news_item
from app.storage.news_runtime import initialize_runtime
from support.catalog_fixtures import make_catalog, company, checksum
from support.llm_answers import labelled
from test_analysis_api import wait_terminal


class SyntheticProvider:
    def __init__(self):
        self.calls = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        return labelled(why="Влияние на компанию возможно, но его направление и масштаб не подтверждены.")


@pytest.fixture
def quality_settings(tmp_path):
    # Invented contract inputs, not private company records. A normal temporary
    # catalog permits fresh news; protected synthetic_demo_mode forbids changes
    # to its fixed demo corpus by design.
    catalog = make_catalog(tmp_path, [
        company("U_10101", MAINOKVED_CODE="47.71", CL_PRODUCT_LOA_MARK="1"),
        company("U_20202", MAINOKVED_CODE="49.41.2", CL_PRODUCT_LOA_MARK="0"),
        company("U_30303", MAINOKVED_CODE="42.99", CL_PRODUCT_LOA_MARK=""),
    ])
    runtime = tmp_path / "runtime.sqlite"
    initialize_runtime(runtime)
    return Settings(demo_mode=True, catalog_db_path=catalog,
                    catalog_expected_sha256=checksum(catalog), runtime_db_path=runtime,
                    analysis_execution_mode="live")


@pytest.mark.parametrize("topic,title,targets", [
    ("rates", "Синтетическая новость: ключевая ставка", (("U_10101", "cfo"), ("U_20202", "cfo"))),
    ("transport", "Синтетическая новость: грузоперевозки", (("U_20202", "ceo"), ("U_10101", "ceo"))),
    ("demand", "Синтетическая новость: потребительский спрос", (("U_10101", "ceo"), ("U_10101", "cfo"))),
])
def test_paired_http_context_is_company_and_role_scoped(quality_settings, monkeypatch, topic, title, targets):
    provider = SyntheticProvider()
    monkeypatch.setattr(llm_provider, "build_provider_from_env", lambda: provider)
    app = create_app(quality_settings)
    with TestClient(app) as client:
        news = app.state.news_repository.save(to_news_item(dict(
            title=title, url=f"https://example.org/synthetic/quality-qa-01/{topic}",
            source="Synthetic QUALITY-QA-01", summary="Вымышленный материал для проверки контекста.",
            published_at="2026-10-25T08:00:00Z", fetched_at="2026-10-25T08:01:00Z",
        )))
        prompts = []
        for company_id, role in targets:
            client.headers.update({"X-Demo-Actor-Id": f"demo_{role}"})
            queued = client.post("/api/v1/analyses", json={"company_id": company_id, "news_id": news.news_id})
            assert queued.status_code == 202
            state = wait_terminal(client, queued.json()["analysis_id"])
            assert state.status == "completed", state.error
            insight = state.insight
            assert (insight.company_id, insight.role, insight.news_id) == (company_id, role, news.news_id)
            assert insight.bank_position.status == "not_found"
            profile = app.state.company_repository.get_by_ids((company_id,))[0]
            expected = company_facts(profile)
            actual = {ref for c in insight.claims if c.kind == "company_fact" for ref in c.source_refs}
            assert actual == {f"company:{company_id}:{fact.csv_field}" for fact in expected}
            prompt = provider.calls[-1]["messages"][1]["content"]
            assert f"Компания: {company_id}, роль: {role}." in prompt
            assert all(f"{fact.label}: {fact.value}" in prompt for fact in expected)
            assert not any(other in prompt for other in ("U_10101", "U_20202", "U_30303") if other != company_id)
            trace = TraceResponse.model_validate(client.get(f"/api/v1/analyses/{state.analysis_id}/trace").json())
            assert sum(t.tool_name == "llm_complete" and t.status == "succeeded" for t in trace.items) == 1
            assert [t.step_index for t in trace.items] == list(range(len(trace.items)))
            assert len({t.trace_id for t in trace.items}) == len(trace.items)
            prompts.append(prompt)
        assert len(provider.calls) == 2
        assert prompts[0] != prompts[1]
        # Different prompts prove context delivery, NOT different or useful model answers.


@pytest.mark.parametrize("role", ["ceo", "cfo"])
def test_partial_profile_unknown_credit_is_absent_from_live_prompt(contract_json, role):
    profile = CompanyProfile.model_validate({**contract_json("company-partial"), "okved_code": "47.71"})
    facts = company_facts(profile)
    assert facts and all(f.csv_field != "CL_PRODUCT_LOA_MARK" for f in facts)
    request = InsightRequest("quality_partial", profile.company_id, role,
                             NewsInput("synthetic_partial", "Синтетическая новость: кредитование"), facts)
    provider = SyntheticProvider()
    result = run_analysis(request, object(), provider, analysis_id=request.analysis_id,
                          trace_id="quality_partial", llm_mode="live")
    assert result.error is None
    assert result.insight.bank_position.status == "not_found"
    assert len(provider.calls) == 1
    assert "Признак кредитного продукта" not in provider.calls[0]["messages"][1]["content"]
    refs = {r for c in result.insight.claims for r in c.source_refs}
    assert not any("CL_PRODUCT_LOA_MARK" in r for r in refs)


def test_contradictory_profile_stops_before_provider():
    request = InsightRequest("quality_conflict", "SYNTHETIC_QA", "cfo",
        NewsInput("synthetic_conflict", "Синтетическая новость: кредитование"),
        (CompanyFact("CL_PRODUCT_LOA_MARK", "Кредитный продукт", "1"),
         CompanyFact("CL_PRODUCT_LOA_MARK", "Кредитный продукт", "0")))
    provider = SyntheticProvider()
    for facts in (request.company_facts, tuple(reversed(request.company_facts))):
        result = run_analysis(replace(request, company_facts=facts), object(), provider,
                              analysis_id=request.analysis_id, trace_id="quality_conflict", llm_mode="live")
        assert result.insight is None
        assert result.error.code == "insufficient_context"
        assert not provider.calls
        assert not any(t.tool_name == "llm_complete" for t in result.trace)
