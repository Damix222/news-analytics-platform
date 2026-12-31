"""Build catalog.sqlite from companies and optional directed payment CSV.

Only the Python standard library is used. Company-only ETL stays at 0.4.1;
optional payment import produces ETL 0.5.0, both with schema version 1.
The schema follows CATALOG_SCHEMA_PROPOSAL (rev. 2); profile_complete, warning codes
and texts follow the final QA rules of the ETL owner (22.10.2026).
"""
from __future__ import annotations

import argparse
import codecs
import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

SCHEMA_VERSION = "1"
ETL_VERSION = "0.4.1"
PAYMENTS_ETL_VERSION = "0.5.0"
SOURCE_FORMAT = "companies"

# Same column order as audit_csv.COMPANIES; a test guards against drift.
COMPANIES = (
    "SYNTHETIC_U ORG_TYPE OKFS_NAME COMPANY_AGE_YEARS_GRADATION ECO_MARK_LABEL "
    "MAINOKVED_CODE MAINOKVED_NAME NEGATIVEMARK AMOUNT_WORKERS_FNS_GRADATION "
    "AMOUNT_WORKERS_SPARK_GRADATION CL_TYPE CL_PRODUCT_RKO_MARK CL_PRODUCT_GAR_MARK "
    "CL_PRODUCT_LOA_MARK CL_PRODUCT_LEA_MARK CL_PRODUCT_DEP_MARK CL_PRODUCT_ZPP_MARK "
    "FTS_FLAG FTS_COUNTRY_NAME FACTORING_MARK REVENUE_COMPANY GROUP_ID CITY REGION"
).split()

# CSV column -> companies column. SYNTHETIC_U is the key and is handled separately.
COLUMN_MAP = {
    "GROUP_ID": "group_id",
    "CL_TYPE": "client_type",
    "MAINOKVED_CODE": "okved_code",
    "MAINOKVED_NAME": "okved_name",
    "REVENUE_COMPANY": "revenue_amount",
    "CITY": "city",
    "REGION": "region",
    "AMOUNT_WORKERS_FNS_GRADATION": "employee_fns_band",
    "AMOUNT_WORKERS_SPARK_GRADATION": "employee_spark_band",
    "CL_PRODUCT_RKO_MARK": "rko",
    "CL_PRODUCT_GAR_MARK": "gar",
    "CL_PRODUCT_LOA_MARK": "loa",
    "CL_PRODUCT_LEA_MARK": "lea",
    "CL_PRODUCT_DEP_MARK": "dep",
    "CL_PRODUCT_ZPP_MARK": "zpp",
    "FACTORING_MARK": "factoring",
    "FTS_FLAG": "fts_flag",
    "FTS_COUNTRY_NAME": "fts_country_name",
    "ORG_TYPE": "org_type",
    "OKFS_NAME": "ownership_form",
    "COMPANY_AGE_YEARS_GRADATION": "company_age_band",
    "ECO_MARK_LABEL": "eco_stage",
    # NEGATIVEMARK is stored as-is and is NOT an unreliability indicator.
    "NEGATIVEMARK": "negative_mark",
}
FLAGS = {c for c in COMPANIES if c.endswith("_MARK")} | {"FTS_FLAG"}

# Fields that must be present and valid for profile_complete = 1 (final QA rules, Anya,
# 22.10.2026). The rare SPARK band stays in the list: many profiles are expected to be
# incomplete. A flag value 0 is a known value, not a gap.
COMPLETENESS_FIELDS = (
    "GROUP_ID", "CL_TYPE", "MAINOKVED_CODE", "MAINOKVED_NAME", "REVENUE_COMPANY",
    "REGION", "CITY", "AMOUNT_WORKERS_FNS_GRADATION", "AMOUNT_WORKERS_SPARK_GRADATION",
    "FTS_FLAG",
    "CL_PRODUCT_RKO_MARK", "CL_PRODUCT_GAR_MARK", "CL_PRODUCT_LOA_MARK",
    "CL_PRODUCT_LEA_MARK", "CL_PRODUCT_DEP_MARK", "CL_PRODUCT_ZPP_MARK",
    "FACTORING_MARK",
)

