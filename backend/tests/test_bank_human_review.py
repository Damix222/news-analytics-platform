"""Human review sidecar tests: all decisions use fabricated PDF/OCR data only."""
from contextlib import contextmanager
import json
import multiprocessing
import os
from queue import Empty
from pathlib import Path
import threading
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest
from app.modules.bank_analytics import offline as bank
from app.modules.bank_analytics.adapter import BankSearchAdapter
from app.modules.bank_analytics.human_review import HumanReviewStore, ATTESTATION
from app.modules.bank_analytics.review_server import ReviewHTTP, MAX_BODY
from test_bank_offline import packet, dump


@pytest.fixture
def qa(packet, tmp_path):
    originals = json.loads((packet/'qa_candidates.json').read_text())
    rows = []
    for i in range(10):
        row = dict(originals[i % 3], candidate_id=f'synthetic-human-{i}', chunk_index=i)
        if i < 3:
            row.update(extraction_method='manual_transcription', source_extraction='manual.json')
        rows.append(row)
    dump(packet/'manual.json', [dict(evidence_id=r['candidate_id'], extracted_text=r['extracted_text'],
                                   document_date=r['document_date'], page_number=1) for r in rows[:3]])
    dump(packet/'qa_candidates.json', rows)
    index = tmp_path/'synthetic-index.sqlite'
    bank.build_index(packet, index)
    return HumanReviewStore(index, packet, tmp_path/'human-qa')


def payload(qa, status='PASS', chunk=4, **updates):
    state = qa.state();row = next(r for r in state['candidates'] if r['chunk_index'] == chunk)
    result = dict(evidence_id=row['evidence_id'], content_sha256=row['content_sha256'],
                  source_snapshot=state['source_snapshot'], expected_revision=state['revision'],
                  status=status, reviewer='Synthetic reviewer', human_attestation=True,
                  comment='', corrected_text=row['effective_text'])
    result.update(updates)
    return result


def test_ten_pending_priority_and_no_fake_identity(qa):
    state = qa.state()
    assert len(state['candidates']) == 10
    assert [r['chunk_index'] for r in state['candidates']][:3] == [4, 3, 0]
    assert state['counts'] == dict(PASS=0, FIX=0, REJECT=0, PENDING=10)
    assert state['checked'] == 0 and state['history'] == [] and state['revision'] == 0
    assert all(r['reviewer'] is None and r['reviewed_at'] is None for r in state['candidates'])
    assert state['attestation'] == ATTESTATION


@pytest.mark.parametrize('update', [dict(human_attestation=False), dict(human_attestation='true'),
    dict(reviewer=''), dict(reviewer=' '), dict(expected_revision=True), dict(expected_revision=9),
    dict(source_snapshot='stale'), dict(content_sha256='wrong'), dict(status='AUTO'),
    dict(evidence_id='absent'), dict(corrected_text='new text')])
def test_invalid_pass_never_saved(qa, update):
    with pytest.raises(bank.BankIndexError):qa.save(payload(qa, **update))
    assert qa.state()['revision'] == 0 and qa.state()['counts']['PASS'] == 0


@pytest.mark.parametrize('status', ['FIX', 'REJECT'])
@pytest.mark.parametrize('comment', ['', ' '])
def test_reason_required(qa, status, comment):
    with pytest.raises(bank.BankIndexError):qa.save(payload(qa, status, comment=comment))
    assert qa.state()['revision'] == 0


def test_pass_bound_to_source_persists_but_never_updates_index(qa):
    index_before = qa.index.read_bytes()
    sources_before = {p: p.read_bytes() for p in qa.packet.iterdir() if p.is_file()}
    state = qa.save(payload(qa));event = state['history'][0]
    assert state['counts']['PASS'] == 1 and state['checked'] == 1
    for key in ('evidence_id', 'candidate_id', 'content_sha256', 'pdf_sha256', 'document_id',
                'page_number', 'chunk_index', 'original_text', 'corrected_text', 'status',
                'comment', 'reviewer', 'reviewed_at'):
        assert key in event
    assert event['reviewer'] == 'Synthetic reviewer' and event['human_attestation'] is True
    assert event['reviewed_at'].endswith('+00:00') and not event['production_reviewed']
    assert event['content_sha256'] == event['source_content_sha256']
    restarted = HumanReviewStore(qa.index, qa.packet, qa.root)
    assert restarted.state()['history'] == state['history']
    assert qa.index.read_bytes() == index_before
    assert all(p.read_bytes() == value for p, value in sources_before.items())
    assert BankSearchAdapter(qa.index).check_evidence(event['evidence_id'])['review_status'] == 'unreviewed'


