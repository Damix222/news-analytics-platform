"""Read-only, streaming CSV diagnostics. Only the Python standard library is used."""
from __future__ import annotations

import argparse
import codecs
import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time

VERSION = "1.1.0"
EXAMPLE_LIMIT = 10
COMPANIES = (
    "SYNTHETIC_U ORG_TYPE OKFS_NAME COMPANY_AGE_YEARS_GRADATION ECO_MARK_LABEL "
    "MAINOKVED_CODE MAINOKVED_NAME NEGATIVEMARK AMOUNT_WORKERS_FNS_GRADATION "
    "AMOUNT_WORKERS_SPARK_GRADATION CL_TYPE CL_PRODUCT_RKO_MARK CL_PRODUCT_GAR_MARK "
    "CL_PRODUCT_LOA_MARK CL_PRODUCT_LEA_MARK CL_PRODUCT_DEP_MARK CL_PRODUCT_ZPP_MARK "
    "FTS_FLAG FTS_COUNTRY_NAME FACTORING_MARK REVENUE_COMPANY GROUP_ID CITY REGION"
).split()
PAYMENTS = ["BENEFICIARY", "PAYER", "PAY_AMT", "PAY_CNT"]
PERSON_LINKS = ["SYNTHETIC_F", "CITY_NAME", "RC_NAME", "SYNTHETIC_U"]
SCHEMAS = {"companies": COMPANIES, "payments": PAYMENTS, "person_links": PERSON_LINKS}
FLAGS = {c for c in COMPANIES if c.endswith("_MARK")} | {"NEGATIVEMARK", "FTS_FLAG"}
DEMO = {
    "U_10101": {"okved": "47.71", "flags": [1, 1, 0], "external_records": 164},
    "U_20202": {"okved": "49.41.2", "flags": [0, 1, 0], "external_records": 644},
    "U_30303": {"okved": "42.99", "flags": [1, 1, 1], "external_records": 237},
}


class AuditError(Exception):
    """Safe user-facing operational error; never embeds source records."""


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def number(text, integer=False):
    """Strip only for diagnostics; callers keep the original field unchanged."""
    text = text.strip()
    if not text:
        return None
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
        raise ValueError("invalid decimal representation")
    try:
        value = Decimal(text)
        if not value.is_finite() or (integer and value != value.to_integral_value()):
            raise ValueError("not a finite integer" if integer else "not finite")
        return value
    except InvalidOperation as exc:
        raise ValueError("invalid decimal") from exc


def exact_add(a, b):
    # Enough digits for both coefficients at their common exponent plus carry.
    with localcontext() as ctx:
        ctx.prec = max(a.adjusted(), b.adjusted(), 0) - min(
            a.as_tuple().exponent, b.as_tuple().exponent, 0
        ) + 3
        ctx.Emax = max(ctx.Emax, a.adjusted() + 2, b.adjusted() + 2)
        ctx.Emin = min(ctx.Emin, a.as_tuple().exponent, b.as_tuple().exponent)
        return a + b


def field_type(name):
    if name in FLAGS:
        return "flag"
    if name in {"PAYER", "BENEFICIARY", "SYNTHETIC_U"}:
        return "company_id"
    if name == "SYNTHETIC_F":
        return "person_id"
    if name == "GROUP_ID":
        return "group_id"
    if name == "MAINOKVED_CODE":
        return "okved"
    if name in {"REVENUE_COMPANY", "PAY_AMT"}:
        return "decimal"
    if name == "PAY_CNT":
        return "integer"
    return "string"


def valid_value(kind, text):
    if kind == "flag":
        return text in {"0", "1", "0.0", "1.0"}
    patterns = {
        "company_id": r"U_[0-9]+", "person_id": r"F_[0-9]+",
        "group_id": r"group_[0-9]+(?:_[A-Za-z0-9]+)*",
        "okved": r"[0-9]{2}(?:\.[0-9]{1,2}){0,2}",
    }
    if kind in patterns:
        return re.fullmatch(patterns[kind], text) is not None
    if kind in {"decimal", "integer"}:
        try:
            number(text, kind == "integer")
        except ValueError:
            return False
    return True