# Current v0.2 backend rule on INDIVIDUAL revenue (RUB, 2025). This is not a group
# criterion: consolidated group revenue is absent from the CSV and is not computed.
LARGE_BUSINESS_THRESHOLD = Decimal("15000000000")
REVENUE_STUB = Decimal("1000")

COMPANY_ID = re.compile(r"U_[0-9]+")
PATTERNS = {
    "GROUP_ID": re.compile(r"group_[0-9]+(?:_[A-Za-z0-9]+)*"),
    "MAINOKVED_CODE": re.compile(r"[0-9]{2}(?:\.[0-9]{1,2}){0,2}"),
}
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

# Warning code -> exact text (final QA rules). The dict order is the tie-break order of
# codes on the same source field; fields themselves are ordered as in the CSV.
WARNINGS = {
    "identical_duplicate_rows": "SYNTHETIC_U: идентичные исходные записи; сформирован один профиль",
    "conflicting_source_records": ("SYNTHETIC_U: конфликтующие исходные записи; "
                                   "профиль исключён из персонализированного анализа"),
    "missing_value": "{field}: значение отсутствует",
    "invalid_flag": "{field}: некорректное значение; признак неизвестен",
    "invalid_format": "{field}: некорректный формат; значение неизвестно",
    "invalid_revenue": "REVENUE_COMPANY: некорректное или неконечное числовое значение; выручка неизвестна",
    "negative_revenue": "REVENUE_COMPANY: отрицательное значение; требуется проверка, значение сохранено",
    "revenue_placeholder_1000": "REVENUE_COMPANY: возможная техническая заглушка (1000); значение сохранено",
}
CODE_ORDER = {code: i for i, code in enumerate(WARNINGS)}
FIELD_ORDER = {c: i for i, c in enumerate(COMPANIES)}
EXCLUDED_CONFLICT = "conflicting_source_records"
# Codes whose original (untrimmed) source value goes to the private provenance sidecar.
# Negative revenue and the 1000 placeholder are stored in companies and are not repeated.
PROVENANCE_CODES = {"invalid_flag", "invalid_format", "invalid_revenue", "invalid_company_id"}

DDL = """
CREATE TABLE catalog_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE companies (
  company_id          TEXT PRIMARY KEY,
  group_id            TEXT,
  client_type         TEXT,
  okved_code          TEXT,
  okved_name          TEXT,
  revenue_amount      TEXT,
  is_large_business   INTEGER CHECK (is_large_business IN (0,1)),
  city TEXT, region TEXT,
  employee_fns_band TEXT, employee_spark_band TEXT,
  rko INTEGER CHECK (rko IN (0,1)), gar INTEGER CHECK (gar IN (0,1)), loa INTEGER CHECK (loa IN (0,1)),
  lea INTEGER CHECK (lea IN (0,1)), dep INTEGER CHECK (dep IN (0,1)), zpp INTEGER CHECK (zpp IN (0,1)),
  factoring INTEGER CHECK (factoring IN (0,1)),
  fts_flag INTEGER CHECK (fts_flag IN (0,1)),
  fts_country_name    TEXT,
  org_type TEXT, ownership_form TEXT, company_age_band TEXT, eco_stage TEXT,
  negative_mark INTEGER CHECK (negative_mark IN (0,1)),
  profile_complete    INTEGER NOT NULL CHECK (profile_complete IN (0,1)),
  warnings_json       TEXT NOT NULL CHECK (json_valid(warnings_json) AND json_type(warnings_json) = 'array'),
  excluded_reason     TEXT
);
CREATE INDEX companies_group ON companies(group_id);
CREATE INDEX companies_okved ON companies(okved_code);

CREATE TABLE company_groups (
  group_id   TEXT NOT NULL,
  company_id TEXT NOT NULL,
  UNIQUE (group_id, company_id)
);

CREATE TABLE financial_links (
  edge_id        TEXT PRIMARY KEY,
  payer_id       TEXT NOT NULL,
  beneficiary_id TEXT NOT NULL,
  pay_amount     TEXT NOT NULL,
  pay_count      INTEGER NOT NULL,
  record_count   INTEGER NOT NULL,
  is_self_loop   INTEGER NOT NULL CHECK (is_self_loop IN (0,1)),
  UNIQUE (payer_id, beneficiary_id)
);

CREATE TABLE source_issues (
  issue_id       TEXT PRIMARY KEY,
  source_file    TEXT NOT NULL,
  record_numbers TEXT NOT NULL,
  entity_id      TEXT,
  field          TEXT,
  code           TEXT NOT NULL,
  message        TEXT NOT NULL
);
"""

