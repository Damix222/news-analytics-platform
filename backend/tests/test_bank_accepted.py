"""BANK-ACCEPT-01: accepted registry and AcceptedBankSource on fabricated data only.

Synthetic PDF/OCR packet, synthetic QA decisions and synthetic approvals; no real
bank text, no private paths, no network and no Live LLM calls.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.api.dependencies import build_bank_source
from app.config import Settings, load_settings
from app.demo.news import demo_news
from app.main import create_app
from app.modules.ai import llm_provider
from app.modules.analyses.bank_source import AcceptedBankSource, ConfiguredBankSource
from app.modules.analyses.tools import SourceUnavailable
from app.modules.bank_analytics import accept as cli
from app.modules.bank_analytics import offline as bank
from app.modules.bank_analytics.accepted import REGISTRY_FORMAT, parse_registry
from app.modules.bank_analytics.adapter import BankSearchAdapter
from app.storage.news_runtime import NewsRuntimeRepository, initialize_runtime
from support.catalog_fixtures import checksum
from support.llm_answers import labelled
from test_analysis_api import HEADERS, wait_terminal
from test_bank_human_review import payload, qa  # noqa: F401 - fixtures
from test_bank_offline import packet  # noqa: F401 - fixture
from test_graph_repository import CENTER, graph_path  # noqa: F401 - fixture

CORRECTED = 'Исправленная синтетическая строка про депозиты.'
NOW = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def candidate(qa, chunk):
    return next(r for r in qa.state()['candidates'] if r['chunk_index'] == chunk)


@pytest.fixture
def reviewed(qa):
    """Chunks 3..9 are OCR, 0..2 manual. QA: PASS 4, FIX->PASS 5, PASS 6, FIX 7, REJECT 8, PASS 0."""
    qa.save(payload(qa, chunk=4))
    qa.save(payload(qa, 'FIX', chunk=5, corrected_text=CORRECTED, comment='Synthetic correction'))
    qa.save(payload(qa, chunk=5))
    qa.save(payload(qa, chunk=6))
    qa.save(payload(qa, 'FIX', chunk=7, comment='Synthetic open issue'))
    qa.save(payload(qa, 'REJECT', chunk=8, comment='Synthetic rejection'))
    qa.save(payload(qa, chunk=0))
    return qa


class Setup:
    def __init__(self, qa, root):
        self.qa, self.index, self.journal, self.pdf_dir = qa, qa.index, qa.path, qa.packet
        self.registry = root / 'accept' / 'accepted_registry.json'

    def approve(self, chunk, action='approve'):
        return cli.record(action, registry=self.registry, index=self.index, journal=self.journal,
                          pdf_dir=self.pdf_dir, evidence_id=candidate(self.qa, chunk)['evidence_id'],
                          approver='Synthetic acceptor', confirmed=True, now=NOW)

    def write(self, events, **binding):
        """A hand-made registry for cases the CLI deliberately refuses to create."""
        self.registry.parent.mkdir(mode=0o700, exist_ok=True)
        data = dict(format=REGISTRY_FORMAT, index_sha256=digest(self.index),
                    qa_journal_sha256=digest(self.journal), events=events)
        data.update(binding)
        self.registry.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def event(self, chunk, sequence=1, action='approve', qa_event=None, **updates):
        row = candidate(self.qa, chunk)
        qa_event = qa_event or next(e for e in reversed(self.qa.state()['history'])
                                    if e['evidence_id'] == row['evidence_id'])
        result = dict(sequence=sequence, action=action, evidence_id=row['evidence_id'],
                      qa_sequence=qa_event['sequence'], content_sha256=qa_event['content_sha256'],
                      source_content_sha256=qa_event['source_content_sha256'],
                      pdf_sha256=qa_event['pdf_sha256'], approver='Synthetic acceptor',
                      approved_at=NOW.isoformat(), note='')
        result.update(updates)
        return result

    def source(self, **overrides):
        pins = dict(index_sha256=self.index, registry_sha256=self.registry, journal_sha256=self.journal)
        values = dict(index_path=self.index, registry_path=self.registry,
                      journal_path=self.journal, pdf_dir=self.pdf_dir)
        values.update({key: digest(path) for key, path in pins.items() if key not in overrides})
        values.update(overrides)
        return AcceptedBankSource(**values)

    def id(self, chunk):
        return candidate(self.qa, chunk)['evidence_id']

    def snapshot(self):
        files = [self.index, self.journal, self.registry, *self.pdf_dir.iterdir()]
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files if p.is_file()}


@pytest.fixture
def setup(reviewed, tmp_path):
    return Setup(reviewed, tmp_path)


def test_approved_pass_is_reviewed_with_effective_text_and_sources_unchanged(setup):
    setup.approve(4)
    before = setup.snapshot()
    source = setup.source()
    evidence = source.check_evidence(setup.id(4))
    assert evidence['review_status'] == 'reviewed'
    assert evidence['text'] == candidate(setup.qa, 4)['effective_text']
    assert evidence['source_kind'] == 'bank_pdf' and evidence['extraction_method'] == 'ocr'
    hits = source.search_bank_analytics('ключевая ставка')
    assert hits[0] == evidence and len(hits) <= 5
    assert [h['evidence_id'] for h in hits].count(setup.id(4)) == 1
    assert {h['review_status'] for h in hits[1:]} == {'unreviewed'}
    assert source.accepted_count() == 1
    assert setup.snapshot() == before
    assert BankSearchAdapter(setup.index).check_evidence(setup.id(4))['review_status'] == 'unreviewed'


def test_fix_then_pass_serves_the_corrected_text_only(setup):
    setup.approve(5)
    source = setup.source()
    evidence = source.check_evidence(setup.id(5))
    assert evidence['review_status'] == 'reviewed' and evidence['text'] == CORRECTED
    assert source.search_bank_analytics('депозиты') == [evidence]
    # The original wording no longer matches the accepted id, nor leaks it as unreviewed.
    assert setup.id(5) not in {h['evidence_id'] for h in source.search_bank_analytics('транспорт')}


def test_pass_without_approval_stays_unreviewed(setup):
    setup.approve(4)
    source = setup.source()
    assert source.check_evidence(setup.id(6))['review_status'] == 'unreviewed'
    assert source.accepted_count() == 1


@pytest.mark.parametrize('chunk', [7, 8, 9])  # FIX, REJECT, PENDING
def test_approval_without_pass_stays_unreviewed(setup, chunk):
    history = setup.qa.state()['history']
    qa_event = next((e for e in history if e['evidence_id'] == setup.id(chunk)), history[0])
    setup.write([setup.event(chunk, qa_event=qa_event, content_sha256=candidate(setup.qa, chunk)['content_sha256'])])
    source = setup.source()
    assert source.check_evidence(setup.id(chunk))['review_status'] == 'unreviewed'
    assert source.accepted_count() == 0


def test_pass_followed_by_fix_is_not_reviewed(setup):
    old_pass = next(e for e in setup.qa.state()['history'] if e['evidence_id'] == setup.id(4))
    setup.qa.save(payload(setup.qa, 'FIX', chunk=4, comment='Synthetic second look'))
    setup.write([setup.event(4, qa_event=old_pass)])
    assert setup.source().check_evidence(setup.id(4))['review_status'] == 'unreviewed'


def test_revoke_after_approve_is_unreviewed(setup):
    setup.approve(4)
    assert setup.source().check_evidence(setup.id(4))['review_status'] == 'reviewed'
    setup.approve(4, 'revoke')
    events = parse_registry(setup.registry.read_bytes())['events']
    assert [e['action'] for e in events] == ['approve', 'revoke']
    source = setup.source()
    assert source.check_evidence(setup.id(4))['review_status'] == 'unreviewed'
    assert source.accepted_count() == 0
    setup.approve(4)  # Re-approval appends; history is never rewritten.
    assert setup.source().check_evidence(setup.id(4))['review_status'] == 'reviewed'


@pytest.mark.parametrize('field', ['qa_sequence', 'content_sha256', 'pdf_sha256', 'source_content_sha256'])
def test_binding_mismatch_is_unreviewed(setup, field):
    wrong = 99 if field == 'qa_sequence' else 'f' * 64
    setup.write([setup.event(4, **{field: wrong})])
    assert setup.source().check_evidence(setup.id(4))['review_status'] == 'unreviewed'


def test_manual_transcription_is_never_reviewed(setup):
    setup.write([setup.event(0)])  # Synthetic PASS on a manual row.
    source = setup.source()
    assert source.check_evidence(setup.id(0)) is None
    assert source.accepted_count() == 0
    with pytest.raises(bank.BankIndexError):
        setup.approve(0)


def _tamper(setup, target):
    if target == 'index':
        os.utime(setup.index)
    elif target == 'journal':
        setup.journal.write_bytes(setup.journal.read_bytes() + b' ')
    elif target == 'registry':
        setup.registry.write_bytes(setup.registry.read_bytes() + b' ')
    else:
        pdf = setup.pdf_dir / 'synthetic.pdf'
        pdf.write_bytes(pdf.read_bytes() + b'%synthetic tamper\n')


@pytest.mark.parametrize('target', ['index', 'journal', 'registry', 'pdf'])
def test_tampering_before_first_call_fails_closed(setup, target):
    setup.approve(4)
    evidence_id = setup.id(4)
    pins = dict(index_sha256=digest(setup.index), registry_sha256=digest(setup.registry),
                journal_sha256=digest(setup.journal))
    if target == 'index':
        bank_bytes = setup.index.read_bytes()
        setup.index.write_bytes(bank_bytes[:-1] + bytes([bank_bytes[-1] ^ 1]))
    else:
        _tamper(setup, target)
    source = setup.source(**pins)
    with pytest.raises(SourceUnavailable):
        source.check_evidence(evidence_id)


@pytest.mark.parametrize('target', ['index', 'journal', 'registry', 'pdf'])
def test_tampering_between_calls_is_sticky(setup, target):
    setup.approve(4)
    source, evidence_id = setup.source(), setup.id(4)
    assert source.check_evidence(evidence_id)['review_status'] == 'reviewed'
    before = setup.snapshot()
    _tamper(setup, target)
    with pytest.raises(SourceUnavailable):
        source.search_bank_analytics('ключевая ставка')
    for path, (data, _) in before.items():  # Restoring bytes does not clear the failure.
        path.write_bytes(data)
    with pytest.raises(SourceUnavailable):
        source.check_evidence(evidence_id)


@pytest.mark.parametrize('case', ['index_sha', 'journal_sha', 'registry_sha', 'broken_json', 'format',
                                  'bound_index', 'bound_journal', 'sequence', 'action', 'approved_at',
                                  'pdf_missing', 'same_file', 'relative'])
def test_invalid_configuration_or_registry_fails_closed(setup, case, tmp_path):
    setup.approve(4)
    overrides = {}
    if case.endswith('_sha'):
        overrides[{'index_sha': 'index_sha256', 'journal_sha': 'journal_sha256',
                   'registry_sha': 'registry_sha256'}[case]] = '0' * 64
    elif case == 'broken_json':
        setup.registry.write_text('{"format": "bank-accepted-registry-v1",', encoding='utf-8')
    elif case == 'format':
        setup.write([setup.event(4)], format='bank-accepted-registry-v0')
    elif case == 'bound_index':
        setup.write([setup.event(4)], index_sha256='0' * 64)
    elif case == 'bound_journal':
        setup.write([setup.event(4)], qa_journal_sha256='0' * 64)
    elif case == 'sequence':
        setup.write([setup.event(4, sequence=2)])
    elif case == 'action':
        setup.write([setup.event(4, action='approve_all')])
    elif case == 'approved_at':
        setup.write([setup.event(4, approved_at='2026-10-25T12:00:00')])
    elif case == 'pdf_missing':
        empty = tmp_path / 'empty-pdf-dir'
        empty.mkdir()
        overrides['pdf_dir'] = empty
    elif case == 'same_file':
        overrides.update(registry_path=setup.journal, registry_sha256=digest(setup.journal))
    else:
        overrides['pdf_dir'] = Path('relative-pdf-dir')
    source = setup.source(**overrides)
    with pytest.raises(SourceUnavailable):
        source.check_evidence(setup.id(4))
    with pytest.raises(SourceUnavailable):
        source.search_bank_analytics('ставка')


def test_invalid_query_does_not_disable_accepted_source(setup):
    setup.approve(4)
    source = setup.source()
    with pytest.raises(SourceUnavailable):
        source.search_bank_analytics('x' * 301)
    assert source.search_bank_analytics('ключевая ставка')[0]['review_status'] == 'reviewed'


def _settings(setup, **updates):
    values = dict(bank_index_path=setup.index, bank_index_expected_sha256=digest(setup.index),
                  bank_accepted_registry_path=setup.registry,
                  bank_accepted_registry_expected_sha256=digest(setup.registry),
                  bank_qa_journal_path=setup.journal, bank_qa_journal_expected_sha256=digest(setup.journal),
                  bank_pdf_dir=setup.pdf_dir)
    values.update(updates)
    return Settings(**values)


@pytest.mark.parametrize('missing', ['bank_accepted_registry_path', 'bank_accepted_registry_expected_sha256',
                                     'bank_qa_journal_path', 'bank_qa_journal_expected_sha256',
                                     'bank_pdf_dir', 'bank_index_path', 'bank_index_expected_sha256'])
def test_partial_accepted_configuration_fails_closed(setup, missing):
    setup.approve(4)
    source = build_bank_source(_settings(setup, **{missing: None}))
    assert isinstance(source, AcceptedBankSource)
    with pytest.raises(SourceUnavailable):
        source.check_evidence(setup.id(4))


def test_without_accepted_variables_main_source_is_unchanged(setup, monkeypatch):
    for name in ('BANK_ACCEPTED_REGISTRY_PATH', 'BANK_ACCEPTED_REGISTRY_SHA256', 'BANK_QA_JOURNAL_PATH',
                 'BANK_QA_JOURNAL_SHA256', 'BANK_PDF_DIR'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('BANK_INDEX_PATH', str(setup.index))
    monkeypatch.setenv('BANK_INDEX_EXPECTED_SHA256', digest(setup.index))
    settings = load_settings()
    assert not settings.bank_accepted_requested
    source = build_bank_source(settings)
    assert type(source) is ConfiguredBankSource
    assert source.check_evidence(setup.id(4))['review_status'] == 'unreviewed'


def test_environment_names(setup, monkeypatch):
    setup.approve(4)
    expected = _settings(setup)
    monkeypatch.setenv('BANK_INDEX_PATH', str(setup.index))
    monkeypatch.setenv('BANK_INDEX_EXPECTED_SHA256', digest(setup.index))
    monkeypatch.setenv('BANK_ACCEPTED_REGISTRY_PATH', str(setup.registry))
    monkeypatch.setenv('BANK_ACCEPTED_REGISTRY_SHA256', digest(setup.registry))
    monkeypatch.setenv('BANK_QA_JOURNAL_PATH', str(setup.journal))
    monkeypatch.setenv('BANK_QA_JOURNAL_SHA256', digest(setup.journal))
    monkeypatch.setenv('BANK_PDF_DIR', str(setup.pdf_dir))
    assert load_settings().model_dump() == {**Settings().model_dump(), **{
        key: value for key, value in expected.model_dump().items() if value is not None}}
    assert build_bank_source(load_settings()).check_evidence(setup.id(4))['review_status'] == 'reviewed'


# CLI: one evidence_id per call, explicit confirmation, outside Git only.


def _argv(setup, action, *extra, chunk=4):
    return [action, '--registry', str(setup.registry), '--index', str(setup.index), '--journal',
            str(setup.journal), '--pdf-dir', str(setup.pdf_dir), '--evidence-id', setup.id(chunk),
            '--approver', 'Synthetic acceptor', *extra]


def test_cli_approve_and_revoke_one_id(setup, capsys):
    assert cli.main(_argv(setup, 'approve', '--confirm')) == 0
    out = capsys.readouterr().out
    assert digest(setup.registry) in out and 'Синтетическ' not in out
    if os.name == 'posix':
        assert oct(setup.registry.stat().st_mode & 0o777) == '0o600'
        assert oct(setup.registry.parent.stat().st_mode & 0o777) == '0o700'
    else:
        # Windows uses inherited ACLs, not Unix mode bits.
        assert setup.registry.is_file() and setup.registry.parent.is_dir()
    assert cli.main(_argv(setup, 'approve', '--confirm')) == 1  # Already approved.
    assert cli.main(_argv(setup, 'revoke', '--confirm')) == 0
    assert cli.main(_argv(setup, 'revoke', '--confirm')) == 1  # Nothing left to revoke.
    events = parse_registry(setup.registry.read_bytes())['events']
    assert [(e['sequence'], e['action']) for e in events] == [(1, 'approve'), (2, 'revoke')]
    assert {e['evidence_id'] for e in events} == {setup.id(4)}


@pytest.mark.parametrize('chunk', [6, 7, 8, 9])  # Only chunk 6 is a valid PASS.
def test_cli_requires_confirmation_and_attested_pass(setup, chunk):
    assert cli.main(_argv(setup, 'approve', chunk=chunk)) == 1
    assert not setup.registry.exists()
    assert cli.main(_argv(setup, 'approve', '--confirm', chunk=chunk)) == (0 if chunk == 6 else 1)


@pytest.mark.parametrize('evidence', ['all', 'PASS', '*', 'bank_ev_' + 'a' * 63])
def test_cli_has_no_bulk_or_partial_id(setup, evidence):
    argv = _argv(setup, 'approve', '--confirm')
    argv[argv.index('--evidence-id') + 1] = evidence
    assert cli.main(argv) == 1 and not setup.registry.exists()
    two = _argv(setup, 'approve', '--confirm')
    two[two.index('--evidence-id') + 1] = setup.id(4) + ',' + setup.id(6)
    assert cli.main(two) == 1 and not setup.registry.exists()


def test_cli_refuses_inside_git_and_rebound_registry(setup, tmp_path):
    repo = tmp_path / 'synthetic-worktree'
    (repo / '.git').mkdir(parents=True)
    with pytest.raises(bank.BankIndexError):
        cli.record('approve', registry=repo / 'sub' / 'registry.json', index=setup.index,
                   journal=setup.journal, pdf_dir=setup.pdf_dir, evidence_id=setup.id(4),
                   approver='Synthetic acceptor', confirmed=True)
    assert not (repo / 'sub').exists()
    setup.approve(4)
    setup.qa.save(payload(setup.qa, chunk=9))  # Journal changes: the old registry is bound to the old one.
    with pytest.raises(bank.BankIndexError):
        setup.approve(9)


def test_cli_refuses_without_original_pdf(setup, tmp_path):
    empty = tmp_path / 'no-pdf'
    empty.mkdir()
    setup.pdf_dir = empty
    with pytest.raises(bank.BankIndexError):
        setup.approve(4)


# HTTP Live with a fake provider, real read-only sources and an accepted fragment.


@pytest.fixture
def accepted_api(setup, graph_path, tmp_path, monkeypatch):
    def start(title):
        runtime = tmp_path / f'runtime-{len(list(tmp_path.glob("runtime-*")))}.sqlite'
        initialize_runtime(runtime)
        news = demo_news(datetime.now(timezone.utc))[0].model_copy(update={'title': title, 'summary': None})
        NewsRuntimeRepository(runtime).save_many([news])
        settings = _settings(setup, demo_mode=True, catalog_db_path=graph_path,
                             catalog_expected_sha256=checksum(graph_path), runtime_db_path=runtime,
                             analysis_execution_mode='live')
        return settings, {'company_id': CENTER, 'news_id': news.news_id}
    calls = []
    class Provider:
        def complete(self, **kwargs):
            calls.append(kwargs)
            return labelled(why='Условия финансирования могут измениться. Масштаб влияния на компанию неизвестен.')
    monkeypatch.setattr(llm_provider, 'build_provider_from_env', Provider)
    setup.approve(4)
    return start, calls


def test_live_http_accepted_fragment_supports_bank_position(accepted_api, setup):
    start, calls = accepted_api
    settings, body = start('ключевая ставка')
    before = setup.snapshot()
    client = TestClient(create_app(settings), headers=HEADERS)
    with client:
        aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
        state = wait_terminal(client, aid)
        assert state.status == 'completed', state.error
        trace = client.get(f'/api/v1/analyses/{aid}/trace').json()
    position = state.insight.bank_position
    assert position.status == 'supported' and position.evidence_ids == [setup.id(4)]
    assert 'дата документа: 2026-10-23' in position.summary
    assert 'не подтверждённая позиция банка по данному событию' in position.summary
    bank_claims = [c for c in state.insight.claims if c.kind == 'bank_analysis']
    assert bank_claims and bank_claims[0].source_refs == [f'bank:{setup.id(4)}']
    assert candidate(setup.qa, 4)['effective_text'] in calls[0]['messages'][1]['content']
    assert not any(t['error_code'] == 'bank_search_unavailable' for t in trace['items'])
    with TestClient(create_app(settings), headers=HEADERS) as restarted:
        assert restarted.get(f'/api/v1/analyses/{aid}').json() == state.model_dump(mode='json')
        assert restarted.get(f'/api/v1/analyses/{aid}/trace').json() == trace
    assert setup.snapshot() == before


def test_live_http_without_relevant_fragment_is_not_found(accepted_api):
    start, _ = accepted_api
    settings, body = start('погода')
    with TestClient(create_app(settings), headers=HEADERS) as client:
        state = wait_terminal(client, client.post('/api/v1/analyses', json=body).json()['analysis_id'])
    assert state.status == 'completed', state.error
    assert state.insight.bank_position.status == 'not_found'
    assert not any(c.kind == 'bank_analysis' for c in state.insight.claims)


def test_live_http_tampered_registry_reports_unavailable(accepted_api, setup):
    start, _ = accepted_api
    settings, body = start('ключевая ставка')
    setup.registry.write_bytes(setup.registry.read_bytes() + b' ')
    with TestClient(create_app(settings), headers=HEADERS) as client:
        aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
        state = wait_terminal(client, aid)
        trace = client.get(f'/api/v1/analyses/{aid}/trace').json()
    assert state.status == 'completed' and state.insight.bank_position.status == 'not_found'
    assert any(t['error_code'] == 'bank_search_unavailable' for t in trace['items'])


def test_http_bank_evidence_serves_the_accepted_fragment_for_the_ui(accepted_api, setup):
    # The UI loads every bank_position source via GET /bank/evidence/{id} before showing it as confirmed.
    start, _ = accepted_api
    setup.approve(5)
    settings, body = start('ключевая ставка')  # registry pinned after both approvals
    before = setup.snapshot()
    with TestClient(create_app(settings), headers=HEADERS) as client:
        aid = client.post('/api/v1/analyses', json=body).json()['analysis_id']
        state = wait_terminal(client, aid)
        assert state.status == 'completed', state.error
        for evidence_id in state.insight.bank_position.evidence_ids:
            response = client.get(f'/api/v1/bank/evidence/{evidence_id}')
            assert response.status_code == 200
            assert response.json()['review_status'] == 'reviewed'
        corrected = client.get(f'/api/v1/bank/evidence/{setup.id(5)}').json()
        assert corrected['review_status'] == 'reviewed' and corrected['text'] == CORRECTED
        # PASS without approve (6), open FIX (7) and REJECT (8) never leave the server.
        for chunk in (6, 7, 8):
            assert client.get(f'/api/v1/bank/evidence/{setup.id(chunk)}').status_code == 404
        assert client.get('/api/v1/bank/evidence/bank_ev_' + '0' * 64).status_code == 404
        assert client.get('/api/v1/bank/evidence/not-an-id').status_code == 404
        assert TestClient(client.app).get(f'/api/v1/bank/evidence/{setup.id(4)}').status_code == 401
    assert setup.snapshot() == before


def test_http_bank_evidence_unavailable_source_is_503(accepted_api, setup):
    start, _ = accepted_api
    settings, _ = start('ключевая ставка')
    setup.registry.write_bytes(setup.registry.read_bytes() + b' ')
    with TestClient(create_app(settings), headers=HEADERS) as client:
        response = client.get(f'/api/v1/bank/evidence/{setup.id(4)}')
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'http_503'


def test_http_bank_evidence_hides_unreviewed_text_without_acceptance(setup):
    settings = Settings(demo_mode=True, bank_index_path=setup.index,
                        bank_index_expected_sha256=digest(setup.index))
    assert BankSearchAdapter(setup.index).check_evidence(setup.id(4))['review_status'] == 'unreviewed'
    with TestClient(create_app(settings), headers=HEADERS) as client:
        response = client.get(f'/api/v1/bank/evidence/{setup.id(4)}')
    assert response.status_code == 404 and 'text' not in response.text


def test_http_bank_evidence_without_bank_index_is_503(tmp_path):
    with TestClient(create_app(Settings(demo_mode=True)), headers=HEADERS) as client:
        assert client.get('/api/v1/bank/evidence/bank_ev_' + '0' * 64).status_code == 503


# Addendum 25.10 21:50: metadata binding, no restore without a new approve, no cache.


def _edit_journal(setup, evidence_id, **updates):
    data = json.loads(setup.journal.read_text(encoding='utf-8'))
    event = next(e for e in reversed(data['history']) if e['evidence_id'] == evidence_id)
    event.update(updates)
    setup.journal.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return event


@pytest.mark.parametrize('field,value', [
    ('candidate_id', 'synthetic-other'), ('document_id', 'bank_doc_' + 'c' * 64),
    ('document_title', 'Другой синтетический документ'), ('document_date', '2026-09-11'),
    ('page_number', 2), ('chunk_index', 99), ('extraction_method', 'text_layer')])
def test_bound_metadata_mismatch_is_unreviewed(setup, field, value):
    event = _edit_journal(setup, setup.id(4), **{field: value})
    setup.write([setup.event(4, qa_event=event)])
    source = setup.source()
    assert source.check_evidence(setup.id(4))['review_status'] == 'unreviewed'
    assert source.accepted_count() == 0


def test_new_pass_after_revoke_or_fix_restores_nothing(setup, tmp_path):
    setup.approve(4)
    old = parse_registry(setup.registry.read_bytes())['events'][0]
    setup.approve(4, 'revoke')
    revoked = parse_registry(setup.registry.read_bytes())['events']
    setup.qa.save(payload(setup.qa, 'FIX', chunk=4, comment='Synthetic second look'))
    setup.qa.save(payload(setup.qa, chunk=4))  # A fresh PASS of the same text.
    # The old registry is bound to the old journal: unavailable, never reviewed.
    with pytest.raises(SourceUnavailable):
        setup.source(journal_sha256=digest(setup.journal)).check_evidence(setup.id(4))
    # Re-bound by hand to the new journal: revoke still wins, the old approval does not carry over.
    setup.write(revoked)
    assert setup.source().check_evidence(setup.id(4))['review_status'] == 'unreviewed'
    setup.write([old])
    assert setup.source().check_evidence(setup.id(4))['review_status'] == 'unreviewed'
    # Only a new explicit approve, with the new qa_sequence, accepts it again.
    setup.registry = tmp_path / 'accept-v2' / 'accepted_registry.json'
    setup.approve(4)
    renewed = parse_registry(setup.registry.read_bytes())['events'][0]
    assert renewed['qa_sequence'] > old['qa_sequence']
    assert setup.source().check_evidence(setup.id(4))['review_status'] == 'reviewed'


def test_registry_missing_fails_closed(setup):
    setup.approve(4)
    pin = digest(setup.registry)
    setup.registry.unlink()
    with pytest.raises(SourceUnavailable):
        setup.source(registry_sha256=pin).check_evidence(setup.id(4))


@pytest.mark.parametrize('target', ['registry', 'journal'])
def test_same_size_rewrite_with_restored_mtime_is_not_cached(setup, target):
    setup.approve(4)
    source, evidence_id = setup.source(), setup.id(4)
    assert source.check_evidence(evidence_id)['review_status'] == 'reviewed'
    path = setup.registry if target == 'registry' else setup.journal
    data, info = path.read_bytes(), path.stat()
    path.write_bytes(data.replace(b'Synthetic', b'Synthetiq', 1))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    with pytest.raises(SourceUnavailable):
        source.check_evidence(evidence_id)


def test_cli_approve_records_utc_acceptor_and_rejects_metadata_mismatch(setup):
    setup.approve(4)
    event = parse_registry(setup.registry.read_bytes())['events'][0]
    assert event['approver'] == 'Synthetic acceptor' and event['approved_at'].endswith('+00:00')
    _edit_journal(setup, setup.id(6), document_title='Другой синтетический документ')
    setup.registry = setup.registry.with_name('second_registry.json')
    with pytest.raises(bank.BankIndexError):
        setup.approve(6)
    assert not setup.registry.exists()


def test_pass_fix_pass_with_old_approve_is_not_reviewed(setup):
    setup.approve(4)
    old = parse_registry(setup.registry.read_bytes())['events'][0]
    setup.qa.save(payload(setup.qa, 'FIX', chunk=4, comment='Synthetic second look'))
    setup.qa.save(payload(setup.qa, chunk=4))
    setup.write([old])  # Old approve, re-bound to the new journal by hand.
    source = setup.source()
    assert source.check_evidence(setup.id(4))['review_status'] == 'unreviewed'
    assert source.accepted_count() == 0


def test_accepted_fragment_is_found_by_a_news_text_in_other_word_forms(setup):
    setup.approve(5)
    source = setup.source()
    hits = source.search_bank_analytics('Ставки по депозитам: синтетические строки в новости Банка России')
    assert hits[0]['evidence_id'] == setup.id(5) and hits[0]['text'] == CORRECTED
    assert hits[0]['review_status'] == 'reviewed'


def test_accepted_search_does_not_count_one_word_twice(setup):
    setup.approve(5)
    source = setup.source()
    assert source.search_bank_analytics('строка строками коэффициент') == []
    assert source.search_bank_analytics('строка строками депозиты')[0]['evidence_id'] == setup.id(5)


@pytest.mark.parametrize('query', ['строками депозитами', 'строки депозитов', 'строку депозит'])
def test_accepted_search_finds_other_case_forms(setup, query):
    setup.approve(5)
    hits = setup.source().search_bank_analytics(query)
    assert hits and hits[0]['evidence_id'] == setup.id(5) and hits[0]['text'] == CORRECTED