def repeats(db, query, args=()):
    groups = records = extra = 0
    for (count,) in db.execute(query, args):
        if count > 1:
            groups += 1
            records += count
            extra += count - 1
    return {"groups": groups, "participating_records": records, "additional_records": extra}


def git_metadata(root):
    def run(*args):
        try:
            p = subprocess.run(["git", *args], cwd=root, capture_output=True,
                               text=True, timeout=5, check=True)
            return p.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
    status = run("status", "--porcelain", "--untracked-files=all")
    return {"head": run("rev-parse", "HEAD"), "branch": run("branch", "--show-current"),
            "working_tree_status": None if status is None else status.splitlines(),
            "dirty": None if status is None else bool(status)}


class Auditor:
    def __init__(self, db):
        self.db = db
        db.executescript("""
            PRAGMA journal_mode=DELETE;
            PRAGMA temp_store=FILE;
            PRAGMA cache_size=-8192;
            CREATE TABLE rows(file TEXT, value TEXT, n INTEGER, count INTEGER,
                              PRIMARY KEY(file,value)) WITHOUT ROWID;
            CREATE TABLE pairs(file TEXT, a TEXT, b TEXT, count INTEGER,
                               PRIMARY KEY(file,a,b)) WITHOUT ROWID;
            CREATE TABLE profiles(id TEXT, value TEXT, n INTEGER, count INTEGER,
                                  PRIMARY KEY(id,value)) WITHOUT ROWID;
            CREATE TABLE values_seen(file TEXT, col INTEGER, value TEXT, count INTEGER,
                                     PRIMARY KEY(file,col,value)) WITHOUT ROWID;
            CREATE TABLE profile_status(id TEXT PRIMARY KEY, records INTEGER, variants INTEGER);
        """)
        self.files = {}
        self.external = {key: 0 for key in DEMO}

    @lru_cache(maxsize=8192)
    def profile(self, key):
        if not self.files["companies"]["profile_index"]["complete"]:
            return "unknown"
        row = self.db.execute("SELECT variants FROM profile_status WHERE id=?", (key,)).fetchone()
        return "absent" if row is None else "conflicting" if row[0] > 1 else "unambiguous"

    def read(self, name, path, encoding):
        expected = SCHEMAS[name]
        result = {"size_bytes": path.stat().st_size, "sha256": sha256(path),
                  "encoding": encoding, "records_read": 0, "correct_width_records": 0,
                  "wrong_width_records": 0, "wrong_width_examples": [], "complete": True,
                  "parser_errors": [], "columns": [], "records_with_invalid_nonempty_fields": 0}
        result.update(header=[], column_count=0, semantic_checks_available=False,
                      header_check={"missing": list(expected), "extra": [], "repeated": [],
                                    "order_matches": False})
        self.files[name] = result
        totals = {c: {"sum": Decimal(0), "included_records": 0, "excluded_empty": 0,
                      "excluded_invalid": 0, "excluded_wrong_width": 0,
                      "excluded_unusable_header": 0, "negative_records": 0, "zero_records": 0}
                  for c in expected if field_type(c) in {"decimal", "integer"}}
        result["numeric_totals"] = totals
        if name == "payments":
            result.update(pair_eligible_records=0, pair_excluded_records=0, self_loops=0,
                          profile_presence={k: 0 for k in ("both", "payer_only", "beneficiary_only", "neither")},
                          profile_availability={k: 0 for k in ("both", "payer_only", "beneficiary_only", "neither")},
                          conflicting_endpoint_records=0)
        if name == "person_links":
            result.update(pair_eligible_records=0, pair_excluded_records=0,
                          profile_references={k: 0 for k in ("absent", "conflicting", "unambiguous")})
        if name != "companies":
            index = self.files["companies"]["profile_index"]
            result["profile_checks"] = {
                "status": "available" if index["complete"] else "unavailable",
                "reasons": index["reasons"],
            }
            if not index["complete"]:
                if name == "payments":
                    result.update(profile_presence=None, profile_availability=None,
                                  conflicting_endpoint_records=None)
                else:
                    result["profile_references"] = None
        initial_stat = (path.stat().st_size, path.stat().st_mtime_ns)
        try:
            with path.open("r", encoding=encoding, errors="strict", newline="") as stream:
                reader = csv.reader(stream, delimiter=";", strict=True)
                header = next(reader, [])
                result["header"] = header
                result["column_count"] = len(header)
                result["header_check"] = {
                    "missing": [c for c in expected if c not in header],
                    "extra": sorted(set(header) - set(expected)),
                    "repeated": sorted({c for c in header if header.count(c) > 1}),
                    "order_matches": header == expected,
                }
                usable = all(header.count(c) == 1 for c in expected)
                result["semantic_checks_available"] = usable
                columns = result["columns"]
                for i, col in enumerate(header):
                    columns.append({"name": col, "position": i + 1, "expected_type": field_type(col),
                                    "raw_empty": 0, "whitespace_only": 0, "empty": 0,
                                    "valid_nonempty": 0, "invalid_nonempty": 0,
                                    "invalid_record_examples": []})
                for n, row in enumerate(reader, 1):
                    if n % 5000 == 0:
                        self.db.commit()
                    result["records_read"] += 1
                    raw = packed(row)
                    self.db.execute("INSERT INTO rows VALUES(?,?,?,1) ON CONFLICT(file,value) "
                                    "DO UPDATE SET count=count+1", (name, raw, n))
                    if len(row) != len(header):
                        result["wrong_width_records"] += 1
                        if len(result["wrong_width_examples"]) < EXAMPLE_LIMIT:
                            result["wrong_width_examples"].append({"record": n, "fields": len(row)})
                        for t in totals.values():
                            t["excluded_wrong_width"] += 1
                        if name != "companies":
                            result["pair_excluded_records"] += 1
                        continue
                    result["correct_width_records"] += 1
                    invalid_fields = False
                    for i, (col, raw_value) in enumerate(zip(header, row)):
                        value = raw_value.strip()
                        stat = columns[i]
                        stat["raw_empty"] += raw_value == ""
                        stat["whitespace_only"] += raw_value != "" and value == ""
                        stat["empty"] += value == ""
                        if value:
                            valid = valid_value(stat["expected_type"], value)
                            stat["valid_nonempty" if valid else "invalid_nonempty"] += 1
                            invalid_fields = invalid_fields or not valid
                            if not valid and len(stat["invalid_record_examples"]) < EXAMPLE_LIMIT:
                                stat["invalid_record_examples"].append(n)
                        if stat["expected_type"] in {"string", "flag", "group_id", "okved"}:
                            self.db.execute("INSERT INTO values_seen VALUES(?,?,?,1) "
                                            "ON CONFLICT(file,col,value) DO UPDATE SET count=count+1",
                                            (name, i, raw_value))
                    result["records_with_invalid_nonempty_fields"] += invalid_fields
                    if not usable:
                        for t in totals.values():
                            t["excluded_unusable_header"] += 1
                        if name != "companies":
                            result["pair_excluded_records"] += 1
                        continue
                    fields = dict(zip(header, row))
                    for col, t in totals.items():
                        text = fields[col].strip()
                        if not text:
                            t["excluded_empty"] += 1
                            continue
                        try:
                            v = number(text, col == "PAY_CNT")
                        except ValueError:
                            t["excluded_invalid"] += 1
                            continue
                        t["sum"] = exact_add(t["sum"], v)
                        t["included_records"] += 1
                        t["negative_records"] += v < 0
                        t["zero_records"] += v == 0
                    if name == "companies":
                        key = fields["SYNTHETIC_U"].strip()
                        if valid_value("company_id", key):
                            # Canonical header order; all original field values retained.
                            profile = packed([fields[c] for c in expected])
                            self.db.execute("INSERT INTO profiles VALUES(?,?,?,1) "
                                            "ON CONFLICT(id,value) DO UPDATE SET count=count+1",
                                            (key, profile, n))
                    else:
                        self.link(name, fields, result)
        except UnicodeError as exc:
            raise AuditError(f"{name}: strict decoding failed with encoding {encoding}; "
                             "use --encoding explicitly if the source uses another encoding") from exc
        except csv.Error:
            result["complete"] = False
            result["parser_errors"].append({"next_logical_record": result["records_read"] + 1,
                                             "code": "invalid_csv_stopped_no_recovery"})
        self.db.commit()
        result["input_unchanged"] = (initial_stat == (path.stat().st_size, path.stat().st_mtime_ns)
                                     and result["sha256"] == sha256(path))
        if not result["input_unchanged"]:
            raise AuditError(f"{name}: input changed during audit; results cannot be trusted")
        result["erroneous_records"] = result["wrong_width_records"] + len(result["parser_errors"])
        result["records_with_diagnostic_errors"] = (result["erroneous_records"]
                                                     + result["records_with_invalid_nonempty_fields"])
        result["full_duplicates"] = repeats(self.db, "SELECT count FROM rows WHERE file=?", (name,))
        for i, stat in enumerate(result["columns"]):
            if stat["expected_type"] in {"string", "flag", "group_id", "okved"}:
                stat["distinct_raw_values"] = self.db.execute(
                    "SELECT COUNT(*) FROM values_seen WHERE file=? AND col=?", (name, i)).fetchone()[0]
                stat["value_examples"] = [{"value": v, "records": c} for v, c in self.db.execute(
                    "SELECT value,count FROM values_seen WHERE file=? AND col=? ORDER BY value LIMIT ?",
                    (name, i, EXAMPLE_LIMIT))]
        for t in totals.values():
            t["sum"] = str(t["sum"])
        if name == "companies":
            self.finish_profiles(result)
        else:
            result["repeated_pairs"] = repeats(self.db, "SELECT count FROM pairs WHERE file=?", (name,))

    def finish_profiles(self, result):
        usable = result["semantic_checks_available"]
        id_column = next((c for c in result["columns"] if c["name"] == "SYNTHETIC_U"), None)
        reasons = []
        if not usable:
            reasons.append({"code": "unusable_header"})
        if not result["complete"]:
            reasons.append({"code": "csv_parse_error", "errors": len(result["parser_errors"])})
        if result["wrong_width_records"]:
            reasons.append({"code": "wrong_width_records", "records": result["wrong_width_records"]})
        if usable and id_column:
            for code, field in (("empty_company_id", "empty"), ("invalid_company_id", "invalid_nonempty")):
                if id_column[field]:
                    reasons.append({"code": code, "records": id_column[field]})
        result["profile_index"] = {
            "status": "unusable" if not usable else "partial" if reasons else "complete",
            "usable": usable, "complete": not reasons, "reasons": reasons,
        }
        result["profile_metrics_scope"] = "full_source" if not reasons else "observed_index_only"
        self.db.execute("INSERT INTO profile_status SELECT id,SUM(count),COUNT(*) FROM profiles GROUP BY id")
        self.db.commit()
        result["unique_valid_ids"] = self.db.execute("SELECT COUNT(*) FROM profile_status").fetchone()[0]
        result["repeated_ids"] = repeats(self.db, "SELECT records FROM profile_status")
        result["identical_profile_repeats"] = repeats(self.db, "SELECT count FROM profiles")
        result["identical_only_repeated_ids"] = self.db.execute(
            "SELECT COUNT(*) FROM profile_status WHERE records>1 AND variants=1").fetchone()[0]
        result["conflicting_ids"] = self.db.execute(
            "SELECT COUNT(*) FROM profile_status WHERE variants>1").fetchone()[0]
        result["conflict_examples"] = []
        for key, count, variants in self.db.execute(
                "SELECT id,records,variants FROM profile_status WHERE variants>1 ORDER BY id LIMIT ?",
                (EXAMPLE_LIMIT,)):
            differing = []
            first = None
            positions = set()
            numbers = []
            for raw, n in self.db.execute("SELECT value,n FROM profiles WHERE id=? ORDER BY n", (key,)):
                row = json.loads(raw)
                if first is None:
                    first = row
                positions.update(i for i, (a, b) in enumerate(zip(first, row)) if a != b)
                if len(numbers) < EXAMPLE_LIMIT:
                    numbers.append(n)
            differing = [COMPANIES[i] for i in sorted(positions)]
            result["conflict_examples"].append({"company_id": key, "records": count,
                "distinct_raw_profiles": variants, "differing_fields": differing,
                "first_variant_record_examples": numbers})

    def link(self, name, f, result):
        if name == "payments":
            a, b = f["PAYER"].strip(), f["BENEFICIARY"].strip()
            if a != b:
                for key in self.external:
                    self.external[key] += key in (a, b)
            eligible = valid_value("company_id", a) and valid_value("company_id", b)
        else:
            a, b = f["SYNTHETIC_F"].strip(), f["SYNTHETIC_U"].strip()
            eligible = valid_value("person_id", a) and valid_value("company_id", b)
        if not eligible:
            result["pair_excluded_records"] += 1
            return
        result["pair_eligible_records"] += 1
        self.db.execute("INSERT INTO pairs VALUES(?,?,?,1) ON CONFLICT(file,a,b) "
                        "DO UPDATE SET count=count+1", (name, a, b))
        if name == "payments":
            result["self_loops"] += a == b
        if result["profile_checks"]["status"] == "unavailable":
            return
        if name == "person_links":
            result["profile_references"][self.profile(b)] += 1
            return
        sa, sb = self.profile(a), self.profile(b)
        def bucket(x, y):
            return "both" if x and y else "payer_only" if x else "beneficiary_only" if y else "neither"
        result["profile_presence"][bucket(sa != "absent", sb != "absent")] += 1
        result["profile_availability"][bucket(sa == "unambiguous", sb == "unambiguous")] += 1
        result["conflicting_endpoint_records"] += "conflicting" in (sa, sb)

    def comparisons(self):
        checks = []
        def add(label, observed, expected, available=True):
            checks.append({"metric": label, "observed": observed if available else None,
                           "expected_v0_2": expected,
                           "status": ("match" if observed == expected else "mismatch") if available else "unavailable"})
        for name, expected in (("companies", 85525), ("payments", 1380585), ("person_links", 12514)):
            add(name + ".records_read", self.files[name]["records_read"], expected, self.files[name]["complete"])
            add(name + ".column_count", self.files[name].get("column_count"), len(SCHEMAS[name]))
        c = self.files["companies"]
        available = c["profile_index"]["complete"]
        add("companies.unique_valid_ids", c["unique_valid_ids"], 85514, available)
        add("companies.conflicting_ids", c["conflicting_ids"], 1, available)
        for key, exp in DEMO.items():
            rows = self.db.execute("SELECT value FROM profiles WHERE id=? ORDER BY value LIMIT 2", (key,)).fetchall()
            profile = dict(zip(COMPANIES, json.loads(rows[0][0]))) if len(rows) == 1 else None
            for field, expected in (("MAINOKVED_CODE", exp["okved"]), ("CL_TYPE", "CLIENT")):
                add(key + "." + field, profile[field].strip() if profile else None, expected, available)
            for field, expected in zip(("CL_PRODUCT_LOA_MARK", "CL_PRODUCT_LEA_MARK", "CL_PRODUCT_GAR_MARK"), exp["flags"]):
                value = profile[field].strip() if profile else ""
                observed = int(Decimal(value)) if value in {"0", "1", "0.0", "1.0"} else None
                add(key + "." + field, observed, expected, available)
            add(key + ".external_source_records", self.external[key], exp["external_records"],
                self.files["payments"]["semantic_checks_available"] and self.files["payments"]["complete"])
        status = self.db.execute("SELECT records,variants FROM profile_status WHERE id='U_428697'").fetchone()
        add("U_428697.source_records", status[0] if status else 0, 12, available)
        add("U_428697.conflicting", bool(status and status[1] > 1), True, available)
        p = self.files["payments"]
        pavail = p["semantic_checks_available"] and p["complete"]
        add("payments.repeated_pair_additional_records", p["repeated_pairs"]["additional_records"], 17, pavail)
        add("payments.full_duplicate_additional_records", p["full_duplicates"]["additional_records"], 1, p["complete"])
        add("payments.self_loop_source_records", p["self_loops"], 27406, pavail)
        presence = p["profile_presence"]
        add("payments.both_profiles_present_source_records", presence["both"] if presence else None, 389396, pavail and available)
        add("payments.neither_profile_present_source_records", presence["neither"] if presence else None, 0, pavail and available)
        self.db.execute("CREATE TABLE large_ids(id TEXT PRIMARY KEY)")
        for key, raw in self.db.execute("SELECT id,value FROM profiles"):
            row = dict(zip(COMPANIES, json.loads(raw)))
            try:
                v = number(row["REVENUE_COMPANY"])
                if v is not None and v > Decimal("15000000000"):
                    self.db.execute("INSERT OR IGNORE INTO large_ids VALUES(?)", (key,))
            except ValueError:
                pass
        large = self.db.execute("SELECT COUNT(*) FROM large_ids").fetchone()[0]
        add("companies.distinct_ids_with_any_revenue_gt_15e9", large, 115, available)
        return checks


