"""Tests for run_analysis orchestration with mocked tools and provider.

No real key, no network.
"""

from app.contracts import TaskError
import pytest
from app.modules.ai import (
    AnalysisResult,
    AnalysisTools,
    CompanyFact,
    InsightRequest,
    NewsInput,
    run_analysis,
)
from app.modules.ai.errors import InvalidInsightRequest, LLMProviderError
from app.modules.ai.llm_provider import OrganizerLLMProvider
from support.llm_answers import labelled


class RecordingProvider(OrganizerLLMProvider):
    """Provider that only records calls; used to prove it is never invoked."""

    def __init__(self) -> None:
        super().__init__(base_url="https://example.test/v1", api_key="test-key", model="m")
        self.calls: list = []

    def complete(self, messages, max_tokens=1200, temperature=0.0):
        self.calls.append(messages)
        return labelled(why="Ответ модели, который не должен использоваться в mock-режиме.")


class FakeTools:
    def __init__(self, graph_links=None, bank_results=None, evidence=None):
        self.graph_links = graph_links or []
        self.bank_results = bank_results or []
        self.evidence = evidence or {}
        self.calls = []

    def get_company_profile(self, company_id: str):
        self.calls.append(("get_company_profile", company_id))
        return None

    def get_news(self, news_id: str):
        self.calls.append(("get_news", news_id))
        return None

    def search_bank_analytics(self, query: str):
        self.calls.append(("search_bank_analytics", query))
        return self.bank_results

    def get_graph_links(self, company_id: str):
        self.calls.append(("get_graph_links", company_id))
        return self.graph_links

    def check_evidence(self, evidence_id: str):
        self.calls.append(("check_evidence", evidence_id))
        return self.evidence.get(evidence_id)


def _request() -> InsightRequest:
    return InsightRequest(
        analysis_id="analysis_test_001",
        company_id="U_DEMO_001",
        role="cfo",
        news=NewsInput(
            news_id="news_test_001",
            title="ЦБ изменил условия кредитования",
            summary="Регулятор объявил об изменении требований.",
            source_url="https://example.test/news/1",
        ),
        company_facts=(
            CompanyFact(csv_field="CL_PRODUCT_LOA_MARK", label="Кредитный продукт", value="1"),
        ),
    )


def _empty_news_request() -> InsightRequest:
    req = _request()
    return InsightRequest(
        analysis_id=req.analysis_id, company_id=req.company_id, role=req.role,
        news=NewsInput(news_id="n", title="   ", summary=None, body_text=""),
        company_facts=req.company_facts, scope=req.scope,
    )


def _no_facts_request() -> InsightRequest:
    req = _request()
    return InsightRequest(
        analysis_id=req.analysis_id, company_id=req.company_id, role=req.role,
        news=req.news, company_facts=(), scope=req.scope,
    )


def test_run_analysis_deterministic_no_provider():
    tools = FakeTools()
    result = run_analysis(
        _request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock"
    )
    assert result.error is None
    assert result.insight is not None
    assert result.insight.llm_mode == "mock"
    assert len(result.trace) >= 2
    assert any("llm_mode=mock" in item for item in result.insight.limitations)


