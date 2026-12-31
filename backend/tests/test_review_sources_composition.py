"""Local QA composition only: production repositories with synthetic data/fake LLM."""
from fastapi.testclient import TestClient
import pytest

from app.contracts import BusinessInsight
from app.main import create_app
from app.modules.ai import llm_provider, orchestrator
from app.modules.ai.review import review_insight, PAYMENT_NOTICE
from app.modules.analyses import service
from app.modules.analyses.bank_source import ConfiguredBankSource
from test_analysis_api import HEADERS, wait_terminal
from test_analysis_sources import source_api, graph_path, bank_path  # noqa: F401
from test_analysis_review_layer import BANK_VOICE_ANSWER
from test_analysis_review_fixes import _base_insight, _make_claim, _make_item
from support.llm_answers import labelled


@pytest.mark.parametrize('status', ['reviewed', 'unreviewed'])
def test_real_review_then_strict_verification_and_restart(source_api, monkeypatch, status):
    client, app, body, calls, catalog, index = source_api
    before = catalog.read_bytes(), index.read_bytes()
    raw = ConfiguredBankSource(index, app.state.settings.bank_index_expected_sha256).search_bank_analytics('ставка')[0]
    if status == 'reviewed':
        # Explicit synthetic accepted-source interface; never promote the real repository.
        class FakeAcceptedSource:
            def search_bank_analytics(self, query): return [raw]
            def check_evidence(self, key): return {**raw, 'review_status': 'reviewed'}
        app.state.bank_source = FakeAcceptedSource()
    events, observed = [], {}
    actual_review = orchestrator.review_insight
    actual_verify = service.verify_live_sources
    def reviewed(insight, **kwargs):
        events.append('review')
        observed['reviewed_ids'] = kwargs['reviewed_evidence']
        observed['before'] = insight.model_copy(deep=True)
        result = actual_review(insight, **kwargs)
        observed['after'] = result.model_copy(deep=True)
        return result
    def verified(*args, **kwargs):
        events.append('verify')
        return actual_verify(*args, **kwargs)
    monkeypatch.setattr(orchestrator, 'review_insight', reviewed)
    monkeypatch.setattr(service, 'verify_live_sources', verified)
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    state = wait_terminal(client, aid)
    assert state.status == 'completed', state.error
    assert events == ['review', 'verify'] and len(calls) == 1
    assert bool(observed['reviewed_ids']) == (status == 'reviewed')
    insight = state.insight
    BusinessInsight.model_validate(insight.model_dump())
    context = {r for c in insight.claims if c.kind in ('payment_fact', 'bank_analysis') for r in c.source_refs}
    assert any(c.kind == 'payment_fact' for c in insight.claims)
    assert all(context <= set(c.source_refs) for c in insight.claims if c.kind == 'ai_hypothesis')
    assert insight.bank_position.status == ('supported' if status == 'reviewed' else 'not_found')
    assert observed['after'].claims == observed['before'].claims
    assert set(observed['before'].limitations) <= set(observed['after'].limitations)
    trace = client.get(f'/api/v1/analyses/{aid}/trace').json()
    assert all(any(t['tool_name'] == name and t['status'] == 'succeeded' for t in trace['items'])
               for name in ['get_graph_links', 'search_bank_analytics', 'check_evidence', 'llm_complete'])
    assert before == (catalog.read_bytes(), index.read_bytes())
    client.__exit__(None, None, None)
    with TestClient(create_app(app.state.settings), headers=HEADERS) as restarted:
        assert restarted.get(f'/api/v1/analyses/{aid}').json() == state.model_dump(mode='json')
        assert restarted.get(f'/api/v1/analyses/{aid}/trace').json() == trace


