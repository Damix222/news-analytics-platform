"""Independent PR #51 reviewer semantics; fake provider, synthetic runtime only."""
from threading import Event

import pytest
from app.contracts import BusinessInsight
from app.modules.ai import llm_provider, orchestrator
from app.modules.ai.review import _has_bank_voice, review_insight
from test_analysis_api import analysis_settings, wait_terminal  # noqa: F401
from test_analysis_live_http import live_api  # noqa: F401
from test_analysis_review_fixes import Provider as FakeProvider, _base_insight, run
from test_ai_orchestrator import _request
from support.llm_answers import SAFE_PARTS, labelled

BANK_UNKNOWN = [
    'Банк не гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Ни один банк не гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Позиция банка по событию не подтверждена.',
    'Позиция банка неизвестна.',
    'Позиция банка не найдена.',
    'Позиция банка пока не найдена.',
    'Это не позиция банка, а осторожная гипотеза.',
    'Нет позиции банка по событию.',
    # AGENT-AUDIT BUG-1: honest notices a Live model is asked to give.
    'Позиция банка по этому событию не подтверждена. Масштаб влияния на компанию неизвестен.',
    'Подтверждённая позиция банка по событию отсутствует.',
    'Позиция банка по событию пока неизвестна, данных недостаточно.',
    # #73 re-review: a negated "гарантия банка" is an honest notice.
    'Гарантии банка нет. Масштаб влияния неизвестен.',
    'Гарантия банка отсутствует. Масштаб влияния неизвестен.',
    'Гарантия Альфа-Банка не подтверждена. Масштаб влияния неизвестен.',
    'Без гарантии банка рост прибыли не подтверждён.',
    # The bank is not the subject of the promise here.
    'Ставки банка растут, поэтому компания обещает скидки. Масштаб влияния неизвестен.',
    'Ставки банка растут, а компания по нашим оценкам почти наверняка обещает скидки. Масштаб влияния неизвестен.',
    'Банк не всегда гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Банк по нашим данным никогда не обещает рост прибыли. Масштаб влияния неизвестен.',
]
BANK_ASSERTIONS = [
    'Банк гарантирует рост прибыли. Применимость события к компании неизвестна.',
    'Альфа-Банк гарантирует улучшение условий. Масштаб влияния неизвестен.',
    # #73 review: spacing, an inserted word and other guarantee wordings.
    'Банк  гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Банк\u00a0гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Банк, безусловно, гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Банки гарантируют рост прибыли. Масштаб влияния неизвестен.',
    'Банк обещает рост прибыли. Масштаб влияния неизвестен.',
    'Банк даёт гарантию роста прибыли. Масштаб влияния неизвестен.',
    'Гарантия банка: прибыль вырастет. Масштаб влияния неизвестен.',
    # #73 re-review: up to four words between the bank and the guarantee.
    'Банк с высокой вероятностью гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Банк в любом случае твёрдо гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Гарантия банка — прибыль вырастет. Масштаб влияния неизвестен.',
    # #73 second re-review: a "не" of another word and a longer gap in one clause.
    'Банк, не раздумывая, гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Банк по нашим оценкам почти наверняка гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Банк, судя по всему, в любом случае твёрдо гарантирует рост прибыли. Масштаб влияния неизвестен.',
    'Позиция банка по событию подтверждена.',
    'Не факт, банк считает, что условия ухудшатся.',
    'По мнению банка, компания не понесёт убытки.',
    'Позиция банка не найдена. Банк прогнозирует снижение спроса.',
    'Позиция банка неизвестна, но банк рекомендует сократить расходы.',
]
CATEGORICAL_LOSS = [
    'Компания понесёт убытки.',
    'Это неизбежно.',
    'Компания гарантированно потеряет деньги.',
    'Убытки неизбежны.',
    'Возможно снижение спроса, но компания гарантированно потеряет деньги.',
    'Масштаб неизвестен. Компания понесёт убытки.',
    # AGENT-AUDIT BUG-2 and the remaining guarantee wording.
    'Компания понесёт убытки из-за падения спроса. Это неизбежно.',
    'Убытки гарантированы.',
    'Падение спроса неминуемо приведёт к убыткам.',
    'Падение спроса приведёт к убыткам.',
    # #51 review: a hedge in one clause must not excuse a guarantee in another.
    'Компания может столкнуться с риском, а убытки гарантированы.',
    'Компания может понести убытки и гарантированно потеряет деньги.',
    'Возможно, спрос снизится, а убытки неизбежны.',
    'Возможно, спрос снизится, а компания понесёт убытки.',
    # A modal of one predicate does not soften another future verb after "и".
    'Компания может столкнуться с риском и понесёт убытки.',
    'Возможно, компания столкнётся с риском и понесёт убытки.',
    # "не может гарантировать" negates the guarantee; these still assert it.
    'Компания не только гарантированно потеряет деньги, но и не получит выручку.',
    'Компания может гарантированно потерять деньги.',
    'Банк гарантирует рост прибыли.',
]
CAUTIOUS = [
    'Компания может понести убытки. Масштаб влияния неизвестен.',
    'Если условия ухудшатся, компания понесёт убытки. Это условная гипотеза.',
    'Возможно, компания понесёт убытки.',
    'Нет доказательств, что компания понесёт убытки.',
    'Компания не понесёт убытки. Применимость новости не подтверждена.',
    'Убытки не доказаны. Масштаб влияния неизвестен.',
    'Это не неизбежно. Масштаб влияния неизвестен.',
    'Не исключено, что компания понесёт убытки.',
    'Отсутствие убытков не гарантировано. Масштаб влияния неизвестен.',
    'Падение спроса может привести к убыткам.',
    'Нет доказательств, что убытки неизбежны.',
    'Компания может сократить расходы и потерять выручку.',
    'Если спрос упадёт и ставки вырастут, компания понесёт убытки.',
    'Если спрос упадёт, компания столкнётся с риском и понесёт убытки.',
    'Банк не может гарантировать рост прибыли. Масштаб влияния неизвестен.',
]


