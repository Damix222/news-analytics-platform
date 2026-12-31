"""BANK-ACCEPT-01 CLI: a human acceptor approves or revokes one evidence_id at a time.

    python -m app.modules.bank_analytics.accept approve --registry R --index I \
        --journal J --pdf-dir P --evidence-id bank_ev_... --approver NAME --confirm

The registry is append-only and lives outside Git (directory 700, file 600).
There is deliberately no bulk "accept all PASS". Prints no private text.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import sys

from .accepted import (BINDING, EVIDENCE_ID, REGISTRY_FORMAT, accepted_evidence, latest,
                       parse_registry, source_row)
from .adapter import BankSearchAdapter
from .human_review import _atomic, _encoded, parse_journal
from .offline import BankIndexError, _outside_git, _text, content_checksum


def _sha_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def _locked(lock_path):
    if lock_path.is_symlink():
        raise BankIndexError('Registry lock must not be a symbolic link')
    with lock_path.open('a+b') as handle:
        os.chmod(lock_path, 0o600)
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _pdf_present(pdf_dir, pdf_sha256):
    root = Path(pdf_dir).resolve(strict=True)
    return any(p.suffix.lower() == '.pdf' and p.is_file() and not p.is_symlink()
               and _sha_file(p) == pdf_sha256 for p in root.iterdir())


def record(action, *, registry, index, journal, pdf_dir, evidence_id, approver, note='',
           confirmed=False, now=None):
    """Append one approve/revoke event and return the new registry SHA-256."""
    if confirmed is not True:
        raise BankIndexError('Explicit --confirm is required for every acceptance decision')
    if action not in ('approve', 'revoke'):
        raise BankIndexError('Action must be approve or revoke')
    if not isinstance(evidence_id, str) or EVIDENCE_ID.fullmatch(evidence_id) is None:
        raise BankIndexError('Exactly one full evidence_id (bank_ev_<64 hex>) is required')
    approver = _text(approver, 'approver', 120).strip()
    if not isinstance(note, str) or len(note) > 2000:
        raise BankIndexError('Note must be text of at most 2000 characters')
    registry = Path(registry).resolve()
    _outside_git(registry)
    if registry.is_symlink():
        raise BankIndexError('Registry must not be a symbolic link')
    registry.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(registry.parent, 0o700)
    index, journal = Path(index).resolve(strict=True), Path(journal).resolve(strict=True)
    with _locked(registry.parent / ('.' + registry.name + '.lock')):
        index_sha, journal_bytes = _sha_file(index), journal.read_bytes()
        journal_sha = hashlib.sha256(journal_bytes).hexdigest()
        if registry.exists():
            data = parse_registry(registry.read_bytes())
            if data['index_sha256'] != index_sha or data['qa_journal_sha256'] != journal_sha:
                raise BankIndexError('Registry is bound to another index/journal; start a new registry file')
        else:
            data = dict(format=REGISTRY_FORMAT, index_sha256=index_sha, qa_journal_sha256=journal_sha, events=[])
        current = latest(data['events']).get(evidence_id)
        if action == 'revoke':
            if current is None or current['action'] != 'approve':
                raise BankIndexError('Nothing to revoke: evidence is not currently approved')
            binding = {key: current[key] for key in ('qa_sequence', *BINDING)}
        else:
            if current is not None and current['action'] == 'approve':
                raise BankIndexError('Evidence is already approved')
            binding = _approvable(index, parse_journal(journal_bytes), evidence_id, pdf_dir)
        moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        event = dict(sequence=len(data['events']) + 1, action=action, evidence_id=evidence_id, **binding,
                     approver=approver, approved_at=moment.isoformat(), note=note)
        data = dict(data, events=[*data['events'], event])
        encoded = _encoded(data)
        parse_registry(encoded)
        if action == 'approve':
            # The exact runtime rule (all eligibility except the registry's own pinned SHA).
            granted = accepted_evidence(BankSearchAdapter(index), parse_journal(journal_bytes), data,
                                        {binding['pdf_sha256']})
            if evidence_id not in granted:
                raise BankIndexError('Evidence does not pass backend eligibility; nothing recorded')
        _atomic(registry, encoded)
        os.chmod(registry, 0o600)
        return hashlib.sha256(encoded).hexdigest()


def _approvable(index, journal, evidence_id, pdf_dir):
    """Only the latest human PASS of a public OCR/text-layer row may be approved."""
    event = latest(journal['history']).get(evidence_id)
    if event is None or event['status'] != 'PASS' or event.get('human_attestation') is not True:
        raise BankIndexError('Latest QA decision for this evidence is not an attested PASS')
    base = BankSearchAdapter(index).check_evidence(evidence_id)
    row = source_row(index, evidence_id)
    if base is None or base['review_status'] != 'unreviewed' or row is None:
        raise BankIndexError('Evidence is not a valid public OCR/text-layer row of this index')
    if (event.get('source_content_sha256') != row['content_sha256'] or event.get('pdf_sha256') != row['pdf_sha256']
            or content_checksum(dict(row, text=event.get('effective_text'))) != event.get('content_sha256')):
        raise BankIndexError('QA decision is stale or its effective text checksum does not match')
    if not _pdf_present(pdf_dir, row['pdf_sha256']):
        raise BankIndexError('Original PDF with the bound SHA-256 is not in --pdf-dir')
    return dict(qa_sequence=event['sequence'], content_sha256=event['content_sha256'],
                source_content_sha256=row['content_sha256'], pdf_sha256=row['pdf_sha256'])


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m app.modules.bank_analytics.accept',
                                     description='Approve or revoke one BANK evidence_id (append-only).')
    commands = parser.add_subparsers(dest='action', required=True)
    for action in ('approve', 'revoke'):
        command = commands.add_parser(action)
        for option in ('--registry', '--index', '--journal', '--evidence-id', '--approver'):
            command.add_argument(option, required=True)
        command.add_argument('--pdf-dir', required=action == 'approve')
        command.add_argument('--note', default='')
        command.add_argument('--confirm', action='store_true',
                             help='I personally decided this for exactly this evidence_id')
    args = parser.parse_args(argv)
    try:
        digest = record(args.action, registry=args.registry, index=args.index, journal=args.journal,
                        pdf_dir=args.pdf_dir, evidence_id=args.evidence_id, approver=args.approver,
                        note=args.note, confirmed=args.confirm)
    except (BankIndexError, OSError) as exc:
        print(f'Refused: {exc}', file=sys.stderr)
        return 1
    print(f'{args.action} recorded for {args.evidence_id}; BANK_ACCEPTED_REGISTRY_SHA256={digest}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