def markdown(report):
    m = report["metrics"]
    lines = ["# CSV audit", "", f"Tool: {VERSION}", "",
             "## Reproducible metrics", "", "| File | Records | Correct width | Wrong width | Complete |",
             "|---|---:|---:|---:|---|"]
    for name, f in m["files"].items():
        lines.append(f"| {name} | {f['records_read']} | {f['correct_width_records']} | {f['wrong_width_records']} | {f['complete']} |")
    companies = m["files"]["companies"]
    lines += ["", "## Company index for reference checks", "",
              "- profile_index: " + packed(companies["profile_index"]),
              "- profile_metrics_scope: " + companies["profile_metrics_scope"],
              "- Incomplete index: dependent totals are null/unavailable, not proven absence or unambiguity.",
              "- observed_index_only: profile counts and variants describe only indexed records; later conflicts remain possible.",
              "", "Full per-column metrics, coverage, conflicts and totals are in audit.json.", "",
              "## Duplicates, profiles and directed links", ""]
    for name, f in m["files"].items():
        lines.append(f"- {name}: full_duplicates={packed(f['full_duplicates'])}")
        for key in ("repeated_ids", "identical_only_repeated_ids", "conflicting_ids", "conflict_examples",
                    "repeated_pairs", "self_loops", "profile_presence", "profile_availability",
                    "conflicting_endpoint_records", "profile_references", "profile_checks", "pair_excluded_records"):
            if key in f:
                lines.append(f"- {name}.{key}: {packed(f[key])}")
    lines += ["",
              "## Numeric totals (no currency or period asserted)", ""]
    for name, f in m["files"].items():
        for col, total in f["numeric_totals"].items():
            lines.append(f"- {name}.{col}: `{packed(total)}`")
    lines += ["", "## v0.2 comparisons", "", "Expected values are documentation claims, not substituted observations.", ""]
    for c in m["comparisons"]:
        lines.append(f"- {c['metric']}: {c['status']}; observed={packed(c['observed'])}; expected={packed(c['expected_v0_2'])}")
    lines += ["", "## Limitations", ""] + ["- " + v for v in m["limitations"]]
    lines += ["", "## Run metadata (not reproducible metrics)", "", "```json",
              json.dumps(report["run"], ensure_ascii=False, indent=2, sort_keys=True), "```", ""]
    return "\n".join(lines)