def test_live_mode_without_provider_returns_controlled_error():
    # The default mode is live: a missing provider must not degrade to mock.
    tools = FakeTools()
    result = run_analysis(_request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1")
    assert result.insight is None
    assert result.error is not None
    assert result.error.code == "llm_error"
    assert result.trace[-1].status == "failed"
    assert result.trace[-1].error_code == "llm_error"


def test_unknown_llm_mode_is_rejected():
    with pytest.raises(InvalidInsightRequest):
        run_analysis(
            _request(), FakeTools(), provider=None,
            analysis_id="analysis_test_001", trace_id="t1", llm_mode="auto",
        )


def test_mock_mode_rejects_a_configured_provider():
    # Silent ignoring of a key the operator expected to be used is not allowed.
    with pytest.raises(InvalidInsightRequest):
        run_analysis(
            _request(), FakeTools(), provider=RecordingProvider(),
            analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock",
        )


def test_mock_mode_never_calls_the_provider():
    provider = RecordingProvider()
    result = run_analysis(
        _request(), FakeTools(), provider=None,
        analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock",
    )
    assert result.error is None
    assert result.insight.llm_mode == "mock"
    assert provider.calls == []


def test_run_analysis_empty_news_returns_error():
    result = run_analysis(_empty_news_request(), FakeTools(), provider=None, analysis_id="analysis_test_001", trace_id="t1")
    assert result.insight is None
    assert result.error is not None
    assert result.error.code == "invalid_analysis_request"


def test_run_analysis_no_company_facts_returns_error():
    result = run_analysis(_no_facts_request(), FakeTools(), provider=None, analysis_id="analysis_test_001", trace_id="t1")
    assert result.insight is None
    assert result.error is not None
    assert result.error.code == "invalid_analysis_request"


def test_run_analysis_llm_error_returns_controlled_error():
    class FailingProvider(OrganizerLLMProvider):
        def complete(self, messages, max_tokens=256, temperature=0.0):
            raise LLMProviderError("service unavailable")

    result = run_analysis(
        _request(), FakeTools(), provider=FailingProvider("https://x", "k", "m"),
        analysis_id="analysis_test_001", trace_id="t1",
    )
    assert result.insight is None
    assert result.error is not None
    assert result.error.code == "llm_error"
    assert result.error.message == "LLM provider failed"
    assert "service unavailable" not in str(result.trace)


def test_run_analysis_llm_enrichment_sets_live_mode():
    class GoodProvider(OrganizerLLMProvider):
        def complete(self, messages, max_tokens=256, temperature=0.0):
            return labelled(why="LLM-сформированная осторожная гипотеза о влиянии на бизнес.")

    tools = FakeTools()
    result = run_analysis(
        _request(), tools, provider=GoodProvider("https://x", "k", "m"),
        analysis_id="analysis_test_001", trace_id="t1",
    )
    assert result.error is None
    assert result.insight is not None
    assert result.insight.llm_mode == "live"
    why = next(c for c in result.insight.claims if c.claim_id == "analysis_test_001.h")
    assert "LLM-сформированная" in why.text == result.insight.why_relevant.text


def test_run_analysis_limits_evidence_checks():
    # 5 bank results, but only MAX_EVIDENCE_CHECKS should be checked
    results = [{"evidence_id": f"e{i}"} for i in range(5)]
    evidence = {
        f"e{i}": {
            "evidence_id": f"e{i}",
            "review_status": "reviewed",
            "document_id": "doc", "document_title": "Synthetic", "document_date": None,
            "page_number": 1, "chunk_index": 0, "extraction_method": "text_layer",
            "source_kind": "bank_pdf",
            "text": "Фрагмент банковского материала.",
        }
        for i in range(5)
    }
    tools = FakeTools(bank_results=results, evidence=evidence)
    result = run_analysis(
        _request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock"
    )
    assert result.error is None
    check_calls = [c for c in tools.calls if c[0] == "check_evidence"]
    assert len(check_calls) == 3  # MAX_EVIDENCE_CHECKS
    assert len([c for c in result.insight.claims if c.kind == "bank_analysis"]) == 3


def test_evidence_check_limit_counts_unique_records():
    # Duplicates in search results must not consume the verification budget.
    results = [{"evidence_id": "e1"}, {"evidence_id": "e1"}, {"evidence_id": "e2"},
               {"evidence_id": "e3"}, {"evidence_id": "e4"}]
    evidence = {
        f"e{i}": {
            "evidence_id": f"e{i}",
            "review_status": "reviewed",
            "document_id": "doc", "document_title": "Synthetic", "document_date": None,
            "page_number": 1, "chunk_index": 0, "extraction_method": "text_layer",
            "source_kind": "bank_pdf",
            "text": "Фрагмент банковского материала.",
        }
        for i in range(1, 5)
    }
    tools = FakeTools(bank_results=results, evidence=evidence)
    result = run_analysis(
        _request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock"
    )
    assert result.error is None
    checked = [c[1] for c in tools.calls if c[0] == "check_evidence"]
    assert checked == ["e1", "e2", "e3"]


def test_missing_graph_tool_is_traced_not_fatal():
    class NoGraphTools:
        def search_bank_analytics(self, query: str):
            return []

        def check_evidence(self, evidence_id: str):
            return None

    result = run_analysis(
        _request(), NoGraphTools(), provider=None,
        analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock",
    )
    assert result.error is None
    assert result.insight.graph_highlights == []
    assert any(step.error_code == "graph_unavailable" for step in result.trace)


def test_missing_evidence_verifier_keeps_bank_position_not_found():
    class NoVerifierTools(FakeTools):
        check_evidence = None

    tools = NoVerifierTools(bank_results=[{"evidence_id": "ev_1"}])
    result = run_analysis(
        _request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock"
    )
    assert result.error is None
    assert result.insight.bank_position.status == "not_found"
    assert any(step.error_code == "evidence_check_unavailable" for step in result.trace)


def test_trace_steps_carry_backend_ids_and_real_tool_names():
    tools = FakeTools()
    result = run_analysis(
        _request(), tools, provider=None,
        analysis_id="analysis_test_001", trace_id="trace_42", llm_mode="mock",
    )
    assert result.trace
    assert {step.analysis_id for step in result.trace} == {"analysis_test_001"}
    assert len({step.trace_id for step in result.trace}) == len(result.trace)
    assert all(step.trace_id.startswith("trace_42_") for step in result.trace)
    assert [step.step_index for step in result.trace] == list(range(len(result.trace)))
    tool_names = {step.tool_name for step in result.trace if step.tool_name}
    assert {"get_graph_links", "search_bank_analytics"} <= tool_names


def test_reviewed_evidence_reaches_the_insight():
    reviewed = {
        "evidence_id": "ev_1",
        "review_status": "reviewed",
        "document_id": "doc_1", "chunk_index": 0, "extraction_method": "ocr",
        "source_kind": "bank_pdf",
        "document_title": "Ключевая ставка",
        "document_date": "2026-09-11",
        "page_number": 1,
        "text": "Ставка сохранена.",
    }
    tools = FakeTools(bank_results=[{"evidence_id": "ev_1"}], evidence={"ev_1": reviewed})
    result = run_analysis(
        _request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock"
    )
    assert result.error is None
    assert result.insight.bank_position.status == "supported"
    assert result.insight.bank_position.evidence_ids == ["ev_1"]


def test_unreviewed_evidence_never_becomes_a_bank_claim():
    pending = {"evidence_id": "ev_2", "review_status": "unreviewed", "text": "черновик"}
    tools = FakeTools(bank_results=[{"evidence_id": "ev_2"}], evidence={"ev_2": pending})
    result = run_analysis(
        _request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock"
    )
    assert result.error is None
    assert result.insight.bank_position.status == "not_found"
    assert [c for c in result.insight.claims if c.kind == "bank_analysis"] == []


@pytest.mark.parametrize("status, summary", [
    ("reviewed", "Фрагмент банковского материала подтверждён"),
    ("unreviewed", "Фрагмент банковского материала не подтверждён ручной приёмкой"),
    ("rejected", "Фрагмент банковского материала отклонён при ручной проверке"),
])
def test_evidence_check_step_names_the_status_without_the_id(status, summary):
    evidence = {
        "evidence_id": "bank_ev_7", "review_status": status,
        "document_id": "doc_1", "chunk_index": 0, "extraction_method": "ocr",
        "source_kind": "bank_pdf", "document_title": "Ключевая ставка",
        "document_date": "2026-09-11", "page_number": 1, "text": "Ставка сохранена.",
    }
    tools = FakeTools(bank_results=[{"evidence_id": "bank_ev_7"}], evidence={"bank_ev_7": evidence})
    result = run_analysis(
        _request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock"
    )
    [step] = [s for s in result.trace if s.tool_name == "check_evidence"]
    assert step.summary == summary
    assert step.status == "succeeded"
    assert "bank_ev_7" not in step.summary
    assert step.source_refs == ["bank:bank_ev_7"]


def test_graph_links_are_traced_and_highlighted():
    tools = FakeTools(graph_links=[{"edge_id": "edge_1", "payer_id": "U_DEMO_001", "beneficiary_id": "U_X",
                                   "pay_amount": "1", "pay_count": 1, "record_count": 1, "source": "payments_csv"}])
    result = run_analysis(
        _request(), tools, provider=None, analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock"
    )
    assert result.error is None
    assert result.insight.graph_highlights[0].node_id == "U_X"
    graph_steps = [s for s in result.trace if s.tool_name == "get_graph_links"]
    assert any(s.status == "succeeded" for s in graph_steps)


def test_failing_tool_is_traced_but_does_not_break_analysis():
    class BrokenTools(FakeTools):
        def search_bank_analytics(self, query: str):
            raise RuntimeError("db is locked")

    result = run_analysis(
        _request(), BrokenTools(), provider=None,
        analysis_id="analysis_test_001", trace_id="t1", llm_mode="mock",
    )
    assert result.error is None
    assert result.insight.bank_position.status == "not_found"
    failed = [s for s in result.trace if s.error_code == "bank_search_unavailable"]
    assert failed and failed[0].status == "failed"
    assert "db is locked" not in " ".join(s.summary for s in result.trace)


def test_llm_json_answer_is_rejected_instead_of_shown_raw():
    class JsonProvider(OrganizerLLMProvider):
        def complete(self, messages, max_tokens=1200, temperature=0.0):
            return '{"hypothesis": "выдуманная потеря 1 000 000"}'

    result = run_analysis(
        _request(), FakeTools(), provider=JsonProvider("https://x", "k", "m"),
        analysis_id="analysis_test_001", trace_id="t1",
    )
    assert result.insight is None
    assert result.error is not None
    assert result.error.code == "llm_unusable_answer"
    assert "1 000 000" not in result.error.message


def test_live_mode_replaces_the_mock_limitation():
    class GoodProvider(OrganizerLLMProvider):
        def complete(self, messages, max_tokens=1200, temperature=0.0):
            return labelled(why="Ставки по вкладам могут влиять на стоимость фондирования.")

    result = run_analysis(
        _request(), FakeTools(), provider=GoodProvider("https://x", "k", "m"),
        analysis_id="analysis_test_001", trace_id="t1",
    )
    assert result.error is None
    joined = " ".join(result.insight.limitations)
    assert "llm_mode=mock" not in joined
    assert "LLM" in joined


def test_api_key_never_appears_in_trace_or_error():
    secret = "sk-test-SECRET-000"

    class LeakyProvider(OrganizerLLMProvider):
        def complete(self, messages, max_tokens=1200, temperature=0.0):
            raise LLMProviderError("LLM HTTP 500")

    result = run_analysis(
        _request(), FakeTools(), provider=LeakyProvider("https://x", secret, "m"),
        analysis_id="analysis_test_001", trace_id="t1",
    )
    blob = " ".join(
        [result.error.message] + [s.summary for s in result.trace]
    )
    assert secret not in blob


def test_ceo_and_cfo_get_different_questions_on_the_same_facts():
    """QA-05: one company and one news, two roles. Before the fix the prompt
    differed only by the role code and the model gave both the same answer."""
    prompts = {}
    for role in ("ceo", "cfo"):
        provider = RecordingProvider()
        request = _request()
        request = InsightRequest(
            analysis_id=request.analysis_id, company_id=request.company_id, role=role,
            news=request.news, company_facts=request.company_facts,
        )
        result = run_analysis(request, FakeTools(), provider=provider,
                              analysis_id="analysis_test_001", trace_id="t1")
        assert result.error is None and result.insight.role == role
        assert len(provider.calls) == 1
        prompts[role] = provider.calls[0]

    ceo, cfo = prompts["ceo"][1]["content"], prompts["cfo"][1]["content"]
    assert "генеральный директор (CEO)" in ceo and "спрос и продажи" in ceo
    assert "финансовый директор (CFO)" in cfo and "ликвидность" in cfo
    assert "CFO" not in ceo and "CEO" not in cfo
    # The facts and the news are the same for both roles; only the question differs.
    for part in ("ЦБ изменил условия кредитования", "Кредитный продукт: 1"):
        assert part in ceo and part in cfo
    assert prompts["ceo"][0] == prompts["cfo"][0]