@pytest.mark.parametrize('text,expected', [(t, False) for t in BANK_UNKNOWN] + [(t, True) for t in BANK_ASSERTIONS])
def test_bank_voice_negation_belongs_to_position(text, expected):
    assert _has_bank_voice(text) == expected


@pytest.mark.parametrize('text,accepted', [(t, False) for t in CATEGORICAL_LOSS] + [(t, True) for t in CAUTIOUS])
def test_categorical_loss_without_payment_fact(text, accepted):
    insight = _base_insight()
    assert not any(c.kind == 'payment_fact' for c in insight.claims)
    hypothesis = next(c for c in insight.claims if c.kind == 'ai_hypothesis')
    hypothesis.text = text
    insight.why_relevant.text = text
    insight.risks[0].text = text
    result = review_insight(insight)
    assert any(c.kind == 'ai_hypothesis' for c in result.claims) == accepted
    BusinessInsight.model_validate(result.model_dump())
    if not accepted:
        assert text not in str(result.model_dump())


PARTS = tuple(SAFE_PARTS)
# Answer part -> (claim id suffix, visible item) in a Live insight.
PART_PLACES = {
    'why': ('.h', lambda insight: insight.why_relevant),
    'risk': ('.h.risk', lambda insight: insight.risks[0]),
    'opportunity': ('.h.opportunity', lambda insight: insight.opportunities[0]),
    'action': ('.h.action', lambda insight: insight.possible_actions[0]),
}
SEMANTIC_CASES = ([(t, True) for t in BANK_UNKNOWN + CAUTIOUS]
                  + [(t, False) for t in BANK_ASSERTIONS + CATEGORICAL_LOSS])