def test_real_review_removes_all_hypotheses_before_verifier(source_api, monkeypatch):
    client, _, body, _, catalog, index = source_api
    before = catalog.read_bytes(), index.read_bytes()
    class Provider:
        def complete(self, **kwargs): return labelled(why=BANK_VOICE_ANSWER)
    monkeypatch.setattr(llm_provider, 'build_provider_from_env', Provider)
    actual_review = orchestrator.review_insight
    removed = []
    def reviewed(insight, **kwargs):
        assert any(c.kind == 'payment_fact' for c in insight.claims)
        result = actual_review(insight, **kwargs)
        removed.append(all(c.claim_id != f'{insight.analysis_id}.h' for c in result.claims))
        return result
    monkeypatch.setattr(orchestrator, 'review_insight', reviewed)
    monkeypatch.setattr(service, 'verify_live_sources', lambda *a, **k: pytest.fail('rejected answer reached completion verifier'))
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    state = wait_terminal(client, aid)
    # One removed line fails the answer: one repeat, then a controlled refusal.
    assert removed == [True] * orchestrator.MAX_LLM_ATTEMPTS
    assert state.status == 'failed' and state.insight is None
    assert state.error.code == 'llm_unusable_answer'
    trace = client.get(f'/api/v1/analyses/{aid}/trace').json()
    assert BANK_VOICE_ANSWER not in str(state) + str(trace)
    assert before == (catalog.read_bytes(), index.read_bytes())


def test_real_reviewer_changes_payment_prose_and_removes_one_unsupported_claim():
    # Public reviewer accepts this broader shape. It is NOT a claim that the
    # current single-hypothesis Live builder produces multiple hypotheses.
    insight = _base_insight()
    insight.claims.append(_make_claim('x.pay', 'payment_fact', 'Наблюдаемая связь', ['payment:e1']))
    insight.claims.append(_make_claim('x.extra', 'ai_hypothesis', BANK_VOICE_ANSWER, ['news:n1']))
    insight.risks[0].text = 'Платёж доказывает ущерб. Связь наблюдается.'
    insight.risks[0].claim_ids = ['x.pay']
    insight.risks[0].source_refs = ['payment:e1']
    insight.risks[0].epistemic_status = 'supported'
    insight.opportunities = [_make_item('x.extra.item', BANK_VOICE_ANSWER, ['x.extra'], refs=['news:n1'])]
    BusinessInsight.model_validate(insight.model_dump())
    result = review_insight(insight)
    assert any(c.claim_id == 'x.h' for c in result.claims)
    assert all(c.claim_id != 'x.extra' for c in result.claims)
    assert result.opportunities == []
    assert 'доказывает ущерб' not in result.risks[0].text.removesuffix(PAYMENT_NOTICE)
    assert result.risks[0].text.endswith(PAYMENT_NOTICE)
    assert result.risks[0].claim_ids == ['x.pay']
    assert result.risks[0].source_refs == ['payment:e1']
    BusinessInsight.model_validate(result.model_dump())


def test_post_review_tampering_still_fails_completion(source_api, monkeypatch):
    client, _, body, _, _, _ = source_api
    actual_review = orchestrator.review_insight
    def tamper(insight, **kwargs):
        result = actual_review(insight, **kwargs)
        result.possible_actions[0].text = 'Синтетическая подмена после reviewer.'
        return result
    monkeypatch.setattr(orchestrator, 'review_insight', tamper)
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    state = wait_terminal(client, aid)
    assert state.status == 'failed' and state.insight is None
    assert state.error.code == 'analysis_execution_failed'


@pytest.mark.parametrize('answer', [
    'Платёж доказывает ущерб контрагенту. Масштаб влияния неизвестен.',
    'Платёж доказывает поставку товара. Масштаб влияния неизвестен.',
    'Платёж доказывает зависимость от контрагента. Масштаб влияния неизвестен.',
    'Перевод вызвал ущерб компании. Масштаб влияния неизвестен.',
    'Платёж не доказывает ущерб. Платёж доказывает убытки.',
    'Платёж доказывает ущерб. Платёжная связь не доказывает причинность.',
])
def test_payment_grounded_llm_proof_is_rejected_before_verifier(source_api, monkeypatch, answer):
    client, _, body, _, catalog, index = source_api
    before = catalog.read_bytes(), index.read_bytes()
    class Provider:
        def complete(self, **kwargs): return labelled(risk=answer)
    monkeypatch.setattr(llm_provider, 'build_provider_from_env', Provider)
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    state = wait_terminal(client, aid)
    assert state.status == 'failed' and state.insight is None
    assert state.error.code == 'llm_unusable_answer'
    trace = client.get(f'/api/v1/analyses/{aid}/trace').json()
    assert ('self_review', 'failed') in [(t['tool_name'], t['status']) for t in trace['items']]
    assert answer not in str(state) + str(trace)
    assert before == (catalog.read_bytes(), index.read_bytes())