def test_fix_invalidates_pass_and_requires_separate_confirmation(qa):
    first = qa.save(payload(qa))['history'][0]
    qa.save(payload(qa, 'FIX', corrected_text='Исправленная синтетическая строка 99', comment='Synthetic typo'))
    state = qa.state();row = state['candidates'][0]
    assert row['qa_status'] == 'FIX' and state['counts']['PASS'] == 0
    assert row['evidence_id'] == first['evidence_id'] and row['content_sha256'] != first['content_sha256']
    assert state['history'][-1]['prior_confirmation_invalidated']
    with pytest.raises(bank.BankIndexError):qa.save(payload(qa, human_attestation=False))
    qa.save(payload(qa))
    events = qa.state()['history']
    assert [e['status'] for e in events] == ['PASS', 'FIX', 'PASS']
    assert events[-1]['content_sha256'] == row['content_sha256']
    assert events[-1]['corrected_text'] == 'Исправленная синтетическая строка 99'
    assert len(list(qa.root.glob('human_review.backup-*.json'))) == 3


def test_fix_can_record_issue_without_a_ready_correction(qa):
    state = qa.save(payload(qa, 'FIX', comment='Need another careful comparison'))
    assert state['counts']['FIX'] == 1 and state['history'][0]['corrected_text'] is None


def test_manual_local_pass_keeps_truthful_method_and_is_not_dto(qa):
    before = qa.index.read_bytes()
    state = qa.save(payload(qa, chunk=0))
    row = next(r for r in state['candidates'] if r['chunk_index'] == 0)
    assert row['extraction_method'] == 'manual_transcription' and not row['public_dto_eligible']
    assert sum(not r['public_dto_eligible'] for r in state['candidates']) == 3
    assert row['qa_status'] == 'PASS' and row['source_review_status'] == 'unreviewed'
    assert BankSearchAdapter(qa.index).check_evidence(row['evidence_id']) is None
    assert qa.index.read_bytes() == before


def test_source_revision_change_invalidates_local_pass_without_deleting_history(qa):
    qa.save(payload(qa));before_history = qa.state()['history']
    rows = json.loads((qa.packet/'qa_candidates.json').read_text())
    for row in rows:row['document_title'] = 'Updated synthetic document title'
    dump(qa.packet/'qa_candidates.json', rows)
    bank.build_index(qa.packet, qa.index, rebuild=True)
    state = qa.state()
    assert state['counts']['PASS'] == 0 and state['counts']['PENDING'] == 10
    assert state['candidates'][0]['stale_decision'] and state['history'] == before_history


def test_two_tabs_cannot_overwrite_each_other(qa):
    stale = payload(qa)
    second = HumanReviewStore(qa.index, qa.packet, qa.root)
    qa.save(payload(qa, 'REJECT', comment='Synthetic rejection'))
    with pytest.raises(bank.BankIndexError):second.save(stale)
    assert second.state()['revision'] == 1


def test_pdf_changed_or_corpus_escape_is_rejected(qa, tmp_path):
    manifest = json.loads((qa.packet/'source_manifest.json').read_text())
    manifest['pdf']['name'] = '../outside.pdf'
    dump(qa.packet/'source_manifest.json', manifest)
    with pytest.raises(bank.BankIndexError):qa.state()


def test_pdf_sha_changed_stops_pass(qa):
    manifest = json.loads((qa.packet/'source_manifest.json').read_text())
    (qa.packet/manifest['pdf']['name']).write_bytes(b'changed synthetic PDF')
    with pytest.raises(bank.BankIndexError, match='checksum'):qa.save(payload(qa))
    assert json.loads(qa.path.read_text())['history'] == []


def test_preview_is_corpus_bound_cached_and_invalidated_with_pdf(qa, monkeypatch):
    from app.modules.bank_analytics import human_review
    eid = qa.state()['candidates'][0]['evidence_id']
    with pytest.raises(bank.BankIndexError):qa.page_png('not-an-id', 'unused-renderer')
    with pytest.raises(bank.BankIndexError):qa.page_png(eid, None)
    calls = []
    png = b'\x89PNG\r\n\x1a\nsynthetic-render-test'
    def renderer(command, **kwargs):
        calls.append(command)
        assert command[1:5] == ['-f', '1', '-l', '1']
        assert Path(command[-2]).parent == qa.packet
        Path(command[-1]).with_suffix('.png').write_bytes(png)
    monkeypatch.setattr(human_review.subprocess, 'run', renderer)
    assert qa.page_png(eid, 'local-renderer') == png
    assert qa.page_png(eid, 'local-renderer') == png and len(calls) == 1
    manifest = json.loads((qa.packet/'source_manifest.json').read_text())
    (qa.packet/manifest['pdf']['name']).write_bytes(b'changed synthetic PDF')
    with pytest.raises(bank.BankIndexError):qa.page_png(eid, 'local-renderer')