COMPANY_COLUMNS = ["company_id", *COLUMN_MAP.values(), "is_large_business",
                   "profile_complete", "warnings_json", "excluded_reason"]


class BuildError(Exception):
    """Safe user-facing error; never embeds source values."""


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def parse_flag(text):
    """Returns (value, status) with status in {"ok", "missing", "invalid"}."""
    if not text:
        return None, "missing"
    if text in {"0", "0.0"}:
        return 0, "ok"
    if text in {"1", "1.0"}:
        return 1, "ok"
    return None, "invalid"


def parse_revenue(text):
    """Finite Decimal or None; never goes through float."""
    if not text:
        return None, "missing"
    if not DECIMAL.fullmatch(text):
        return None, "invalid"
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None, "invalid"
    if not value.is_finite():
        return None, "invalid"
    return value, "ok"


class Issues:
    def __init__(self, source_file):
        self.source_file = source_file
        self.items = {}
        self.provenance = []

    def add(self, code, records, message, entity_id=None, field=None, raw=None):
        """raw: [(record_number, untrimmed value)] for the private provenance sidecar."""
        records = sorted(records)
        key = packed([code, records, entity_id, field])
        issue_id = "iss_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
        self.items[issue_id] = (issue_id, self.source_file, packed(records),
                                entity_id, field, code, message)
        for record, value in raw or ():
            self.provenance.append((issue_id, record, field, value, code))


def finish_warnings(company_id, found, entries, issues):
    """found: (field, code) pairs. Records each as an issue; returns ordered, unique texts."""
    records = [n for n, _, _ in entries]
    ordered = sorted(set(found), key=lambda fc: (FIELD_ORDER[fc[0]], CODE_ORDER[fc[1]]))
    texts = []
    for field, code in ordered:
        text = WARNINGS[code].format(field=field)
        # Only unparseable values go to provenance; stored or empty values do not.
        raw = [(n, r[field]) for n, _, r in entries] if code in PROVENANCE_CODES else None
        issues.add(code, records, text, company_id, field, raw)
        texts.append(text)
    return list(dict.fromkeys(texts))


def parse_field(col, text):
    """Returns (stored value, status, code, revenue Decimal or None) for one trimmed value."""
    code, revenue = None, None
    if col in FLAGS or col == "NEGATIVEMARK":
        value, status = parse_flag(text)
        if status == "invalid":
            code = "invalid_flag"
    elif col == "REVENUE_COMPANY":
        revenue, status = parse_revenue(text)
        value = None if revenue is None else format(revenue, "f")
        if status == "invalid":
            code = "invalid_revenue"
        elif revenue is not None and revenue < 0:
            status, code = "negative", "negative_revenue"
        elif revenue is not None and revenue == REVENUE_STUB:  # 1000, 1000.0, 1e3
            status, code = "placeholder", "revenue_placeholder_1000"
    elif col in PATTERNS:
        if not text:
            value, status = None, "missing"
        elif PATTERNS[col].fullmatch(text):
            value, status = text, "ok"
        else:
            value, status, code = None, "invalid", "invalid_format"
    else:
        value, status = (text or None), ("ok" if text else "missing")
    return value, status, code, revenue


def normalize_profile(company_id, entries, issues):
    """entries: [(record_number, trimmed values, raw values)] that are identical after trim.
    Returns a dict for the companies row."""
    values = entries[0][1]
    row = {"company_id": company_id}
    found = [("SYNTHETIC_U", "identical_duplicate_rows")] if len(entries) > 1 else []
    complete = True
    revenue = None
    for col in COMPANIES[1:]:
        value, status, code, parsed = parse_field(col, values[col])
        if col == "REVENUE_COMPANY":
            revenue = parsed
        row[COLUMN_MAP[col]] = value
        if col in COMPLETENESS_FIELDS and status == "missing":
            code = "missing_value"
        if code is not None:
            found.append((col, code))
        # Negative revenue and the 1000 placeholder also make the profile incomplete.
        if col in COMPLETENESS_FIELDS and status != "ok":
            complete = False
    row["is_large_business"] = None if revenue is None else int(revenue > LARGE_BUSINESS_THRESHOLD)
    row["profile_complete"] = int(complete)
    row["warnings_json"] = packed(finish_warnings(company_id, found, entries, issues))
    row["excluded_reason"] = None
    return row


