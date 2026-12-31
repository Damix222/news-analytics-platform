"""Live answer in four parts, the plan step, the industry re-search and the one
repeat of a rejected answer. Fake model and fake tools only; no network."""
from dataclasses import replace

import pytest

from app.modules.ai import CompanyFact, orchestrator
from app.modules.ai.orchestrator import (ACTION_FOCUS, MAX_LLM_ATTEMPTS, MAX_STEPS,
                                         PROFILE_LIMITS, REJECTION_FEEDBACK, _split_answer)
from support.llm_answers import SAFE_PARTS, labelled
from test_ai_orchestrator import FakeTools, _request
from test_analysis_api import analysis_settings, wait_terminal  # noqa: F401
from test_analysis_live_http import live_api  # noqa: F401
from test_analysis_review_fixes import run
from test_reviewer_semantics import BANK_ASSERTIONS

INDUSTRY = "Розничная торговля лекарственными средствами"


class Answers:
    """Fake model that gives the next prepared answer on each call."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        return self.answers[min(len(self.calls), len(self.answers)) - 1]


def industry_request(role="cfo"):
    request = _request()
    return replace(request, role=role, company_facts=(
        *request.company_facts, CompanyFact("MAINOKVED_NAME", "Название ОКВЭД", INDUSTRY)))


def reviewed(evidence_id):
    return dict(evidence_id=evidence_id, document_id="doc", document_title="Синтетический обзор",
                document_date=None, page_number=1, chunk_index=0, text="Синтетический фрагмент.",
                extraction_method="text_layer", review_status="reviewed", source_kind="bank_pdf")


class IndustryTools(FakeTools):
    """Bank search finds nothing by the news wording, only by the industry."""

    def search_bank_analytics(self, query):
        self.calls.append(("search_bank_analytics", query))
        return self.bank_results if query == INDUSTRY else []


# -------------------- four separate parts --------------------

def test_all_four_parts_land_in_their_own_claims_and_items():
    result = run(_request(), provider=Answers(labelled()))
    assert result.error is None
    insight = result.insight
    by_id = {c.claim_id: c for c in insight.claims}
    aid = insight.analysis_id
    assert by_id[f"{aid}.h"].text == insight.why_relevant.text == SAFE_PARTS["why"]
    assert by_id[f"{aid}.h.risk"].text == insight.risks[0].text == SAFE_PARTS["risk"]
    assert (by_id[f"{aid}.h.opportunity"].text == insight.opportunities[0].text
            == SAFE_PARTS["opportunity"])
    assert by_id[f"{aid}.h.action"].text == insight.possible_actions[0].text == SAFE_PARTS["action"]
    # No placeholder of the builder survives in a Live answer.
    texts = [insight.why_relevant.text, *(i.text for i in insight.risks),
             *(i.text for i in insight.opportunities), *(i.text for i in insight.possible_actions)]
    assert len(set(texts)) == 4
    assert all(i.epistemic_status == "hypothesis" for i in
               [*insight.risks, *insight.opportunities, *insight.possible_actions])


def test_mock_layout_is_unchanged():
    insight = run(_request(), llm_mode="mock").insight
    assert insight.opportunities == []
    assert not any(c.claim_id.startswith(f"{insight.analysis_id}.h.") for c in insight.claims)


@pytest.mark.parametrize("raw,reason", [
    ("Возможно изменение условий финансирования. Масштаб неизвестен.", "missing_parts"),
    ("\n".join(labelled().splitlines()[:3]), "missing_parts"),
    (labelled(risk=SAFE_PARTS["why"]), "duplicate_parts"),
    (labelled(action=SAFE_PARTS["risk"].upper()), "duplicate_parts"),
    (labelled(risk="Риск тот же. " + SAFE_PARTS["why"]), "duplicate_parts"),
    (labelled() + "\nРиск: Повторная строка с той же меткой.", "structured_response"),
    ("Вступление без метки.\n" + labelled(), "structured_response"),
    (labelled(opportunity="Возможность не видна, потому что"), "incomplete_response"),
])
def test_split_answer_rejects_broken_shapes(raw, reason):
    assert _split_answer(raw) == ({}, reason)


def test_split_answer_accepts_dash_and_multiline_parts():
    raw = (f"Почему важно — {SAFE_PARTS['why']}\nРиск: Может вырасти стоимость\n"
           "заёмных средств.\nВозможность: " + SAFE_PARTS["opportunity"]
           + "\nЧто проверить: " + SAFE_PARTS["action"])
    parts, rejection = _split_answer(raw)
    assert rejection is None
    assert parts["why"] == SAFE_PARTS["why"]
    assert parts["risk"] == "Может вырасти стоимость заёмных средств."


@pytest.mark.parametrize("role", ["ceo", "cfo"])
def test_check_step_is_asked_for_the_role(role):
    provider = Answers(labelled())
    assert run(industry_request(role), provider=provider).error is None
    prompt = provider.calls[0]["messages"][1]["content"]
    assert ACTION_FOCUS[role] in prompt
    other = "cfo" if role == "ceo" else "ceo"
    assert ACTION_FOCUS[other] not in prompt


# Phrases the model wrote in the Live QA of 26.10 beyond what the profile shows.
LIVE_OVERREACH = [
    ("рефинансировать долг", ("долг", "рефинансировать")),
    ("действующим лизингом", ("договор лизинга",)),
    ("к нашим кранам", ("оборудованием", "наши")),
]


@pytest.mark.parametrize("sample,rule_words", LIVE_OVERREACH)
@pytest.mark.parametrize("role", ["ceo", "cfo"])
def test_prompt_forbids_what_live_qa_saw_the_model_invent(sample, rule_words, role):
    provider = Answers(labelled())
    assert run(industry_request(role), provider=provider).error is None
    system = provider.calls[0]["messages"][0]["content"]
    assert PROFILE_LIMITS in system
    assert all(word in PROFILE_LIMITS for word in rule_words), sample
    assert "ФТС" in PROFILE_LIMITS and "экспортирует" in PROFILE_LIMITS
    # The retry carries the same rules.
    retry = Answers(labelled(risk=SAFE_PARTS["why"]), labelled())
    run(industry_request(role), provider=retry)
    assert PROFILE_LIMITS in retry.calls[1]["messages"][0]["content"]


# -------------------- one repeat with a fixed reason --------------------

def test_two_badly_formed_answers_end_with_a_failed_final_step():
    provider = Answers("Ответ без меток.", labelled(risk=SAFE_PARTS["why"]))
    result = run(_request(), provider=provider)
    assert result.insight is None and result.error.code == "llm_unusable_answer"
    assert len(provider.calls) == MAX_LLM_ATTEMPTS
    last = result.trace[-1]
    assert (last.phase, last.status, last.error_code) == (
        "finalization", "failed", "llm_unusable_answer")
    assert [t.step_index for t in result.trace] == list(range(len(result.trace)))
    assert sum(t.phase == "finalization" for t in result.trace) == 1


def test_repeated_parts_are_asked_again_and_the_second_answer_is_published():
    first = labelled(risk=SAFE_PARTS["why"])
    provider = Answers(first, labelled())
    result = run(_request(), provider=provider)
    assert result.error is None and len(provider.calls) == 2
    retry = provider.calls[1]["messages"]
    assert retry[:2] == provider.calls[0]["messages"]
    assert REJECTION_FEEDBACK["duplicate_parts"] in retry[-1]["content"]
    assert first not in str(retry)
    assert result.insight.risks[0].text == SAFE_PARTS["risk"]
    steps = [(t.tool_name, t.status) for t in result.trace]
    rejected = next(t for t in result.trace if t.tool_name == "llm_complete" and t.status == "failed")
    assert rejected.error_code == "llm_unusable_answer"
    assert rejected.summary == "Ответ модели AI непригоден: части ответа повторяют друг друга"
    assert steps.count(("llm_complete", "failed")) == 1
    assert steps.count(("llm_complete", "succeeded")) == 1
    assert any(t.phase == "planning" and "повторный запрос" in t.summary for t in result.trace)


def test_self_check_refusal_is_repeated_on_a_fresh_copy():
    bad = labelled(action=BANK_ASSERTIONS[0])
    provider = Answers(bad, labelled())
    result = run(_request(), provider=provider)
    assert result.error is None and len(provider.calls) == 2
    assert REJECTION_FEEDBACK["self_review"] in provider.calls[1]["messages"][-1]["content"]
    insight = result.insight
    # The first review removed the action claim; the published copy has all four.
    assert sum(c.kind == "ai_hypothesis" for c in insight.claims) == 4
    assert insight.possible_actions[0].text == SAFE_PARTS["action"]
    assert BANK_ASSERTIONS[0] not in str(insight) + str(result.trace)
    reviews = [t.status for t in result.trace if t.tool_name == "self_review"]
    assert reviews == ["failed", "succeeded"]


def test_provider_failure_is_not_repeated():
    class Failing:
        calls = 0

        def complete(self, **kwargs):
            Failing.calls += 1
            raise RuntimeError("network")

    result = run(_request(), provider=Failing())
    assert result.error.code == "llm_error" and Failing.calls == 1


# -------------------- plan and industry re-search --------------------

def test_plan_step_names_the_tools_and_the_reader():
    result = run(industry_request("ceo"), provider=Answers(labelled()))
    plan = next(t for t in result.trace if t.summary.startswith("План анализа"))
    assert plan.phase == "planning" and plan.status == "succeeded"
    for part in ("финансовые связи", "повторить поиск по отрасли", "генерального директора",
                 "почему важно, риск, возможность, что проверить", "один повторный запрос"):
        assert part in plan.summary
    mock_plan = next(t for t in run(_request(), llm_mode="mock").trace
                     if t.summary.startswith("План анализа"))
    assert "модели" not in mock_plan.summary
    # Without an industry in the profile the plan does not promise a re-search.
    assert "по отрасли" not in mock_plan.summary


@pytest.mark.parametrize("code", sorted(orchestrator.REJECTION_LABELS))
def test_trace_names_the_rejection_in_plain_words(code):
    label = orchestrator.REJECTION_LABELS[code]
    assert label and "_" not in label and code in REJECTION_FEEDBACK


def test_empty_bank_search_is_repeated_by_industry():
    tools = IndustryTools(bank_results=[{"evidence_id": "ev_1"}], evidence={"ev_1": reviewed("ev_1")})
    result = run(industry_request(), tools, provider=Answers(labelled()))
    assert result.error is None
    queries = [q for name, q in tools.calls if name == "search_bank_analytics"]
    assert len(queries) == 2 and queries[1] == INDUSTRY
    assert result.insight.bank_position.status == "supported"
    assert any("по отрасли" in t.summary for t in result.trace if t.phase == "planning")


def test_no_industry_search_without_industry_or_after_a_tool_error():
    tools = IndustryTools()
    run(_request(), tools, llm_mode="mock")
    assert len([c for c in tools.calls if c[0] == "search_bank_analytics"]) == 1

    class Broken(IndustryTools):
        def search_bank_analytics(self, query):
            self.calls.append(("search_bank_analytics", query))
            raise RuntimeError("db is locked")

    broken = Broken()
    result = run(industry_request(), broken, llm_mode="mock")
    assert len([c for c in broken.calls if c[0] == "search_bank_analytics"]) == 1
    assert any(t.error_code == "bank_search_unavailable" for t in result.trace)


def test_worst_path_keeps_the_final_step_within_the_bound():
    evidence = {f"ev_{i}": reviewed(f"ev_{i}") for i in range(1, 5)}
    tools = IndustryTools(
        graph_links=[{"edge_id": "edge_1", "payer_id": "U_DEMO_001", "beneficiary_id": "U_X",
                      "pay_amount": "1", "pay_count": 1, "record_count": 1,
                      "source": "payments_csv"}],
        bank_results=[{"evidence_id": key} for key in evidence], evidence=evidence)
    provider = Answers(labelled(why=BANK_ASSERTIONS[0]), labelled())
    result = run(industry_request(), tools, provider=provider)
    assert result.error is None and len(provider.calls) == MAX_LLM_ATTEMPTS
    assert len(result.trace) <= MAX_STEPS
    assert [t.step_index for t in result.trace] == list(range(len(result.trace)))
    last = result.trace[-1]
    assert last.phase == "finalization" and last.status == "succeeded"


# -------------------- server verification of the new parts --------------------

@pytest.mark.parametrize("field", ["opportunities", "possible_actions", "risks"])
def test_tampered_part_after_review_fails_completion(live_api, monkeypatch, field):
    client, _, body, _ = live_api
    actual_review = orchestrator.review_insight

    def tamper(insight, **kwargs):
        result = actual_review(insight, **kwargs)
        getattr(result, field)[0].text = "Синтетическая подмена после самопроверки."
        return result

    monkeypatch.setattr(orchestrator, "review_insight", tamper)
    aid = client.post("/api/v1/analyses", json=body).json()["analysis_id"]
    state = wait_terminal(client, aid)
    assert state.status == "failed" and state.insight is None
    assert state.error.code == "analysis_execution_failed"


def test_live_http_publishes_the_four_parts(live_api):
    client, _, body, calls = live_api
    aid = client.post("/api/v1/analyses", json=body).json()["analysis_id"]
    state = wait_terminal(client, aid)
    assert state.status == "completed", state.error
    stored = client.get(f"/api/v1/analyses/{aid}").json()["insight"]
    assert [i["text"] for i in stored["opportunities"]] == [SAFE_PARTS["opportunity"]]
    assert [i["text"] for i in stored["possible_actions"]] == [SAFE_PARTS["action"]]
    assert [i["text"] for i in stored["risks"]] == [SAFE_PARTS["risk"]]
