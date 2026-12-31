"""Review-layer regressions for PR #51: removed grounds never break the contract."""
from fastapi.testclient import TestClient
import pytest

from app.contracts import BusinessInsight, GraphHighlight
from app.main import create_app
from app.modules.ai import llm_provider, orchestrator
from app.modules.ai.review import UNGROUNDED_PLACEHOLDER, _drop_claim, _mask_numbers, review_insight
from test_ai_orchestrator import FakeTools, _request
from test_analysis_api import analysis_settings, HEADERS, wait_terminal
from test_analysis_review_fixes import Provider, _base_insight, _make_claim, _make_item, run
from support.llm_answers import labelled

# Plain prose without digits passes `_clean_hypothesis`; the review must then
# remove it as a model conclusion presented as the bank's stance. In the
# builder the only claim behind `risks` is this hypothesis.
BANK_VOICE_ANSWER = (
    "По мнению банка, условия финансирования компании ухудшатся. "
    "Масштаб изменений остаётся неподтверждённым."
)


@pytest.mark.parametrize("part", ["why", "risk", "opportunity", "action"])
def test_live_run_rejected_by_self_check_is_not_published_as_live(part):
    """Any one of the four lines speaking for the bank fails the whole answer
    after one repeat; the run fails closed, never 500."""
    provider = Provider(labelled(**{part: BANK_VOICE_ANSWER}))
    result = run(_request(), provider=provider)
    assert len(provider.calls) == orchestrator.MAX_LLM_ATTEMPTS
    assert result.insight is None
    assert result.error.code == "llm_unusable_answer"
    assert result.error.message == "LLM answer did not pass the self-check"
    assert BANK_VOICE_ANSWER not in str(result.trace) + str(result.error)
    assert result.trace[-1].status == "failed"


@pytest.fixture
def bank_voice_api(analysis_settings, monkeypatch):
    calls = []

    class FakeProvider:
        def complete(self, **kwargs):
            calls.append(kwargs)
            return labelled(risk=BANK_VOICE_ANSWER)

    monkeypatch.setattr(llm_provider, "build_provider_from_env", FakeProvider)
    settings = analysis_settings.model_copy(update={"analysis_execution_mode": "live"})
    with TestClient(create_app(settings), headers=HEADERS) as client:
        news = client.get("/api/v1/news", params={"company_id": "U_10101"}).json()["items"][0]["news"]
        yield client, {"company_id": "U_10101", "news_id": news["news_id"]}, calls


def test_http_live_path_fake_llm_reviewer_pydantic(bank_voice_api):
    """Fake LLM -> review_insight -> Pydantic -> HTTP: a fully rejected answer
    ends as a controlled `llm_unusable_answer`, not `completed`/live or a 500."""
    client, body, calls = bank_voice_api
    response = client.post("/api/v1/analyses", json=body)
    assert response.status_code == 202
    state = wait_terminal(client, response.json()["analysis_id"])
    assert len(calls) == orchestrator.MAX_LLM_ATTEMPTS
    assert state.status == "failed" and state.insight is None
    assert state.error.code == "llm_unusable_answer"
    stored = client.get(f"/api/v1/analyses/{state.analysis_id}")
    assert stored.status_code == 200 and stored.json()["insight"] is None
    trace = client.get(f"/api/v1/analyses/{state.analysis_id}/trace")
    assert BANK_VOICE_ANSWER not in stored.text + trace.text


def test_invalid_reviewed_insight_is_a_controlled_error(monkeypatch):
    secret = "Непубличный текст модели"

    def broken_review(insight, **_kwargs):
        insight.risks[0].text = secret
        insight.risks[0].claim_ids = []
        return insight

    monkeypatch.setattr(orchestrator, "review_insight", broken_review)
    result = run(_request(), provider=Provider(labelled()))
    assert result.insight is None
    assert result.error.code == "insufficient_context"
    assert secret not in str(result.error) + str(result.trace)
    assert result.trace[-1].status == "failed"


def test_drop_claim_removes_every_item_left_without_grounds():
    insight = _base_insight()
    insight.claims.append(_make_claim("x.pay", "payment_fact", "Платёж", ["payment:e1"]))
    insight.graph_highlights = [GraphHighlight(
        node_id="U2", attention="flagged",
        explanation=_make_item("x.g", "Связь", ["x.pay"], refs=["payment:e1"]),
    )]
    insight.opportunities = [_make_item("x.o", "Возможность", ["x.h"], refs=["news:n1"])]
    _drop_claim(insight, insight.claims[2])  # x.h: the only claim of risk/opportunity
    _drop_claim(insight, insight.claims[-1])  # x.pay: the only claim of the highlight
    assert insight.risks == [] and insight.opportunities == [] and insight.graph_highlights == []
    assert insight.why_relevant.claim_ids == ["x.e"]
    assert insight.why_relevant.source_refs == ["news:n1"]
    BusinessInsight.model_validate(insight.model_dump(mode="json"))