def excluded_profile(company_id, entries, differing, issues):
    """Attributes are NULL; no missing_value warnings for the forced NULLs.
    Unparseable values inside the conflicting records still get issues and provenance,
    but the public warnings_json keeps only the conflict warning."""
    row = {c: None for c in COMPANY_COLUMNS}
    records = [n for n, _, _ in entries]
    text = WARNINGS[EXCLUDED_CONFLICT]
    # The differing columns are the verifiable reference, kept in the issue's field.
    issues.add(EXCLUDED_CONFLICT, records, text, company_id, ",".join(differing))
    for col in COMPANIES[1:]:
        invalid = {}
        for n, values, raw in entries:
            code = parse_field(col, values[col])[2]
            if code in PROVENANCE_CODES:
                invalid.setdefault(code, []).append((n, raw[col]))
        for code, found in invalid.items():
            issues.add(code, [n for n, _ in found], WARNINGS[code].format(field=col),
                       company_id, col, found)
    row.update(company_id=company_id, profile_complete=0,
               warnings_json=packed([text]), excluded_reason=EXCLUDED_CONFLICT)
    return row


def read_companies(path, encoding, issues):
    """Returns ({company_id: [(record_number, trimmed values, raw values)]}, records_read)."""
    by_id = {}
    records = 0
    try:
        with path.open("r", encoding=encoding, errors="strict", newline="") as stream:
            reader = csv.reader(stream, delimiter=";", strict=True)
            header = next(reader, None)
            if header is None:
                raise BuildError("companies: empty file, header is missing")
            missing = [c for c in COMPANIES if header.count(c) != 1]
            if missing:
                raise BuildError("companies: header must contain each expected column exactly once; "
                                 "problem columns: " + ", ".join(missing))
            index = {c: header.index(c) for c in COMPANIES}
            for n, raw in enumerate(reader, 1):
                records = n
                if len(raw) != len(header):
                    # A partially processed source is never published as a catalog.
                    raise BuildError(f"companies: record {n} has {len(raw)} fields, expected "
                                     f"{len(header)}; nothing was published")
                original = {c: raw[i] for c, i in index.items()}
                values = {c: v.strip() for c, v in original.items()}
                key = values["SYNTHETIC_U"]
                if not COMPANY_ID.fullmatch(key):
                    code = "missing_company_id" if not key else "invalid_company_id"
                    issues.add(code, [n], "SYNTHETIC_U отсутствует или не соответствует формату; запись пропущена",
                               field="SYNTHETIC_U",
                               raw=[(n, original["SYNTHETIC_U"])] if code in PROVENANCE_CODES else None)
                    continue
                by_id.setdefault(key, []).append((n, values, original))
    except UnicodeDecodeError as exc:
        raise BuildError(f"companies: strict decoding failed with encoding {encoding} "
                         f"after record {records}") from exc
    except csv.Error as exc:
        raise BuildError(f"companies: CSV parse error after record {records}") from exc
    return by_id, records


def build_rows(by_id, issues):
    rows = []
    for company_id in sorted(by_id):
        entries = by_id[company_id]
        variants = {tuple(v[c] for c in COMPANIES) for _, v, _ in entries}
        if len(variants) > 1:
            differing = [c for c in COMPANIES[1:] if len({v[c] for _, v, _ in entries}) > 1]
            rows.append(excluded_profile(company_id, entries, differing, issues))
        else:
            rows.append(normalize_profile(company_id, entries, issues))
    return rows


def write_catalog(db_path, rows, issues, meta):
    db = sqlite3.connect(db_path)
    try:
        db.executescript(DDL)
        placeholders = ",".join("?" for _ in COMPANY_COLUMNS)
        db.executemany(f"INSERT INTO companies ({','.join(COMPANY_COLUMNS)}) VALUES ({placeholders})",
                       ([r[c] for c in COMPANY_COLUMNS] for r in rows))
        db.executemany("INSERT INTO company_groups VALUES (?, ?)",
                       sorted((r["group_id"], r["company_id"]) for r in rows
                              if r["group_id"] is not None and r["excluded_reason"] is None))
        db.executemany("INSERT INTO source_issues VALUES (?,?,?,?,?,?,?)",
                       sorted(issues.items.values()))
        db.executemany("INSERT INTO catalog_meta VALUES (?, ?)", sorted(meta.items()))
        db.commit()
    finally:
        db.close()


