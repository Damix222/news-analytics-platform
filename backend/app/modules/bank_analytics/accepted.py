"""BANK-ACCEPT-01: explicit backend acceptance of human-QA'd OCR evidence.

A QA PASS alone is never `reviewed`. A fragment is accepted only when an
append-only registry (written by a human acceptor, outside Git) approves it and
the registry, the QA journal, the read-only index and the original PDF all bind
the same evidence revision and effective text. Anything else is not accepted.
"""
from contextlib import closing
from datetime import datetime
import json
import re

from app.contracts.bank import BankEvidence

from .offline import BankIndexError, _check, _readonly, _text, content_checksum

REGISTRY_FORMAT = 'bank-accepted-registry-v1'
EVIDENCE_ID = re.compile(r'bank_ev_[0-9a-f]{64}')
SHA256 = re.compile(r'[0-9a-f]{64}')
BINDING = ('content_sha256', 'source_content_sha256', 'pdf_sha256')
MAX_EVENTS = 10000
# Any change of these bound ids/metadata between QA and index invalidates the approval.
BOUND_METADATA = ('candidate_id', 'document_id', 'document_title', 'document_date',
                  'page_number', 'chunk_index', 'extraction_method')


def _sha(value):
    if not isinstance(value, str) or SHA256.fullmatch(value) is None:
        raise ValueError
    return value


def parse_registry(raw):
    """Validate the whole registry; an unknown or damaged format is never partially used."""
    try:
        data = json.loads(raw.decode('utf-8'))
        if set(data) != {'format', 'index_sha256', 'qa_journal_sha256', 'events'}:
            raise ValueError
        if data['format'] != REGISTRY_FORMAT or not isinstance(data['events'], list):
            raise ValueError
        _sha(data['index_sha256'])
        _sha(data['qa_journal_sha256'])
        if len(data['events']) > MAX_EVENTS:
            raise ValueError
        for sequence, event in enumerate(data['events'], 1):
            if not isinstance(event, dict) or type(event.get('sequence')) is not int:
                raise ValueError
            if event['sequence'] != sequence or event['action'] not in ('approve', 'revoke'):
                raise ValueError
            if not isinstance(event['evidence_id'], str) or EVIDENCE_ID.fullmatch(event['evidence_id']) is None:
                raise ValueError
            if type(event['qa_sequence']) is not int or event['qa_sequence'] < 1:
                raise ValueError
            for key in BINDING:
                _sha(event[key])
            _text(event['approver'], 'approver', 120)
            if datetime.fromisoformat(event['approved_at']).utcoffset() is None:
                raise ValueError
            if not isinstance(event['note'], str) or len(event['note']) > 2000:
                raise ValueError
        return data
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BankIndexError('Accepted registry is invalid; preserve it and restore a backup') from exc


def latest(events):
    """The decisive event per evidence id is the one with the highest sequence."""
    result = {}
    for event in sorted(events, key=lambda item: item['sequence']):
        result[event['evidence_id']] = event
    return result


def source_row(index, evidence_id):
    with closing(_readonly(index)) as connection:
        _check(connection)
        record = connection.execute('''SELECT c.*,d.document_title,d.document_date,
            d.pdf_sha256,d.page_count FROM bank_chunks c JOIN bank_documents d
            ON d.document_id=c.document_id WHERE c.evidence_id=?''', (evidence_id,)).fetchone()
    return None if record is None else dict(record)


def required_pdfs(index, registry):
    """PDF digests of current approvals that the index itself binds to; each must be present."""
    needed = set()
    for evidence_id, approval in latest(registry['events']).items():
        if approval['action'] == 'approve':
            row = source_row(index, evidence_id)
            if row is not None and row['pdf_sha256'] == approval['pdf_sha256']:
                needed.add(row['pdf_sha256'])
    return needed


def accepted_evidence(adapter, journal, registry, pdf_digests):
    """Map evidence_id -> reviewed BankEvidence payload for fully bound approvals only.

    `adapter` is the read-only BankSearchAdapter of the pinned index, `pdf_digests`
    the SHA-256 set of PDFs actually present in the configured PDF folder.
    """
    qa = latest(journal['history'])
    result = {}
    for evidence_id, approval in latest(registry['events']).items():
        if approval['action'] != 'approve':
            continue  # revoke removes the acceptance; history stays.
        event = qa.get(evidence_id)
        if (event is None or event['status'] != 'PASS' or event.get('human_attestation') is not True
                or event['sequence'] != approval['qa_sequence']
                or event.get('evidence_id') != evidence_id
                or any(event.get(key) != approval[key] for key in BINDING)):
            continue
        base = adapter.check_evidence(evidence_id)
        if base is None or base['review_status'] != 'unreviewed':
            continue  # manual_transcription, rejected or damaged rows are never promoted.
        row = source_row(adapter.search.path, evidence_id)
        if (row is None or row['content_sha256'] != approval['source_content_sha256']
                or row['pdf_sha256'] != approval['pdf_sha256']
                or row['extraction_method'] not in ('ocr', 'text_layer')
                or any(event.get(key) != row[key] for key in BOUND_METADATA)):
            continue
        text = event.get('effective_text')
        try:
            _text(text, 'effective text', 30000)
        except BankIndexError:
            continue
        if content_checksum(dict(row, text=text)) != approval['content_sha256']:
            continue
        if approval['pdf_sha256'] not in pdf_digests:
            continue
        payload = dict(base, text=text, review_status='reviewed')
        result[evidence_id] = BankEvidence.model_validate(payload).model_dump(mode='json')
    return result
