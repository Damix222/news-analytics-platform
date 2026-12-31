"""Strict offline payment aggregation; no production catalog writes or CLI.

Use ``with aggregate_payments(source, work_dir=private_dir) as result:`` and
stream ``result.iter_links()`` into the future catalog staging transaction.
The result is available only after the entire source and control totals pass.
All staging files disappear on context exit, including consumer exceptions.
Amounts are Decimal; SQLite stores decimal strings, never REAL/SUM(TEXT).
"""
from __future__ import annotations

from contextlib import contextmanager
import csv
from decimal import Decimal, InvalidOperation, localcontext, MAX_EMAX, MIN_EMIN
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

if __package__:
    from .build_catalog import BuildError, COMPANY_ID, DECIMAL, validate_private_output
else:  # Future build_catalog.py CLI can import its sibling from scripts/.
    from build_catalog import BuildError, COMPANY_ID, DECIMAL, validate_private_output

HEADER = ("BENEFICIARY", "PAYER", "PAY_AMT", "PAY_CNT")
SQLITE_MAX = 2**63 - 1
EDGE_VERSION = "payments-v1"


class PaymentError(ValueError):
    """Safe diagnostic: code, logical record number and field, never raw data."""

    def __init__(self, code, record_number=None, field=None):
        self.code = code
        self.record_number = record_number
        self.field = field
        details = [code]
        if record_number is not None:
            details.append(f"record={record_number}")
        if field is not None:
            details.append(f"field={field}")
        super().__init__("payments: " + "; ".join(details))


def exact_add(left: Decimal, right: Decimal) -> Decimal:
    """Add nonnegative finite values independently of the caller's context.

    Precision spans every coefficient digit at the smaller exponent plus carry.
    Exponent limits and rounding/traps from a caller cannot truncate this sum.
    """
    exponent = min(left.as_tuple().exponent, right.as_tuple().exponent)
    width = max(len(value.as_tuple().digits) + value.as_tuple().exponent - exponent
                for value in (left, right))
    with localcontext() as ctx:
        ctx.prec = max(1, width + 1)
        ctx.Emax, ctx.Emin = MAX_EMAX, MIN_EMIN
        ctx.clamp = 0
        return left + right