def check_demo(db_path, demo_ids):
    """Returns (summary lines, problems). Attributes come from the built catalog only."""
    lines, problems = [], []
    db = sqlite3.connect(db_path)
    try:
        for company_id in demo_ids:
            row = db.execute("SELECT client_type, okved_code, loa, lea, gar, excluded_reason, "
                             "profile_complete FROM companies WHERE company_id = ?",
                             (company_id,)).fetchone()
            if row is None:
                problems.append(f"{company_id}: absent from catalog")
            elif row[5] is not None:
                problems.append(f"{company_id}: excluded ({row[5]})")
            else:
                fmt = lambda v: "NULL" if v is None else v
                lines.append(f"{company_id}: client_type={fmt(row[0])} okved_code={fmt(row[1])} "
                             f"loa={fmt(row[2])} lea={fmt(row[3])} gar={fmt(row[4])} "
                             f"profile_complete={row[6]}")
    finally:
        db.close()
    return lines, problems


def parse_demo_ids(text):
    if not text:
        return []
    ids = [x.strip() for x in text.split(",") if x.strip()]
    bad = [x for x in ids if not COMPANY_ID.fullmatch(x)]
    if bad:
        raise BuildError("--demo-ids: expected comma-separated IDs like U_10101")
    return list(dict.fromkeys(ids))


def default_provenance_path(output):
    """catalog.sqlite -> catalog.provenance.jsonl next to it."""
    return output.with_name(output.stem + ".provenance.jsonl")


def validate_private_output(path, label):
    """Reject lexical or resolved Git ancestry, including .git worktree files.

    Inspect links before normalizing '..': an in-repository link pointing outside
    must also be rejected. Resolve existing prefixes strictly so errors fail closed.
    This preflight prevents mistakes, not concurrent replacement of path components.
    """
    try:
        absolute = path if path.is_absolute() else Path.cwd() / path
        candidates = [Path(os.path.abspath(absolute))]
        for prefix in (absolute, *absolute.parents):
            try:
                prefix.lstat()
            except FileNotFoundError:
                continue  # A new output (or parent) is allowed; inspect its ancestors.
            resolved = prefix.resolve(strict=True)
            # Preserve both sides of links (including Windows junctions) even when
            # a later '..' would hide them. Plain '../external' remains usable.
            if resolved != Path(os.path.abspath(prefix)):
                candidates.extend((prefix, resolved))
        for candidate in candidates:
            for directory in (candidate, *candidate.parents):
                try:
                    (directory / ".git").lstat()
                except (FileNotFoundError, NotADirectoryError):
                    continue
                raise BuildError(f"{label}: private output must be outside Git repositories; "
                                 "use a direct external private path")
    except (OSError, RuntimeError, ValueError) as exc:
        raise BuildError(f"{label}: cannot safely verify private output path") from exc


def provenance_content(issues, source_sha):
    """Private JSON Lines: one unparseable source value per line, never whole records."""
    lines = []
    for issue_id, record, field, value, code in sorted(issues.provenance):
        lines.append(packed({"issue_id": issue_id, "source_file": issues.source_file,
                             "source_sha256": source_sha, "record_number": record,
                             "field": field, "raw_value": value, "code": code}) + "\n")
    return "".join(lines).encode("utf-8")


