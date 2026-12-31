"""Read-only BANK-01 adapters with externally pinned file checksums.

ConfiguredBankSource never imports human QA: every candidate stays unreviewed.
AcceptedBankSource (BANK-ACCEPT-01, opt-in) promotes only registry-approved
evidence bound to the QA journal, index and PDF; everything else is unchanged.
"""
import hashlib
import hmac
from pathlib import Path
import sqlite3
from threading import Lock

from app.modules.analyses.tools import SourceUnavailable
from app.modules.bank_analytics.offline import SearchQueryError
from app.storage.catalog_validation import SHA256, file_identity, verify_checksum

SEARCH_LIMIT = 5  # The default OfflineBankSearch.search limit used by the base adapter.
MAX_PDFS = 50


class ConfiguredBankSource:
    def __init__(self, path: Path | None, expected_sha256: str | None):
        self._path, self._checksum = path, expected_sha256
        self._identity = None
        self._failed = False
        self._adapter = None
        self._lock = Lock()

    def _read(self, operation, *args):
        with self._lock:
            try:
                if self._failed or self._path is None:
                    raise SourceUnavailable
                identity = file_identity(self._path)
                if self._identity is None:
                    verify_checksum(self._path, self._checksum)
                    from app.modules.bank_analytics.adapter import BankSearchAdapter
                    self._adapter = BankSearchAdapter(self._path)
                elif identity != self._identity:
                    raise SourceUnavailable
                result = getattr(self._adapter, operation)(*args)
                if file_identity(self._path) != identity:
                    raise SourceUnavailable
                self._identity = identity
                return result
            except SearchQueryError:
                # An invalid/over-budget query does not invalidate a sound index.
                raise SourceUnavailable from None
            except Exception:
                self._failed = True
                raise SourceUnavailable from None

    def search_bank_analytics(self, query: str) -> list[dict]:
        return self._read("search_bank_analytics", query)

    def check_evidence(self, evidence_id: str) -> dict | None:
        return self._read("check_evidence", evidence_id)


def _digest(data: bytes, expected: str | None) -> None:
    if not isinstance(expected, str) or not SHA256.fullmatch(expected):
        raise SourceUnavailable
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected.lower()):
        raise SourceUnavailable


