"""Private human QA sidecar. The BANK v2 index and production statuses stay read-only."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .offline import (BankIndexError, _check, _file, _outside_git, _readonly,
                      _text, canonical, content_checksum, document_id, evidence_id, sha)

JOURNAL_FORMAT = 'bank-human-qa-v1'
ATTESTATION = 'Я лично сверила этот фрагмент с исходной страницей PDF, включая числа, даты, отрицания и контекст'
MAX_TEXT = 30000


def _atomic(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def parse_journal(raw):
    """Validate a whole journal; shared by the QA sidecar and backend acceptance."""
    try:
        data = json.loads(raw.decode('utf-8'))
        if data['format'] != JOURNAL_FORMAT or not isinstance(data['history'], list):
            raise ValueError
        for sequence, event in enumerate(data['history'], 1):
            if event['sequence'] != sequence or event['status'] not in ('PASS', 'FIX', 'REJECT'):
                raise ValueError
            _text(event['reviewer'], 'reviewer', 120)
            if datetime.fromisoformat(event['reviewed_at']).utcoffset() is None:
                raise ValueError
            if event['status'] == 'PASS' and event['human_attestation'] is not True:
                raise ValueError
            if event['status'] in ('FIX', 'REJECT') and not event['comment'].strip():
                raise ValueError
        return data
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BankIndexError('QA journal is invalid; preserve it and restore a backup') from exc


class HumanReviewStore:
    """Persist explicit local QA events, never update/import reviewed in SQLite.

    An event binds the PDF hash, source evidence checksum and effective text checksum.
    Changed source revisions hide an old decision as stale; the old event remains.
    """
    def __init__(self, index, packet, state_dir):
        self.index = Path(index).resolve(strict=True)
        self.packet = Path(packet).resolve(strict=True)
        self.root = Path(state_dir).resolve()
        _outside_git(self.root / 'human_review.json')
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / 'human_review.json'
        self.lock_path = self.root / '.human_review.lock'
        if self.path.is_symlink() or self.lock_path.is_symlink():
            raise BankIndexError('QA journal/lock must not be symbolic links')
        self._corpus()
        with self._locked():
            if not self.path.exists():
                _atomic(self.path, _encoded(dict(format=JOURNAL_FORMAT, history=[])))
            self._journal()

    @contextmanager
    def _locked(self):
        # Keep this file in place: every process must lock the same OS object.
        with self.lock_path.open('a+b') as handle:
            os.chmod(self.lock_path, 0o600)
            if os.name == 'nt':
                import msvcrt
                # Lock byte zero even for an empty file (the range may exceed EOF).
                handle.seek(0)
                # LK_LOCK retries for a bounded period, then raises on contention.
                # A failure propagates before yield; never write without the lock.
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

    def _journal(self):
        return parse_journal(self.path.read_bytes())

    def _corpus(self):
        """Only a manifest-bound PDF inside the configured packet can be served."""
        try:
            manifest = json.loads(_file(self.packet, 'source_manifest.json').read_text(encoding='utf-8'))
            pdf = _file(self.packet, manifest['pdf']['name'])
            pdf_digest = sha(pdf.read_bytes())
            if pdf_digest != manifest['pdf']['sha256']:
                raise BankIndexError('PDF checksum mismatch; review stopped')
            with closing(_readonly(self.index)) as connection:
                _check(connection)
                rows = [dict(row) for row in connection.execute('''
                    SELECT c.*,d.document_title,d.document_date,d.pdf_sha256,d.page_count,d.source_path
                    FROM bank_chunks c JOIN bank_documents d USING(document_id)
                    ORDER BY CASE c.chunk_index WHEN 4 THEN 0 WHEN 3 THEN 1 WHEN 0 THEN 2 ELSE 3 END,
                    c.document_id,c.page_number,c.chunk_index''')]
            if not rows or len(rows) > 10000:
                raise BankIndexError('Expected 1..10000 candidates')
            for row in rows:
                if (Path(row['source_path']).resolve() != pdf or row['pdf_sha256'] != pdf_digest
                    or row['document_id'] != document_id(pdf_digest)
                    or row['evidence_id'] != evidence_id(row['document_id'], row['page_number'], row['chunk_index'])
                    or not 1 <= row['page_number'] <= row['page_count']
                    or row['page_count'] != manifest['pdf']['page_count']
                    or row['source_reference'] != pdf.name + f"#page={row['page_number']}"
                    or row['content_sha256'] != content_checksum(row)):
                    raise BankIndexError('Candidate source identity/content does not match the PDF corpus')
            return rows, pdf
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, BankIndexError):
                raise
            raise BankIndexError('Invalid review corpus metadata') from exc

    def state(self):
        rows, _ = self._corpus()
        journal = self._journal()
        latest = {event['evidence_id']: event for event in journal['history']}
        candidates = []
        for row in rows:
            event = latest.get(row['evidence_id'])
            compatible = (event is not None and event['source_content_sha256'] == row['content_sha256']
                          and event['pdf_sha256'] == row['pdf_sha256'])
            text = event['effective_text'] if compatible else row['text']
            effective_checksum = content_checksum(dict(row, text=text))
            if compatible and event['content_sha256'] != effective_checksum:
                raise BankIndexError('Journal text checksum mismatch')
            provenance = json.loads(row['provenance_json'])
            candidates.append(dict(
                candidate_id=row['candidate_id'], evidence_id=row['evidence_id'],
                document_id=row['document_id'], document_title=row['document_title'],
                document_date=row['document_date'], page_number=row['page_number'], chunk_index=row['chunk_index'],
                extraction_method=row['extraction_method'], source_review_status=row['review_status'],
                original_text=row['text'], effective_text=text, content_sha256=effective_checksum,
                source_content_sha256=row['content_sha256'], pdf_sha256=row['pdf_sha256'],
                qa_status=event['status'] if compatible else 'PENDING',
                stale_decision=bool(event and not compatible),
                reviewer=event['reviewer'] if compatible else None,
                reviewed_at=event['reviewed_at'] if compatible else None,
                comment=event['comment'] if compatible else '',
                context=provenance.get('qa_context', {}),
                public_dto_eligible=row['extraction_method'] in ('ocr', 'text_layer')))
        counts = {status: sum(row['qa_status'] == status for row in candidates)
                  for status in ('PASS', 'FIX', 'REJECT', 'PENDING')}
        snapshot = sha(canonical([[r['evidence_id'], r['content_sha256'], r['pdf_sha256']] for r in rows]).encode())
        return dict(candidates=candidates, counts=counts, checked=len(candidates) - counts['PENDING'],
                    total=len(candidates), revision=len(journal['history']), source_snapshot=snapshot,
                    history=journal['history'], attestation=ATTESTATION,
                    notice='Локальный QA не изменяет review_status в SQLite. Приёмка backend выполняется Яриком.')

    def save(self, payload):
        if not isinstance(payload, dict):
            raise BankIndexError('One decision object is required')
        with self._locked():
            state = self.state()
            if (type(payload.get('expected_revision')) is not int
                or payload['expected_revision'] != state['revision']
                or payload.get('source_snapshot') != state['source_snapshot']):
                raise BankIndexError('Страница устарела. Обновите её перед сохранением.')
            row = next((r for r in state['candidates'] if r['evidence_id'] == payload.get('evidence_id')), None)
            if row is None or payload.get('content_sha256') != row['content_sha256']:
                raise BankIndexError('Содержимое изменилось. Обновите страницу.')
            reviewer = _text(payload.get('reviewer'), 'имя проверяющего', 120).strip()
            comment = payload.get('comment', '')
            if not isinstance(comment, str) or len(comment) > 10000:
                raise BankIndexError('Комментарий должен быть текстом до 10000 символов.')
            # Validate Unicode even for an optional empty comment.
            if comment:
                _text(comment, 'комментарий', 10000)
            text = _text(payload.get('corrected_text'), 'исправленный текст', MAX_TEXT)
            status = payload.get('status')
            if status not in ('PASS', 'FIX', 'REJECT'):
                raise BankIndexError('Выберите PASS, FIX или REJECT.')
            if status == 'PASS':
                if payload.get('human_attestation') is not True:
                    raise BankIndexError('Для PASS необходимо явно подтвердить личную сверку с PDF.')
                if text != row['effective_text']:
                    raise BankIndexError('Сначала сохраните правку как FIX, затем повторно сверьте её и выберите PASS.')
            elif not comment.strip():
                raise BankIndexError('Для FIX и REJECT нужен комментарий с причиной.')
            source_rows, _ = self._corpus()
            source = next(r for r in source_rows if r['evidence_id'] == row['evidence_id'])
            if source['content_sha256'] != row['source_content_sha256']:
                raise BankIndexError('Источник изменился во время сохранения; обновите страницу.')
            event = {key: row[key] for key in ('evidence_id', 'candidate_id', 'document_id', 'document_title',
                       'document_date', 'page_number', 'chunk_index', 'extraction_method', 'pdf_sha256',
                       'source_content_sha256', 'original_text')}
            event.update(sequence=state['revision'] + 1, content_sha256=content_checksum(dict(source, text=text)),
                         corrected_text=text if text != row['original_text'] else None, effective_text=text,
                         status=status, comment=comment, reviewer=reviewer,
                         reviewed_at=datetime.now(timezone.utc).isoformat(), human_attestation=status == 'PASS',
                         attestation_text=ATTESTATION if status == 'PASS' else None,
                         prior_confirmation_invalidated=row['qa_status'] == 'PASS' and status != 'PASS',
                         production_reviewed=False, backend_acceptance_required=True)
            journal = self._journal()
            # A private, unique backup precedes atomic replacement; no historical event is deleted.
            fd, backup = tempfile.mkstemp(prefix='human_review.backup-', suffix='.json', dir=self.root)
            with os.fdopen(fd, 'wb') as handle:
                handle.write(self.path.read_bytes())
            _atomic(self.path, _encoded(dict(format=JOURNAL_FORMAT, history=journal['history'] + [event])))
        return self.state()

    def pdf(self, evidence_id_value):
        rows, pdf = self._corpus()
        if not any(r['evidence_id'] == evidence_id_value for r in rows):
            raise BankIndexError('Unknown evidence')
        return pdf.read_bytes()

    def page_png(self, evidence_id_value, renderer):
        rows, pdf = self._corpus()
        row = next((r for r in rows if r['evidence_id'] == evidence_id_value), None)
        if row is None:
            raise BankIndexError('Unknown evidence')
        if not renderer:
            raise BankIndexError('Для встроенного изображения нужен локальный Poppler. Откройте оригинальный PDF по ссылке.')
        pages = self.root / 'pages'
        pages.mkdir(mode=0o700, exist_ok=True)
        cached = pages / f"{row['pdf_sha256']}-page-{row['page_number']}.png"
        if not cached.exists():
            with tempfile.TemporaryDirectory(prefix='.render-', dir=pages) as temporary:
                prefix = Path(temporary) / 'page'
                try:
                    subprocess.run([str(renderer), '-f', str(row['page_number']), '-l', str(row['page_number']),
                                    '-singlefile', '-scale-to', '2200', '-png', str(pdf), str(prefix)],
                                   check=True, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    image = prefix.with_suffix('.png')
                    if not image.read_bytes().startswith(b'\x89PNG\r\n\x1a\n') or sha(pdf.read_bytes()) != row['pdf_sha256']:
                        raise BankIndexError('Источник изменился или локальный рендер не создал PNG.')
                    os.chmod(image, 0o600)
                    os.replace(image, cached)
                except (subprocess.SubprocessError, OSError) as exc:
                    raise BankIndexError('Не удалось локально отобразить PDF. Откройте оригинал по ссылке.') from exc
        return cached.read_bytes()

    def export(self):
        state = self.state()
        return dict(format=JOURNAL_FORMAT, generated_at=datetime.now(timezone.utc).isoformat(),
                    counts=state['counts'], source_snapshot=state['source_snapshot'], history=state['history'],
                    production_reviewed=False, backend_acceptance_required=True,
                    instructions='Private QA sidecar only. Revalidate original PDF, source checksum and corrected text; do not import PASS as reviewed automatically.')