def write_provenance(path, content):
    with path.open("xb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())


def staging_path(target):
    fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    os.close(fd)
    path = Path(name)
    path.unlink()
    return path


def publish(tmp, target, overwrite):
    if overwrite:
        os.replace(tmp, target)
        return
    # Both fail instead of clobbering a file created meanwhile.
    try:
        if os.name == "nt":
            os.rename(tmp, target)
        else:
            os.link(tmp, target)
            tmp.unlink()
    except FileExistsError as exc:
        raise BuildError("output already exists; pass --overwrite to replace it") from exc


def publish_pair(tmp_provenance, provenance, tmp_catalog, output, overwrite):
    """Publishes provenance, then the catalog, so a catalog never appears without its
    diagnostics. Two renames are not one atomic transaction: if publishing the catalog
    fails, the previous pair (or no pair) is restored before the error propagates."""
    backup = None
    if overwrite and provenance.exists():
        backup = staging_path(provenance)
        os.link(provenance, backup)  # the old provenance stays in place until replaced
    try:
        publish(tmp_provenance, provenance, overwrite)
        try:
            publish(tmp_catalog, output, overwrite)
        except BaseException:
            if backup is not None:
                os.replace(backup, provenance)
            else:
                provenance.unlink(missing_ok=True)
            raise
    finally:
        if backup is not None:
            backup.unlink(missing_ok=True)


def payment_tools():
    # Lazy import: payments_etl reuses CAT-01 path validation and numeric syntax.
    if __package__:
        from . import payments_etl
    else:
        try:
            from scripts import payments_etl
        except ModuleNotFoundError:
            import payments_etl
    return payments_etl


def import_payments(catalog, source, work_dir, encoding):
    tools = payment_tools()
    source_sha = sha256(source)
    try:
        with tools.aggregate_payments(source, work_dir=work_dir, encoding=encoding) as result:
            db = sqlite3.connect(catalog)
            try:
                db.execute("CREATE INDEX financial_links_beneficiary ON financial_links(beneficiary_id)")
                db.executemany("INSERT INTO financial_links VALUES (?,?,?,?,?,?,?)",
                               ((r["edge_id"], r["payer_id"], r["beneficiary_id"],
                                 format(r["pay_amount"], "f"), r["pay_count"],
                                 r["record_count"], int(r["is_self_loop"]))
                                for r in result.iter_links()))
                pairs = records = counts = loops = 0
                amount = Decimal(0)
                for value, count, record_count, loop in db.execute(
                        "SELECT pay_amount,pay_count,record_count,is_self_loop FROM financial_links"):
                    pairs += 1
                    records += record_count
                    counts += count
                    loops += loop
                    amount = tools.exact_add(amount, Decimal(value))
                summary = result.summary
                if (pairs, records, counts, loops, amount) != (
                        summary["unique_pairs"], summary["record_count"],
                        summary["aggregated_pay_count"], summary["self_loop_pairs"],
                        summary["aggregated_pay_amount"]):
                    raise BuildError("payments: catalog totals mismatch")
                if sha256(source) != source_sha:
                    raise BuildError("payments: source file changed while reading")
                metadata = {"source_payments_sha256": source_sha,
                            "payments_edge_id_version": tools.EDGE_VERSION}
                metadata.update({"payments_" + key: str(value) for key, value in summary.items()})
                metadata.update(payments_imported="true", etl_version=PAYMENTS_ETL_VERSION)
                db.executemany("INSERT OR REPLACE INTO catalog_meta VALUES (?,?)", metadata.items())
                db.commit()
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise BuildError("payments: catalog integrity check failed")
                return metadata
            finally:
                db.close()
    except tools.PaymentError as exc:
        raise BuildError(str(exc)) from None


def build(companies, output, demo_ids=(), overwrite=False, encoding="utf-8-sig", now=None,
          provenance=None, payments=None):
    """Builds and publishes the pair. Returns a summary dict; raises BuildError."""
    companies, output = Path(companies), Path(output)
    provenance = Path(provenance) if provenance else default_provenance_path(output)
    # Both destinations must pass before source IO, staging, or pair publication.
    validate_private_output(output, "output")
    validate_private_output(provenance, "provenance")
    payments = Path(payments) if payments is not None else None
    if payments is not None:
        try:
            payment_tools()._private_directory(output.parent)
        except payment_tools().PaymentError as exc:
            raise BuildError(str(exc)) from None
    try:
        codecs.lookup(encoding)
    except LookupError as exc:
        raise BuildError("unknown encoding; use a Python codec name") from exc
    if not companies.is_file():
        raise BuildError("companies: file not found")
    if provenance.resolve() == output.resolve():
        raise BuildError("provenance must differ from the output")
    for target in (output, provenance):
        if target.exists() and not overwrite:
            raise BuildError("output already exists; pass --overwrite to replace it")
        for source in (companies, payments):
            if source is not None and (target.resolve() == source.resolve()
                    or (target.exists() and source.exists() and os.path.samefile(target, source))):
                raise BuildError("output must differ from the source file")
    if not provenance.parent.is_dir():
        raise BuildError("provenance directory does not exist")
    if not output.parent.is_dir():
        raise BuildError("output directory does not exist")

    source_sha = sha256(companies)
    issues = Issues(companies.name)
    by_id, records = read_companies(companies, encoding, issues)
    if sha256(companies) != source_sha:
        raise BuildError("companies: source file changed while reading")
    rows = build_rows(by_id, issues)
    built_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    meta = {
        "schema_version": SCHEMA_VERSION,
        "etl_version": ETL_VERSION,
        "built_at": built_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "source_companies_sha256": source_sha,
        "source_companies_records": str(records),
        "payments_imported": "false",
        "demo_ids": packed(list(demo_ids)),
    }

    provenance_bytes = provenance_content(issues, source_sha)
    meta["provenance_records"] = str(len(issues.provenance))
    meta["provenance_sha256"] = hashlib.sha256(provenance_bytes).hexdigest()

    staged = []
    payment_metadata = {}
    try:
        tmp_catalog = staging_path(output)
        staged.append(tmp_catalog)
        write_catalog(tmp_catalog, rows, issues, meta)
        if payments is not None:
            payment_metadata = import_payments(tmp_catalog, payments, output.parent, encoding)
        demo_lines, problems = check_demo(tmp_catalog, demo_ids)
        if problems:
            raise BuildError("demo check failed: " + "; ".join(problems))
        tmp_provenance = staging_path(provenance)
        staged.append(tmp_provenance)
        write_provenance(tmp_provenance, provenance_bytes)
        db = sqlite3.connect(tmp_catalog)
        try:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise BuildError("catalog integrity check failed")
        finally:
            db.close()
        publish_pair(tmp_provenance, provenance, tmp_catalog, output, overwrite)
    finally:
        for path in staged:
            path.unlink(missing_ok=True)

    codes = {}
    for item in issues.items.values():
        codes[item[5]] = codes.get(item[5], 0) + 1
    return {
        **({"payments": payment_metadata} if payments is not None else {}),
        "records_read": records,
        "companies": len(rows),
        "excluded": sum(r["excluded_reason"] is not None for r in rows),
        "available": sum(r["excluded_reason"] is None for r in rows),
        "profile_complete": sum(r["profile_complete"] for r in rows),
        "large_business": sum(r["is_large_business"] == 1 for r in rows),
        "issues_by_code": dict(sorted(codes.items())),
        "provenance_records": len(issues.provenance),
        "demo": demo_lines,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build catalog.sqlite from companies and optional payments CSV.")
    parser.add_argument("--companies", required=True, help="Semicolon CSV with company profiles.")
    parser.add_argument("--payments", help="Optional directed payments CSV; produces ETL 0.5.0.")
    parser.add_argument("--output", required=True, help="Target catalog.sqlite (new file).")
    parser.add_argument("--demo-ids", default="", help="Comma-separated IDs that must be present and not excluded.")
    parser.add_argument("--provenance", help="Private sidecar for unparseable source values "
                        "(default: <output stem>.provenance.jsonl next to the output).")
    parser.add_argument("--overwrite", action="store_true", help="Explicitly allow replacing existing outputs.")
    parser.add_argument("--encoding", default="utf-8-sig", help="Strict decoder (default: utf-8-sig). No fallback.")
    args = parser.parse_args(argv)
    try:
        summary = build(args.companies, args.output, parse_demo_ids(args.demo_ids),
                        args.overwrite, args.encoding, provenance=args.provenance, payments=args.payments)
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f"error: {type(exc).__name__} while building the catalog", file=sys.stderr)
        return 2
    print(f"records_read={summary['records_read']} companies_rows={summary['companies']} "
          f"available_profiles={summary['available']} excluded={summary['excluded']} "
          f"profile_complete={summary['profile_complete']} "
          f"large_business={summary['large_business']}")
    print(f"provenance_records={summary['provenance_records']}")
    if "payments" in summary:
        # Source checksums and private financial totals stay in the return value
        # and catalog metadata, never in ordinary CLI output.
        print("payments_imported=true etl_version=0.5.0")
    for code, count in summary["issues_by_code"].items():
        print(f"issue {code}={count}")
    for line in summary["demo"]:
        print(f"demo {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