def audit(paths, output_dir, encoding="utf-8-sig", overwrite=False):
    started = time.perf_counter()
    started_at = datetime.now(timezone.utc).isoformat()
    try:
        codecs.lookup(encoding)
    except LookupError as exc:
        raise AuditError("unknown encoding; use a Python codec name") from exc
    paths = {key: Path(value).resolve() for key, value in paths.items()}
    for name, path in paths.items():
        if not path.is_file():
            raise AuditError(f"{name}: input file not found: {path}")
    out = Path(output_dir).resolve()
    targets = [out / "audit.json", out / "audit.md"]
    if any(p in paths.values() for p in targets):
        raise AuditError("output report would overwrite an input")
    if not overwrite and any(p.exists() for p in targets):
        raise AuditError("report already exists; choose a new output directory or use --overwrite")
    out.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    script_checksum = sha256(script)
    git_state = git_metadata(script.parents[2])
    with tempfile.TemporaryDirectory(prefix=".audit-", dir=out) as scratch:
        db = sqlite3.connect(str(Path(scratch) / "index.sqlite"))
        try:
            engine = Auditor(db)
            for name in ("companies", "payments", "person_links"):
                engine.read(name, paths[name], encoding)
            report = {"metrics": {"schema_version": VERSION, "files": engine.files,
                "comparisons": engine.comparisons(), "limitations": [
                    "Diagnostic interpretations only; no normalization, deduplication or catalog is produced.",
                    "Profile availability requires a complete company index and one distinct raw profile; it is not full validity or authorization.",
                    "Empty means empty or whitespace-only after str.strip(); NA/null/None are literal strings.",
                    "Full duplicates compare parsed raw fields, including whitespace; wrong-width records are included.",
                    "Pairs and ID references use stripped, format-valid IDs from correct-width records with usable headers.",
                    "Numeric totals are per-field; valid finite values include negatives, zero, duplicates and self-loops.",
                    "A numeric total may include a record whose other fields are invalid; exclusions are counted per field.",
                    "Parser failure stops that file; partial metrics are not complete dataset observations.",
                    "Reference totals are null/unavailable for an incomplete or unusable company index; observed profile metrics are then partial, not final uniqueness claims.",
                    "Examples are bounded; no claim of measured peak process memory.",
                    "The documented 17 pair repetitions are compared as additional records; wording needs confirmation.",
                    "The documented 115 companies are compared with distinct IDs with any valid revenue above the threshold; units and conflict policy remain TBD.",
                ]}, "run": {"started_at": started_at, "duration_seconds": None,
                    "input_paths": {k: str(v) for k, v in paths.items()}, "output_dir": str(out),
                    "encoding": encoding, "overwrite": overwrite, "tool_version": VERSION,
                    "script_sha256": script_checksum, "git": git_state}}
        finally:
            db.close()
    if sha256(script) != script_checksum:
        raise AuditError("tool script changed during audit; run again with a stable tool version")
    report["run"]["duration_seconds"] = round(time.perf_counter() - started, 6)
    # Stage both reports; publish only after all checks and index cleanup succeed.
    with tempfile.TemporaryDirectory(prefix=".audit-reports-", dir=out) as scratch:
        texts = [json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n", markdown(report)]
        for target, content in zip(targets, texts):
            staged = Path(scratch) / target.name
            staged.write_text(content, encoding="utf-8")
        for target in targets:
            staged = Path(scratch) / target.name
            if overwrite:
                staged.replace(target)
            else:
                # Exclusive creation also guards against a concurrent writer.
                with target.open("x", encoding="utf-8", newline="\n") as f:
                    f.write(staged.read_text(encoding="utf-8"))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only diagnostic audit of three semicolon CSV files.")
    parser.add_argument("--companies", required=True)
    parser.add_argument("--payments", required=True)
    parser.add_argument("--person-links", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--encoding", default="utf-8-sig", help="Strict decoder (default: utf-8-sig). No fallback.")
    parser.add_argument("--overwrite", action="store_true", help="Explicitly allow replacing audit.json and audit.md.")
    args = parser.parse_args(argv)
    try:
        report = audit({"companies": args.companies, "payments": args.payments,
                        "person_links": args.person_links}, args.output_dir, args.encoding, args.overwrite)
    except (AuditError, OSError, sqlite3.Error, ValueError) as exc:
        # Do not print arbitrary exception text that might embed source contents.
        message = str(exc) if isinstance(exc, AuditError) else type(exc).__name__ + ": audit failed; check paths, permissions and free space"
        print("Audit error: " + message, file=sys.stderr)
        return 1
    complete = all(f["complete"] for f in report["metrics"]["files"].values())
    print(f"Audit {'complete' if complete else 'partial'}; duration_seconds={report['run']['duration_seconds']}; reports written to requested output directory")
    return 0 if complete else 2


if __name__ == "__main__":
    sys.exit(main())