class AcceptedBankSource:
    """BANK-ACCEPT-01: reviewed only for registry-approved, fully bound evidence.

    Every file (index, QA journal, registry and each matched PDF) is pinned:
    checksums on first use, `file_identity` before and after every call, and any
    mismatch, damage or partial configuration makes the whole source sticky
    unavailable. Unaccepted evidence is exactly what the base adapter returns.
    """
    def __init__(self, index_path: Path | None, index_sha256: str | None,
                 registry_path: Path | None, registry_sha256: str | None,
                 journal_path: Path | None, journal_sha256: str | None,
                 pdf_dir: Path | None):
        self._index, self._index_sha = index_path, index_sha256
        self._registry, self._registry_sha = registry_path, registry_sha256
        self._journal, self._journal_sha = journal_path, journal_sha256
        self._pdf_dir = pdf_dir
        values = (index_path, index_sha256, registry_path, registry_sha256,
                  journal_path, journal_sha256, pdf_dir)
        self._failed = any(value is None for value in values)  # Partial config: fail closed.
        self._tracked: list[Path] = []
        self._identity = None
        self._adapter = None
        self._accepted: dict[str, dict] = {}
        self._fts = None
        self._lock = Lock()

    def _snapshot(self):
        return tuple(file_identity(path) for path in self._tracked)

    def _pdfs(self, needed: set[str]) -> tuple[list[Path], set[str]]:
        root = self._pdf_dir
        if not root.is_absolute() or not root.is_dir() or root.is_symlink():
            raise SourceUnavailable
        matched, digests = [], set()
        files = sorted(p for p in root.iterdir() if p.suffix.lower() == ".pdf")
        if len(files) > MAX_PDFS:
            raise SourceUnavailable
        for path in files:
            if path.is_symlink() or not path.is_file():
                continue
            before = file_identity(path)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if file_identity(path) != before:
                raise SourceUnavailable
            if digest in needed:
                matched.append(path)
                digests.add(digest)
        return matched, digests

    def _load(self):
        from app.modules.bank_analytics.accepted import (
            accepted_evidence, parse_registry, required_pdfs)
        from app.modules.bank_analytics.adapter import BankSearchAdapter
        from app.modules.bank_analytics.human_review import parse_journal

        core = [self._index, self._journal, self._registry]
        if any(not path.is_absolute() for path in core) or len({p.resolve() for p in core}) != 3:
            raise SourceUnavailable
        self._tracked = core
        before = self._snapshot()
        verify_checksum(self._index, self._index_sha)
        journal_bytes, registry_bytes = self._journal.read_bytes(), self._registry.read_bytes()
        _digest(journal_bytes, self._journal_sha)
        _digest(registry_bytes, self._registry_sha)
        registry = parse_registry(registry_bytes)
        journal = parse_journal(journal_bytes)
        # The registry must be bound to exactly the pinned index and journal.
        if (registry["index_sha256"] != self._index_sha.lower()
                or registry["qa_journal_sha256"] != self._journal_sha.lower()):
            raise SourceUnavailable
        adapter = BankSearchAdapter(self._index)
        needed = required_pdfs(self._index, registry)
        pdfs, digests = self._pdfs(needed)
        if needed - digests:
            raise SourceUnavailable  # An approved revision without its original PDF.
        accepted = accepted_evidence(adapter, journal, registry, digests)
        fts = sqlite3.connect(":memory:", check_same_thread=False)
        fts.execute("CREATE VIRTUAL TABLE accepted_fts USING fts5(evidence_id UNINDEXED, text, "
                    "tokenize='unicode61 remove_diacritics 2')")
        fts.executemany("INSERT INTO accepted_fts VALUES (?,?)",
                        sorted((key, item["text"]) for key, item in accepted.items()))
        if self._snapshot() != before:
            raise SourceUnavailable
        self._tracked = [*core, *pdfs]
        self._adapter, self._accepted, self._fts = adapter, accepted, fts
        return self._snapshot()

    def _read(self, operation, *args):
        with self._lock:
            try:
                if self._failed:
                    raise SourceUnavailable
                if self._identity is None:
                    identity = self._load()
                else:
                    identity = self._snapshot()
                    if identity != self._identity:
                        raise SourceUnavailable
                    # No cached acceptance: the registry and journal are re-hashed on every call.
                    _digest(self._registry.read_bytes(), self._registry_sha)
                    _digest(self._journal.read_bytes(), self._journal_sha)
                result = operation(*args)
                if self._snapshot() != identity:
                    raise SourceUnavailable
                self._identity = identity
                return result
            except SearchQueryError:
                # An invalid/over-budget query does not invalidate sound sources.
                raise SourceUnavailable from None
            except Exception:
                self._failed = True
                raise SourceUnavailable from None

    def _check(self, evidence_id):
        if isinstance(evidence_id, str) and evidence_id in self._accepted:
            return dict(self._accepted[evidence_id])
        return self._adapter.check_evidence(evidence_id)

    def _search(self, query):
        from app.modules.bank_analytics.adapter import KEYWORD_CANDIDATES
        from app.modules.bank_analytics.offline import keyword_matches, keyword_query
        keywords = keyword_query(query)
        if keywords is None:
            return []
        expression, stems = keywords
        steps = 0
        def bounded():
            nonlocal steps
            steps += 1
            return steps > 1000
        self._fts.set_progress_handler(bounded, 1000)
        try:
            ids = [row[0] for row in self._fts.execute(
                "SELECT evidence_id FROM accepted_fts WHERE accepted_fts MATCH ? "
                "ORDER BY bm25(accepted_fts), evidence_id LIMIT ?", (expression, KEYWORD_CANDIDATES))]
        except sqlite3.OperationalError as exc:
            raise SearchQueryError("Invalid or over-budget FTS5 expression") from exc
        finally:
            self._fts.set_progress_handler(None, 0)
        result = [checked for checked in map(self._check, ids)
                  if checked is not None and keyword_matches(stems, checked["text"])][:SEARCH_LIMIT]
        # Base hits match the original text; accepted ids are searched by effective text only.
        for hit in self._adapter.search_bank_analytics(query):
            if hit["evidence_id"] not in self._accepted:
                result.append(hit)
        unique = {}
        for item in result:
            unique.setdefault(item["evidence_id"], item)
        return list(unique.values())[:SEARCH_LIMIT]

    def search_bank_analytics(self, query: str) -> list[dict]:
        return self._read(self._search, query)

    def check_evidence(self, evidence_id: str) -> dict | None:
        return self._read(self._check, evidence_id)

    def accepted_count(self) -> int:
        """Pre-start verification for demo_up: a count only, never private text."""
        return self._read(lambda: len(self._accepted))