def test_review_with_removed_claims_returns_contract_valid_insight():
    insight = _base_insight()
    insight.claims[2].text = "Банк рекомендует сократить закупки"
    out = review_insight(insight, reviewed_evidence=set())
    assert out.risks == []
    assert out.why_relevant.text == UNGROUNDED_PLACEHOLDER
    BusinessInsight.model_validate(out.model_dump(mode="json"))


@pytest.mark.parametrize("text,leftovers", [
    ("Ущерб составит 5000000 рублей", ("5000000", "лей", "руб")),
    ("Рост составит 30 процентов, если условия сохранятся.", ("30", "ов", "процент")),
    ("Сумма 12 млн руб. уже учтена", ("12", "млн")),
])
def test_mask_numbers_removes_unit_as_a_whole_word(text, leftovers):
    masked = _mask_numbers(text)
    assert "неподтверждённое значение" in masked
    for word in masked.split():
        assert word.strip(",.") not in leftovers


def test_mask_numbers_keeps_sentence_punctuation():
    assert _mask_numbers("Ущерб 5000000 рублей, а рост 30 процентов.") == (
        "Ущерб неподтверждённое значение, а рост неподтверждённое значение."
    )


def _payment_risk_insight(text):
    insight = _base_insight()
    insight.claims.append(_make_claim("x.pay", "payment_fact", "Платёж", ["payment:e1"]))
    insight.risks[0].text = text
    insight.risks[0].claim_ids = ["x.pay"]
    insight.risks[0].source_refs = ["payment:e1"]
    insight.risks[0].epistemic_status = "supported"
    return insight


@pytest.mark.parametrize("text", [
    "Платёж доказывает причинение ущерба контрагенту.",
    "Платёж доказывает ущерб. Наблюдаемая платёжная связь не доказывает причину.",
    "Связь стабильна. Перевод вызвал ущерб компании! Это потому что платёж был крупным.",
    "Платёж доказывает зависимость от контрагента.",
])
def test_payment_damage_claim_is_removed_from_visible_text(text):
    out = review_insight(_payment_risk_insight(text), reviewed_evidence=set())
    risk = out.risks[0]
    visible = risk.text.lower()
    assert risk.epistemic_status == "hypothesis"
    assert visible.endswith("не доказывает ущерб и не подтверждает причинно-следственную связь.")
    without_notice = visible.removesuffix(
        "наблюдаемая платёжная связь не доказывает ущерб и не подтверждает "
        "причинно-следственную связь."
    )
    for term in ("доказыва", "ущерб", "вызвал", "потому что"):
        assert term not in without_notice
    assert risk.claim_ids == ["x.pay"] and risk.source_refs == ["payment:e1"]
    assert any("платёжная связь" in line.lower() for line in out.limitations)
    BusinessInsight.model_validate(out.model_dump(mode="json"))


def test_payment_observation_without_damage_wording_is_untouched():
    text = "Платёжная связь с контрагентом наблюдается. Её значение не оценено."
    out = review_insight(_payment_risk_insight(text), reviewed_evidence=set())
    assert out.risks[0].text == text
    assert out.risks[0].epistemic_status == "supported"


@pytest.mark.parametrize('text,retained', [
    ('Платёж доказывает ущерб контрагенту.', False),
    ('Платёж доказывает поставку товара.', False),
    ('Перевод вызвал ущерб компании.', False),
    ('Платёж не доказывает ущерб. Платёж доказывает убытки.', False),
    ('Платёжная связь не доказывает ущерб и не подтверждает причинно-следственную связь.', True),
    ('Масштаб ущерба не рассчитан.', True),
    ('Ущерб не доказан.', True),
    ('Платёж не является причиной ущерба.', True),
])
def test_payment_refs_on_ai_claim_are_reviewed_without_direct_payment_claim_id(text, retained):
    insight = _base_insight()
    hypothesis = next(c for c in insight.claims if c.kind == 'ai_hypothesis')
    hypothesis.text = text
    hypothesis.source_refs = sorted([*hypothesis.source_refs, 'payment:e1'])
    by_id = {c.claim_id: c for c in insight.claims}
    for linked in [insight.why_relevant, *insight.risks]:
        linked.source_refs = sorted({r for cid in linked.claim_ids for r in by_id[cid].source_refs})
    BusinessInsight.model_validate(insight.model_dump())
    result = review_insight(insight)
    assert any(c.claim_id == hypothesis.claim_id for c in result.claims) == retained
    if retained:
        assert next(c for c in result.claims if c.claim_id == hypothesis.claim_id).text == text
    BusinessInsight.model_validate(result.model_dump())
