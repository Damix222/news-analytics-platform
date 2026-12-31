"""Read-only verification of CAT-01/CAT-02 schema v1 (DDL revision 2).

The schema description is a reader compatibility check, never a migration.
"""

from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3
import stat

from app.modules.errors import CatalogUnavailable

SHA256 = re.compile(r"[0-9a-fA-F]{64}")
# All supported releases retain schema v1; CAT-02 adds a required lookup index.
SUPPORTED_ETL_VERSIONS = frozenset({"0.4.0", "0.4.1", "0.5.0"})
PAYMENT_COUNTERS = (
    "source_records", "accepted_records", "unique_pairs", "source_pay_count",
    "aggregated_pay_count", "record_count", "self_loop_records", "self_loop_pairs",
    "zero_amount_records", "zero_count_records", "repeated_pair_groups",
    "repeated_pair_records", "repeated_pair_extra_records", "full_duplicate_groups",
    "full_duplicate_records", "full_duplicate_extra_records",
)
PRODUCT_COLUMNS = ("rko", "gar", "loa", "lea", "dep", "zpp", "factoring")
FLAG_COLUMNS = (*PRODUCT_COLUMNS, "fts_flag", "negative_mark", "is_large_business")
COMPANY_TEXT_COLUMNS = (
    "company_id", "group_id", "client_type", "okved_code", "okved_name",
    "revenue_amount", "city", "region", "employee_fns_band", "employee_spark_band",
    "fts_country_name", "org_type", "ownership_form", "company_age_band", "eco_stage",
    "warnings_json", "excluded_reason",
)
TABLE_COLUMNS = {
    "catalog_meta": {"key": "TEXT", "value": "TEXT"},
    "companies": {**dict.fromkeys(COMPANY_TEXT_COLUMNS, "TEXT"),
                  **dict.fromkeys((*FLAG_COLUMNS, "profile_complete"), "INTEGER")},
    "company_groups": {"group_id": "TEXT", "company_id": "TEXT"},
    "financial_links": {
        **dict.fromkeys(("edge_id", "payer_id", "beneficiary_id", "pay_amount"), "TEXT"),
        **dict.fromkeys(("pay_count", "record_count", "is_self_loop"), "INTEGER"),
    },
    "source_issues": dict.fromkeys(("issue_id", "source_file", "record_numbers",
                                   "entity_id", "field", "code", "message"), "TEXT"),
}
NOT_NULL = {
    "catalog_meta": {"value"},
    "companies": {"profile_complete", "warnings_json"},
    "company_groups": {"group_id", "company_id"},
    "financial_links": {"payer_id", "beneficiary_id", "pay_amount", "pay_count",
                        "record_count", "is_self_loop"},
    "source_issues": {"source_file", "record_numbers", "code", "message"},
}
PRIMARY_KEYS = {"catalog_meta": "key", "companies": "company_id",
                "financial_links": "edge_id", "source_issues": "issue_id"}


def file_identity(path: Path) -> tuple[int, ...]:
    """Cheap tamper/change guard. Sidecars cannot be covered by a main-file hash."""
    if not path.is_absolute():
        raise CatalogUnavailable
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise CatalogUnavailable
    if any(Path(f"{path}{suffix}").exists() for suffix in ("-wal", "-shm", "-journal")):
        raise CatalogUnavailable
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def verify_checksum(path: Path, expected: str | None) -> None:
    if not isinstance(expected, str) or not SHA256.fullmatch(expected):
        raise CatalogUnavailable
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if not hmac.compare_digest(digest.hexdigest(), expected.lower()):
        raise CatalogUnavailable


def string_array(value: str) -> list[str]:
    parsed = json.loads(value)
    if not isinstance(parsed, list) or any(type(item) is not str for item in parsed):
        raise CatalogUnavailable
    return parsed


def read_metadata(connection: sqlite3.Connection) -> dict[str, str]:
    rows = connection.execute("SELECT key, value FROM catalog_meta").fetchall()
    if any(type(key) is not str or type(value) is not str for key, value in rows):
        raise CatalogUnavailable
    meta = dict(rows)
    required = {"schema_version", "etl_version", "built_at", "source_companies_sha256",
                "source_companies_records", "payments_imported", "demo_ids",
                "provenance_records", "provenance_sha256"}
    if len(meta) != len(rows) or not required.issubset(meta):
        raise CatalogUnavailable
    if meta["schema_version"] != "1":
        raise CatalogUnavailable
    if meta["etl_version"] not in SUPPORTED_ETL_VERSIONS:
        raise CatalogUnavailable
    built_at = datetime.fromisoformat(meta["built_at"])
    if built_at.tzinfo is None or built_at.utcoffset() is None:
        raise CatalogUnavailable
    if not SHA256.fullmatch(meta["source_companies_sha256"]):
        raise CatalogUnavailable
    if not re.fullmatch(r"0|[1-9][0-9]*", meta["source_companies_records"]):
        raise CatalogUnavailable
    if meta["payments_imported"] not in ("false", "true"):
        raise CatalogUnavailable
    if not re.fullmatch(r"0|[1-9][0-9]*", meta["provenance_records"]):
        raise CatalogUnavailable
    if not SHA256.fullmatch(meta["provenance_sha256"]):
        raise CatalogUnavailable
    empty_hash = hashlib.sha256(b"").hexdigest()
    if (meta["provenance_records"] == "0") != (meta["provenance_sha256"].lower() == empty_hash):
        raise CatalogUnavailable
    ids = string_array(meta["demo_ids"])
    if len(ids) != len(set(ids)) or any(not re.fullmatch(r"U_[0-9]+", key) for key in ids):
        raise CatalogUnavailable
    if meta["etl_version"] == "0.5.0":
        if meta["payments_imported"] != "true":
            raise CatalogUnavailable
        _validate_payment_audit(meta)
    return meta