def edge_id(payer_id: str, beneficiary_id: str) -> str:
    """v1 hashes UTF-8 compact JSON [version, payer, beneficiary], in that order."""
    payload = json.dumps([EDGE_VERSION, payer_id, beneficiary_id],
                         ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return EDGE_VERSION + "_" + hashlib.sha256(payload).hexdigest()


def _number(value, record, field):
    if not value or not DECIMAL.fullmatch(value):
        raise PaymentError("invalid_number", record, field)
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise PaymentError("invalid_number", record, field) from None
    if not number.is_finite():
        raise PaymentError("invalid_number", record, field)
    if number < 0:
        raise PaymentError("negative_value", record, field)
    if field == "PAY_CNT":
        if number != number.to_integral_value():
            raise PaymentError("non_integral_count", record, field)
        if number > SQLITE_MAX:
            raise PaymentError("count_overflow", record, field)
        return int(number)
    return number


def _private_directory(directory):
    directory = Path(directory)
    try:
        validate_private_output(directory, "payments workspace")
        # CAT-01 validates Git ancestry; also enforce this stage's OneDrive rule.
        absolute = directory.absolute()
        paths = [absolute]
        # Inspect resolved prefixes too: a junction followed by '..' can hide
        # a OneDrive ancestor in the final resolved destination.
        paths.extend(prefix.resolve(strict=True) for prefix in (absolute, *absolute.parents))
        sync_roots = [Path(value).resolve() for key, value in os.environ.items()
                      if key.casefold().startswith("onedrive") and value]
        for path in paths:
            if any(part.casefold().startswith("onedrive") for part in path.parts):
                raise PaymentError("workspace_in_onedrive")
            if any(path.is_relative_to(root) for root in sync_roots):
                raise PaymentError("workspace_in_onedrive")
        if not directory.is_dir():
            raise PaymentError("workspace_not_directory")
    except BuildError:
        raise PaymentError("unsafe_workspace") from None
    except (OSError, RuntimeError, ValueError) as exc:
        if isinstance(exc, PaymentError):
            raise
        raise PaymentError("workspace_unavailable") from None
    return directory


class PaymentResult:
    """Context-owned result; iter_links is ordered by the directed pair."""

    def __init__(self, connection, summary):
        self._connection = connection
        self._cursors = set()
        self.summary = summary

    def iter_links(self):
        if self._connection is None:
            raise PaymentError("result_closed")
        cursor = self._connection.execute(
            "SELECT payer_id, beneficiary_id, amount, pay_count, record_count "
            "FROM pairs ORDER BY payer_id, beneficiary_id")
        self._cursors.add(cursor)
        try:
            for payer, beneficiary, amount, count, records in cursor:
                yield {"edge_id": edge_id(payer, beneficiary), "payer_id": payer,
                       "beneficiary_id": beneficiary, "pay_amount": Decimal(amount),
                       "pay_count": count, "record_count": records,
                       "is_self_loop": payer == beneficiary}
        finally:
            if cursor in self._cursors:
                cursor.close()
                self._cursors.remove(cursor)

    def _close(self):
        # An abandoned generator can keep a SQLite statement/file open on Windows
        # even after connection.close(). Finalize every active cursor first.
        for cursor in self._cursors:
            cursor.close()
        self._cursors.clear()
        self._connection = None


def _calculate(connection, source, encoding, batch_size):
    connection.execute("PRAGMA temp_store=FILE")
    connection.execute("PRAGMA cache_size=-2048")
    connection.execute("PRAGMA journal_mode=DELETE")
    connection.execute("CREATE TABLE pairs (payer_id TEXT NOT NULL, "
                       "beneficiary_id TEXT NOT NULL, amount TEXT NOT NULL, "
                       "pay_count INTEGER NOT NULL, record_count INTEGER NOT NULL, "
                       "PRIMARY KEY(payer_id, beneficiary_id)) WITHOUT ROWID")
    # Full duplicates compare all four decoded CSV fields, without trimming or
    # numeric normalization. CSV quoting itself is not part of a logical record.
    # Direction remains part of the key. Values never leave this private staging DB.
    connection.execute("CREATE TABLE seen (payer TEXT, beneficiary TEXT, amount TEXT, "
                       "count TEXT, occurrences INTEGER NOT NULL, "
                       "PRIMARY KEY(payer, beneficiary, amount, count)) "
                       "WITHOUT ROWID")
    summary = dict(source_records=0, accepted_records=0, unique_pairs=0,
                   self_loop_records=0, self_loop_pairs=0, zero_amount_records=0,
                   zero_count_records=0,
                   repeated_pair_groups=0, repeated_pair_records=0,
                   repeated_pair_extra_records=0,
                   full_duplicate_groups=0, full_duplicate_records=0,
                   full_duplicate_extra_records=0,
                   source_pay_amount=Decimal(0), source_pay_count=0,
                   aggregated_pay_amount=Decimal(0), aggregated_pay_count=0,
                   record_count=0)
    record = 0
    try:
        with Path(source).open("r", encoding=encoding, errors="strict", newline="") as stream:
            reader = csv.reader(stream, delimiter=";", strict=True)
            header = next(reader, None)
            if header is None or len(header) != len(HEADER) or set(header) != set(HEADER):
                raise PaymentError("invalid_header")
            positions = [header.index(field) for field in HEADER]
            for record, row in enumerate(reader, 1):
                if len(row) != len(HEADER):
                    raise PaymentError("invalid_width", record)
                raw_fields = tuple(row[i] for i in positions)
                beneficiary, payer, amount_text, count_text = (value.strip() for value in raw_fields)
                for field, value in (("PAYER", payer), ("BENEFICIARY", beneficiary)):
                    if not COMPANY_ID.fullmatch(value):
                        raise PaymentError("invalid_id", record, field)
                amount = _number(amount_text, record, "PAY_AMT")
                count = _number(count_text, record, "PAY_CNT")
                previous = connection.execute(
                    "SELECT amount, pay_count, record_count FROM pairs "
                    "WHERE payer_id=? AND beneficiary_id=?", (payer, beneficiary)).fetchone()
                total_amount, total_count, records = amount, count, 1
                if previous is not None:
                    total_amount = exact_add(Decimal(previous[0]), amount)
                    total_count += previous[1]
                    records += previous[2]
                if total_count > SQLITE_MAX:
                    raise PaymentError("count_overflow", record, "PAY_CNT")
                if records > SQLITE_MAX:
                    raise PaymentError("record_count_overflow", record)
                connection.execute(
                    "INSERT INTO pairs VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(payer_id, beneficiary_id) DO UPDATE SET "
                    "amount=excluded.amount, pay_count=excluded.pay_count, "
                    "record_count=excluded.record_count",
                    (payer, beneficiary, str(total_amount), total_count, records))
                raw_beneficiary, raw_payer, raw_amount, raw_count = raw_fields
                connection.execute(
                    "INSERT INTO seen VALUES (?, ?, ?, ?, 1) "
                    "ON CONFLICT(payer, beneficiary, amount, count) DO UPDATE SET "
                    "occurrences=occurrences+1",
                    (raw_payer, raw_beneficiary, raw_amount, raw_count))
                summary["source_records"] += 1
                summary["accepted_records"] += 1
                summary["self_loop_records"] += payer == beneficiary
                summary["zero_amount_records"] += amount == 0
                summary["zero_count_records"] += count == 0
                summary["source_pay_amount"] = exact_add(summary["source_pay_amount"], amount)
                summary["source_pay_count"] += count
                if record % batch_size == 0:
                    connection.commit()
    except (UnicodeError, csv.Error):
        raise PaymentError("invalid_csv", record + 1) from None
    except LookupError:
        raise PaymentError("unknown_encoding") from None
    except OSError:
        raise PaymentError("source_unavailable") from None
    connection.commit()
    for payer, beneficiary, amount, count, records in connection.execute(
            "SELECT payer_id, beneficiary_id, amount, pay_count, record_count FROM pairs"):
        summary["unique_pairs"] += 1
        summary["self_loop_pairs"] += payer == beneficiary
        summary["aggregated_pay_amount"] = exact_add(summary["aggregated_pay_amount"], Decimal(amount))
        summary["aggregated_pay_count"] += count
        summary["record_count"] += records
        if records > 1:
            summary["repeated_pair_groups"] += 1
            summary["repeated_pair_records"] += records
            summary["repeated_pair_extra_records"] += records - 1
    for (occurrences,) in connection.execute("SELECT occurrences FROM seen WHERE occurrences > 1"):
        summary["full_duplicate_groups"] += 1
        summary["full_duplicate_records"] += occurrences
        summary["full_duplicate_extra_records"] += occurrences - 1
    if (summary["source_pay_amount"] != summary["aggregated_pay_amount"]
            or summary["source_pay_count"] != summary["aggregated_pay_count"]
            or summary["accepted_records"] != summary["record_count"]):
        raise PaymentError("totals_mismatch")
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise PaymentError("integrity_check_failed")
    return summary


@contextmanager
def aggregate_payments(source, *, work_dir, encoding="utf-8-sig", batch_size=5000):
    """Aggregate into a fresh private disk DB; yield only a fully checked result.

    work_dir must exist outside Git/OneDrive. Source is opened read-only. No
    profiles are needed. PAY_CNT per pair must fit SQLite signed INTEGER; the
    cross-pair QA count uses Python int and may exceed it. Every duplicate stays.
    Repeated pairs use trimmed IDs. Full duplicates require exact equality of all
    four decoded CSV fields: 1 and 1.0 differ, as does surrounding whitespace.
    Each category reports groups (multiplicity n > 1), participating records
    (sum n), and extra records beyond the first (sum n-1). These categories
    overlap and must not be added together. No duplicate is excluded from totals.
    Strict rejection of negatives is a temporary policy, not a business claim.
    """
    if type(batch_size) is not int or batch_size <= 0:
        raise PaymentError("invalid_batch_size")
    directory = _private_directory(work_dir)
    result = None
    try:
        temporary = tempfile.TemporaryDirectory(prefix="payments-", dir=directory)
    except OSError:
        raise PaymentError("workspace_unavailable") from None
    with temporary as staging:
        connection = None
        try:
            try:
                connection = sqlite3.connect(Path(staging) / "aggregation.sqlite")
                summary = _calculate(connection, source, encoding, batch_size)
            except sqlite3.Error:
                raise PaymentError("storage_error") from None
            result = PaymentResult(connection, summary)
            yield result
        finally:
            if result is not None:
                result._close()
            if connection is not None:
                connection.close()