@pytest.mark.parametrize('answer', [
    'Условия финансирования могут измениться. Масштаб ущерба не рассчитан.',
    'Платёжная связь не доказывает ущерб и не подтверждает причинно-следственную связь. Масштаб влияния неизвестен.',
    'Платёж не является причиной ущерба. Масштаб влияния неизвестен.',
    'Ущерб не доказан. Применимость события неизвестна.',
    'Наблюдаемая связь не доказывает поставку. Влияние новости неизвестно.',
])
def test_payment_grounded_cautious_text_is_preserved(source_api, monkeypatch, answer):
    client, _, body, _, _, _ = source_api
    class Provider:
        def complete(self, **kwargs): return labelled(risk=answer)
    monkeypatch.setattr(llm_provider, 'build_provider_from_env', Provider)
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    state = wait_terminal(client, aid)
    assert state.status == 'completed', state.error
    risk = next(c for c in state.insight.claims if c.claim_id.endswith('.h.risk'))
    assert any(ref.startswith('payment:') for ref in risk.source_refs)
    assert risk.text == state.insight.risks[0].text == answer


@pytest.mark.parametrize('answer', [
    'Позиция банка по этому событию не подтверждена. Масштаб влияния на компанию неизвестен.',
    'Подтверждённая позиция банка по событию отсутствует. Масштаб влияния неизвестен.',
    'Условия финансирования могут измениться. Позиция банка неизвестна.',
])
def test_honest_bank_uncertainty_completes_with_visible_self_review(source_api, monkeypatch, answer):
    client, app, body, _, catalog, index = source_api
    before = catalog.read_bytes(), index.read_bytes()
    class Provider:
        def complete(self, **kwargs): return labelled(opportunity=answer)
    monkeypatch.setattr(llm_provider, 'build_provider_from_env', Provider)
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    state = wait_terminal(client, aid)
    assert state.status == 'completed', state.error
    assert state.insight.llm_mode == 'live'
    opportunity = next(c for c in state.insight.claims if c.claim_id.endswith('.h.opportunity'))
    assert opportunity.text == state.insight.opportunities[0].text == answer
    trace = client.get(f'/api/v1/analyses/{aid}/trace').json()
    steps = [(t['tool_name'], t['status']) for t in trace['items']]
    assert ('check_evidence', 'succeeded') in steps
    review = steps.index(('self_review', 'succeeded'))
    final = [i for i, t in enumerate(trace['items']) if t['phase'] == 'finalization']
    assert final and all(i > review for i in final)
    assert trace['items'][final[-1]]['status'] == 'succeeded'
    assert before == (catalog.read_bytes(), index.read_bytes())
    client.__exit__(None, None, None)
    with TestClient(create_app(app.state.settings), headers=HEADERS) as restarted:
        assert restarted.get(f'/api/v1/analyses/{aid}').json() == state.model_dump(mode='json')
        assert restarted.get(f'/api/v1/analyses/{aid}/trace').json() == trace


@pytest.mark.parametrize('answer', [
    'Компания понесёт убытки из-за падения спроса. Это неизбежно.',
    'Убытки гарантированы. Масштаб влияния неизвестен.',
    'Банк считает, что спрос восстановится. Масштаб влияния неизвестен.',
])
def test_categorical_loss_or_bank_voice_fails_with_failed_self_review(source_api, monkeypatch, answer):
    client, _, body, _, _, _ = source_api
    class Provider:
        def complete(self, **kwargs): return labelled(action=answer)
    monkeypatch.setattr(llm_provider, 'build_provider_from_env', Provider)
    aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
    state = wait_terminal(client, aid)
    assert state.status == 'failed' and state.insight is None
    assert state.error.code == 'llm_unusable_answer'
    trace = client.get(f'/api/v1/analyses/{aid}/trace').json()
    assert ('self_review', 'failed') in [(t['tool_name'], t['status']) for t in trace['items']]
    assert not any(t['phase'] == 'finalization' and t['status'] == 'succeeded' for t in trace['items'])
    assert answer not in str(state) + str(trace)