def test_journal_inside_git_rejected_and_corrupt_journal_preserved(qa, tmp_path):
    repo = tmp_path/'repo';repo.mkdir();(repo/'.git').mkdir()
    with pytest.raises(bank.BankIndexError):HumanReviewStore(qa.index, qa.packet, repo/'journal')
    qa.path.write_text('broken json')
    with pytest.raises(bank.BankIndexError):HumanReviewStore(qa.index, qa.packet, qa.root)
    assert qa.path.read_text() == 'broken json'


def test_export_is_human_sidecar_without_mutating_index_or_journal(qa):
    qa.save(payload(qa));index_before = qa.index.read_bytes();journal_before = qa.path.read_bytes()
    data = qa.export()
    assert data['history'][0]['status'] == 'PASS'
    assert data['production_reviewed'] is False and data['backend_acceptance_required'] is True
    assert data['counts']['PENDING'] == 9
    assert qa.index.read_bytes() == index_before and qa.path.read_bytes() == journal_before


@contextmanager
def http(qa):
    server = ReviewHTTP(qa, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
    def request(path, data=None, token=True, origin=None, **headers):
        if token:headers['X-Review-Token'] = server.token
        if data is not None:
            headers.update({'Content-Type': 'application/json', 'Origin': origin or server.origin})
        return urlopen(Request(server.origin+path, data=json.dumps(data).encode() if data is not None else None, headers=headers))
    try:yield server, request
    finally:server.shutdown();server.server_close();thread.join()


def test_http_pdf_form_and_private_qa_roundtrip(qa):
    before = qa.index.read_bytes()
    with http(qa) as (server, request):
        for route in ('/', '/review.js', '/review.css'):
            with request(route) as response:assert response.status == 200
        with request('/api/state') as response:state = json.load(response)
        assert state['total'] == 10 and state['counts']['PENDING'] == 10
        eid = state['candidates'][0]['evidence_id']
        manifest = json.loads((qa.packet/'source_manifest.json').read_text())
        with request('/source.pdf?evidence_id='+eid) as response:
            assert bank.sha(response.read()) == manifest['pdf']['sha256']
            assert response.headers['Content-Type'] == 'application/pdf'
            assert "frame-ancestors 'self'" in response.headers['Content-Security-Policy']
        with request('/api/decision', payload(qa)) as response:assert json.load(response)['counts']['PASS'] == 1
        with request('/api/export') as response:
            assert 'attachment' in response.headers['Content-Disposition']
            assert json.load(response)['production_reviewed'] is False
        with pytest.raises(HTTPError):request('/../../source_manifest.json')
        with pytest.raises(HTTPError):request('/source.pdf?evidence_id=../../outside')
    assert qa.index.read_bytes() == before


@pytest.mark.parametrize('route', ['/api/state', '/api/export', '/source.pdf?evidence_id=x'])
def test_private_http_requires_token(qa, route):
    with http(qa) as (_, request):
        with pytest.raises(HTTPError) as exc:request(route, token=False)
        assert exc.value.code == 403


def test_csrf_bad_host_and_oversized_payload_are_rejected(qa):
    with http(qa) as (server, request):
        with pytest.raises(HTTPError) as exc:request('/api/decision', payload(qa), origin='https://example.org')
        assert exc.value.code == 403
        with pytest.raises(HTTPError) as exc:request('/api/state', Host='example.org')
        assert exc.value.code == 403
        with pytest.raises(HTTPError) as exc:request('/api/decision', dict(comment='x'*(MAX_BODY+1)))
        assert exc.value.code == 400
    assert qa.state()['revision'] == 0


# Spawn on both OS families: each worker owns an independent store and descriptor.
def _save_in_process(index, packet_path, state_dir, decision, ready, start, attempted, results):
    try:
        store = HumanReviewStore(index, packet_path, state_dir)
        ready.set()
        if not start.wait(15):
            raise TimeoutError('Synthetic process was not started')
        attempted.set()
        try:
            store.save(decision)
        except bank.BankIndexError:
            results.put('stale')
        else:
            results.put('saved')
    except Exception as exc:
        results.put(type(exc).__name__)
        raise


def test_processes_serialize_save_and_preserve_history_and_backups(qa):
    context = multiprocessing.get_context('spawn')
    start = context.Event()
    results = context.Queue()
    ready = [context.Event(), context.Event()]
    attempted = [context.Event(), context.Event()]
    decision = payload(qa)
    index_before = qa.index.read_bytes()
    sources_before = {p: p.read_bytes() for p in qa.packet.iterdir() if p.is_file()}
    # Also exercise reopening an existing nonempty lock file at byte zero.
    qa.lock_path.write_bytes(b'synthetic lock padding')
    workers = [context.Process(target=_save_in_process,
        args=(qa.index, qa.packet, qa.root, decision, ready[i], start, attempted[i], results))
        for i in range(2)]
    try:
        for worker in workers:worker.start()
        assert all(event.wait(15) for event in ready)
        with qa._locked():
            start.set()
            assert all(event.wait(15) for event in attempted)
            # Neither process may write while a third descriptor owns the lock.
            with pytest.raises(Empty):results.get(timeout=0.5)
            assert qa.state()['history'] == []
        assert sorted(results.get(timeout=15) for _ in workers) == ['saved', 'stale']
        for worker in workers:
            worker.join(15)
            assert worker.exitcode == 0
        restarted = HumanReviewStore(qa.index, qa.packet, qa.root)
        first = restarted.state()['history']
        assert len(first) == 1 and first[0]['sequence'] == 1 and first[0]['status'] == 'PASS'
        # Rejected stale saves must not create backup files or rewrite history.
        backups = list(qa.root.glob('human_review.backup-*.json'))
        assert len(backups) == 1 and json.loads(backups[0].read_text(encoding='utf-8'))['history'] == []
        restarted.save(payload(restarted, 'REJECT', comment='Synthetic follow-up'))
        history = restarted.state()['history']
        assert [event['sequence'] for event in history] == [1, 2]
        assert [event['status'] for event in history] == ['PASS', 'REJECT']
        assert all(event['production_reviewed'] is False for event in history)
        backups = [json.loads(p.read_text(encoding='utf-8'))['history'] for p in qa.root.glob('human_review.backup-*.json')]
        assert sorted(len(history) for history in backups) == [0, 1]
        assert first in backups
        assert qa.index.read_bytes() == index_before
        assert all(p.read_bytes() == data for p, data in sources_before.items())
    finally:
        start.set()
        for worker in workers:
            if worker.pid is not None:
                if worker.is_alive():worker.terminate()
                worker.join(5)
                worker.close()
        results.close()
        results.join_thread()


def test_lock_released_after_exception_allows_another_process(qa):
    with pytest.raises(RuntimeError, match='Synthetic protected failure'):
        with qa._locked():
            raise RuntimeError('Synthetic protected failure')
    context = multiprocessing.get_context('spawn')
    ready, start, attempted = (context.Event() for _ in range(3))
    results = context.Queue()
    start.set()
    worker = context.Process(target=_save_in_process,
        args=(qa.index, qa.packet, qa.root, payload(qa), ready, start, attempted, results))
    try:
        worker.start()
        assert ready.wait(15)
        assert results.get(timeout=15) == 'saved'
        worker.join(15)
        assert worker.exitcode == 0
        assert qa.state()['revision'] == 1
    finally:
        if worker.pid is not None:
            if worker.is_alive():worker.terminate()
            worker.join(5)
            worker.close()
        results.close()
        results.join_thread()


def test_lock_acquisition_error_never_writes_without_lock(qa, monkeypatch):
    if os.name == 'nt':
        import msvcrt as locking_api
        operation = 'locking'
    else:
        import fcntl as locking_api
        operation = 'flock'
    def fail(*args):
        raise OSError('Synthetic lock acquisition failure')
    decision = payload(qa)
    journal_before = qa.path.read_bytes()
    index_before = qa.index.read_bytes()
    monkeypatch.setattr(locking_api, operation, fail)
    with pytest.raises(OSError, match='Synthetic lock acquisition failure'):
        qa.save(decision)
    assert qa.path.read_bytes() == journal_before
    assert qa.index.read_bytes() == index_before
    assert not list(qa.root.glob('human_review.backup-*.json'))
    assert qa.state()['history'] == []