@pytest.mark.parametrize('part', PARTS)
@pytest.mark.parametrize('answer,accepted', SEMANTIC_CASES)
def test_every_answer_part_passes_the_same_self_check(part, answer, accepted):
    # Bank voice, bank guarantees and categorical losses are judged in each of
    # the four lines on its own; one rejected line fails the whole answer.
    provider = FakeProvider(labelled(**{part: answer}))
    result = run(_request(), provider=provider)
    if accepted:
        assert result.error is None and len(provider.calls) == 1
        suffix, item = PART_PLACES[part]
        claim = next(c for c in result.insight.claims
                     if c.claim_id == result.insight.analysis_id + suffix)
        assert claim.text == item(result.insight).text == answer
    else:
        assert result.insight is None and result.error.code == 'llm_unusable_answer'
        assert len(provider.calls) == orchestrator.MAX_LLM_ATTEMPTS
        assert answer not in str(result.trace) + str(result.error)


@pytest.mark.parametrize('index,answer,accepted', [(i, *case) for i, case in enumerate(SEMANTIC_CASES)])
def test_reviewer_semantics_through_live_http(live_api, monkeypatch, index, answer, accepted):
    client, _, body, _ = live_api
    part = PARTS[index % len(PARTS)]  # Every line goes through HTTP; all lines are covered above.
    calls = []
    class Provider:
        def complete(self, **kwargs):
            calls.append(kwargs)
            return labelled(**{part: answer})
    monkeypatch.setattr(llm_provider, 'build_provider_from_env', Provider)
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    state = wait_terminal(client, aid)
    trace = client.get(f'/api/v1/analyses/{aid}/trace').json()
    assert state.llm_mode == 'live'
    if accepted:
        assert state.status == 'completed', state.error
        assert len(calls) == 1
        suffix, item = PART_PLACES[part]
        claim = next(c for c in state.insight.claims if c.claim_id == aid + suffix)
        assert claim.text == item(state.insight).text == answer
        assert claim.source_refs and claim.source_refs == sorted(set(claim.source_refs))
    else:
        assert state.status == 'failed' and state.insight is None
        assert state.error.code == 'llm_unusable_answer'
        assert len(calls) == orchestrator.MAX_LLM_ATTEMPTS
        assert answer not in str(state) + str(trace)


def test_review_is_visible_before_successful_finalization(live_api, monkeypatch):
    client, _, body, _ = live_api
    entered, release = Event(), Event()
    actual = orchestrator.review_insight
    def blocked(insight, **kwargs):
        entered.set()
        assert release.wait(20)
        return actual(insight, **kwargs)
    monkeypatch.setattr(orchestrator, 'review_insight', blocked)
    try:
        aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
        assert entered.wait(10)
        trace = client.get(f'/api/v1/analyses/{aid}/trace').json()['items']
        review = next(t for t in trace if t['tool_name'] == 'self_review')
        assert review['status'] == 'started' and review['finished_at'] is None
        assert not any(t['phase'] == 'finalization' and t['status'] == 'succeeded' for t in trace)
    finally:
        release.set()
    assert wait_terminal(client, aid).status == 'completed'
    items = client.get(f'/api/v1/analyses/{aid}/trace').json()['items']
    generated = next(t for t in items if t['tool_name'] == 'llm_complete')
    reviewed = next(t for t in items if t['tool_name'] == 'self_review')
    finalized = next(t for t in items if t['phase'] == 'finalization' and t['status'] == 'succeeded')
    verified = next(t for t in items if t['tool_name'] == 'verify_live_insight')
    assert generated['step_index'] < reviewed['step_index'] < finalized['step_index'] < verified['step_index']
    assert reviewed['status'] == verified['status'] == 'succeeded'


def test_rejected_review_has_no_successful_finalization(live_api, monkeypatch):
    client, _, body, _ = live_api
    class Provider:
        def complete(self, **kwargs): return labelled(risk=BANK_ASSERTIONS[0])
    monkeypatch.setattr(llm_provider, 'build_provider_from_env', Provider)
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    assert wait_terminal(client, aid).status == 'failed'
    items = client.get(f'/api/v1/analyses/{aid}/trace').json()['items']
    review = next(t for t in items if t['tool_name'] == 'self_review')
    assert review['status'] == 'failed' and review['error_code'] == 'llm_unusable_answer'
    assert not any(t['phase'] == 'finalization' and t['status'] == 'succeeded' for t in items)