def _validate_payment_audit(meta: dict[str, str]) -> None:
    """Optional structural audit, not proof of operations or a replacement hash."""
    if "source_payments_sha256" in meta and not SHA256.fullmatch(meta["source_payments_sha256"]):
        raise CatalogUnavailable
    if "payments_edge_id_version" in meta and meta["payments_edge_id_version"] != "payments-v1":
        raise CatalogUnavailable
    values = {}
    for suffix in PAYMENT_COUNTERS:
        key = "payments_" + suffix
        if key in meta:
            if not re.fullmatch(r"0|[1-9][0-9]*", meta[key]):
                raise CatalogUnavailable
            values[suffix] = int(meta[key])
    for suffix in ("source_pay_amount", "aggregated_pay_amount"):
        key = "payments_" + suffix
        if key in meta:
            if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", meta[key]):
                raise CatalogUnavailable
            try:
                value = Decimal(meta[key])
            except InvalidOperation:
                raise CatalogUnavailable from None
            if not value.is_finite() or value < 0:
                raise CatalogUnavailable
            values[suffix] = value
    for left, right in (
        ("source_records", "accepted_records"), ("accepted_records", "record_count"),
        ("source_pay_count", "aggregated_pay_count"),
        ("source_pay_amount", "aggregated_pay_amount"),
    ):
        if left in values and right in values and values[left] != values[right]:
            raise CatalogUnavailable
    if ("self_loop_pairs" in values and "unique_pairs" in values
            and values["self_loop_pairs"] > values["unique_pairs"]):
        raise CatalogUnavailable
    for prefix in ("repeated_pair", "full_duplicate"):
        records, groups, extra = (prefix + suffix for suffix in ("_records", "_groups", "_extra_records"))
        if all(key in values for key in (records, groups, extra)):
            if values[records] != values[groups] + values[extra]:
                raise CatalogUnavailable


def _indexes(connection: sqlite3.Connection, table: str) -> dict:
    result = {}
    for row in connection.execute(f'PRAGMA index_list("{table}")').fetchall():
        # Index names originate in the file, so bind them rather than quote them.
        info = connection.execute(
            "SELECT * FROM pragma_index_xinfo(?) WHERE key=1 ORDER BY seqno", (row[1],)
        ).fetchall()
        # v1 uses ascending ordinary columns with exact BINARY ID matching.
        if any(item[1] < 0 or item[3] != 0 or item[4] != "BINARY" for item in info):
            raise CatalogUnavailable
        columns = tuple(item[2] for item in info)
        result[row[1]] = (columns, bool(row[2]), row[3], bool(row[4]))
    return result


def validate_schema(connection: sqlite3.Connection) -> dict[str, str]:
    tables = dict(connection.execute("SELECT name, type FROM sqlite_schema").fetchall())
    for table, columns in TABLE_COLUMNS.items():
        if tables.get(table) != "table":
            raise CatalogUnavailable
        ddl = connection.execute("SELECT sql FROM sqlite_schema WHERE name=?", (table,)).fetchone()[0]
        canonical = re.sub(r"\s+", "", ddl.lower())
        checks = []
        if table == "companies":
            checks = [f"check({key}in(0,1))" for key in (*FLAG_COLUMNS, "profile_complete")]
            checks.append("check(json_valid(warnings_json)andjson_type(warnings_json)='array')")
        elif table == "financial_links":
            checks = ["check(is_self_loopin(0,1))"]
        if any(check not in canonical for check in checks):
            raise CatalogUnavailable
        info = connection.execute(f'PRAGMA table_xinfo("{table}")').fetchall()
        if {row[1]: row[2].upper() for row in info} != columns or any(row[6] for row in info):
            raise CatalogUnavailable
        if {row[1] for row in info if row[3]} != NOT_NULL[table]:
            raise CatalogUnavailable
        if [row[1] for row in info if row[5]] != (
            [PRIMARY_KEYS[table]] if table in PRIMARY_KEYS else []
        ):
            raise CatalogUnavailable
        indexes = _indexes(connection, table)
        if table == "financial_links":
            financial_indexes = indexes
        if table in PRIMARY_KEYS and ((PRIMARY_KEYS[table],), True, "pk", False) not in indexes.values():
            raise CatalogUnavailable
        unique = {"company_groups": ("group_id", "company_id"),
                  "financial_links": ("payer_id", "beneficiary_id")}.get(table)
        if unique is not None and (unique, True, "u", False) not in indexes.values():
            raise CatalogUnavailable
        if table == "companies":
            for name, column in (("companies_group", "group_id"), ("companies_okved", "okved_code")):
                if indexes.get(name) != ((column,), False, "c", False):
                    raise CatalogUnavailable
    # Once per repository/file verification, never on every HTTP request.
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise CatalogUnavailable
    meta = read_metadata(connection)
    if meta["etl_version"] == "0.5.0" and financial_indexes.get("financial_links_beneficiary") != (
        ("beneficiary_id",), False, "c", False,
    ):
        raise CatalogUnavailable
    return meta
