"""Synthetic tests only; private datasets are never required."""
import contextlib
import csv
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_catalog = load("build_catalog")
NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)


def company(key="U_1", **overrides):
    row = {c: "" for c in build_catalog.COMPANIES}
    row.update(SYNTHETIC_U=key, ORG_TYPE="КОММ_ОРГ", MAINOKVED_CODE="47.71",
               MAINOKVED_NAME="Торговля розничная", CL_TYPE="CLIENT", REVENUE_COMPANY="5000000.0",
               GROUP_ID="group_01_sb", CITY="Город", REGION="Регион",
               AMOUNT_WORKERS_FNS_GRADATION="Менее 15", AMOUNT_WORKERS_SPARK_GRADATION="16-100")
    row.update({c: "0.0" for c in build_catalog.FLAGS | {"NEGATIVEMARK"}})
    row.update(overrides)
    return [row[c] for c in build_catalog.COMPANIES]


class BuildCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.csv = self.root / "companies.csv"
        self.out = self.root / "catalog.sqlite"

    def write(self, rows, header=None):
        with self.csv.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(build_catalog.COMPANIES if header is None else header)
            writer.writerows(rows)

    def build(self, rows=None, **kwargs):
        if rows is not None:
            self.write(rows)
        kwargs.setdefault("now", NOW)
        return build_catalog.build(self.csv, self.out, **kwargs)

    def query(self, sql, args=()):
        db = sqlite3.connect(self.out)
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute(sql, args)]
        finally:
            db.close()

    def profile(self, key):
        rows = self.query("SELECT * FROM companies WHERE company_id = ?", (key,))
        return rows[0] if rows else None

    def issues(self, code=None):
        rows = self.query("SELECT * FROM source_issues ORDER BY issue_id")
        return [r for r in rows if code is None or r["code"] == code]

    def test_column_list_matches_audit(self):
        self.assertEqual(build_catalog.COMPANIES, load("audit_csv").COMPANIES)
        self.assertEqual(set(build_catalog.COLUMN_MAP), set(build_catalog.COMPANIES[1:]))

    def test_ddl_tables_indexes_and_checks(self):
        self.build([company()])
        names = {r["name"] for r in self.query("SELECT name FROM sqlite_master")}
        self.assertTrue({"catalog_meta", "companies", "company_groups", "financial_links",
                         "source_issues", "companies_group", "companies_okved"} <= names)
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM financial_links")[0]["n"], 0)
        db = sqlite3.connect(self.out)
        self.addCleanup(db.close)
        bad = [
            "INSERT INTO companies (company_id, loa, profile_complete, warnings_json) VALUES ('U_9', 2, 0, '[]')",
            "INSERT INTO companies (company_id, profile_complete, warnings_json) VALUES ('U_9', 2, '[]')",
            "INSERT INTO companies (company_id, profile_complete, warnings_json) VALUES ('U_9', 0, '{}')",
            "INSERT INTO companies (company_id, profile_complete, warnings_json) VALUES ('U_9', 0, 'x')",
            "INSERT INTO financial_links VALUES ('e', 'U_1', 'U_2', '1', 1, 1, 2)",
        ]
        for sql in bad:
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                db.execute(sql)
        db.execute("INSERT INTO financial_links VALUES ('e1', 'U_1', 'U_2', '1', 1, 1, 0)")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO financial_links VALUES ('e2', 'U_1', 'U_2', '1', 1, 1, 0)")

    def test_meta(self):
        self.build([company(), company("U_2")], demo_ids=["U_2"])
        meta = {r["key"]: r["value"] for r in self.query("SELECT * FROM catalog_meta")}
        required = {"schema_version", "etl_version", "built_at", "source_companies_sha256",
                    "source_companies_records", "demo_ids", "provenance_records",
                    "provenance_sha256", "payments_imported"}
        self.assertTrue(required <= meta.keys())
        self.assertTrue(all(isinstance(meta[key], str) for key in required))
        self.assertEqual(meta["schema_version"], "1")
        self.assertEqual(meta["etl_version"], "0.4.1")
        self.assertEqual(meta["payments_imported"], "false")
        self.assertEqual(meta["source_companies_records"], "2")
        self.assertEqual(meta["built_at"], "2026-10-22T12:00:00Z")
        self.assertEqual(json.loads(meta["demo_ids"]), ["U_2"])
        self.assertEqual(len(meta["source_companies_sha256"]), 64)
        self.assertNotIn(str(self.root), json.dumps(meta, ensure_ascii=False))

    def test_flags(self):
        cases = {"U_1": "0", "U_2": "1", "U_3": "0.0", "U_4": " 1.0 ", "U_5": "", "U_6": "yes", "U_7": "2"}
        self.build([company(k, CL_PRODUCT_LOA_MARK=v, NEGATIVEMARK=v) for k, v in cases.items()])
        got = {k: self.profile(k)["loa"] for k in cases}
        self.assertEqual(got, {"U_1": 0, "U_2": 1, "U_3": 0, "U_4": 1, "U_5": None, "U_6": None, "U_7": None})
        # A flag 0 is a known value, not a gap.
        self.assertEqual([self.profile(k)["profile_complete"] for k in ("U_1", "U_2", "U_3", "U_4")], [1, 1, 1, 1])
        self.assertEqual(self.profile("U_6")["negative_mark"], None)
        self.assertEqual(json.loads(self.profile("U_6")["warnings_json"]), [
            "NEGATIVEMARK: некорректное значение; признак неизвестен",
            "CL_PRODUCT_LOA_MARK: некорректное значение; признак неизвестен",
        ])
        self.assertEqual(json.loads(self.profile("U_5")["warnings_json"]),
                         ["CL_PRODUCT_LOA_MARK: значение отсутствует"])
        self.assertEqual(self.profile("U_6")["profile_complete"], 0)
        invalid = self.issues("invalid_flag")
        self.assertEqual({(r["entity_id"], r["field"]) for r in invalid},
                         {(k, f) for k in ("U_6", "U_7") for f in ("NEGATIVEMARK", "CL_PRODUCT_LOA_MARK")})
        self.assertEqual(json.loads(next(r for r in invalid if r["entity_id"] == "U_7")["record_numbers"]), [7])
        self.assertEqual([r["entity_id"] for r in self.issues("missing_value")], ["U_5"])
        # NEGATIVEMARK is not part of completeness: an invalid value there keeps the profile complete.
        self.build([company("U_1", NEGATIVEMARK="x")], overwrite=True)
        self.assertEqual(self.profile("U_1")["profile_complete"], 1)

    def test_revenue_decimal_without_float(self):
        self.build([company("U_1", REVENUE_COMPANY="16461799989.37"),
                    company("U_2", REVENUE_COMPANY="15000000000.00"),
                    company("U_3", REVENUE_COMPANY="15000000000.01"),
                    company("U_4", REVENUE_COMPANY="0.1000000000000000055511151231257827"),
                    company("U_5", REVENUE_COMPANY=""),
                    company("U_6", REVENUE_COMPANY="1.5E+10")])
        p = {k: self.profile(k) for k in ("U_1", "U_2", "U_3", "U_4", "U_5", "U_6")}
        self.assertEqual(p["U_1"]["revenue_amount"], "16461799989.37")
        self.assertEqual(p["U_1"]["is_large_business"], 1)
        self.assertEqual(p["U_2"]["is_large_business"], 0)
        self.assertEqual(p["U_3"]["is_large_business"], 1)
        self.assertEqual(p["U_4"]["revenue_amount"], "0.1000000000000000055511151231257827")
        self.assertIsNone(p["U_5"]["revenue_amount"])
        self.assertIsNone(p["U_5"]["is_large_business"])
        self.assertEqual(p["U_5"]["profile_complete"], 0)
        self.assertEqual(json.loads(p["U_5"]["warnings_json"]), ["REVENUE_COMPANY: значение отсутствует"])
        self.assertEqual(p["U_6"]["revenue_amount"], "15000000000")
        self.assertEqual(self.query("SELECT typeof(revenue_amount) AS t FROM companies "
                                    "WHERE company_id='U_1'")[0]["t"], "text")

    def test_revenue_placeholder_negative_and_invalid(self):
        self.build([company("U_1", REVENUE_COMPANY="1000.0"), company("U_2", REVENUE_COMPANY="1000"),
                    company("U_8", REVENUE_COMPANY="1e3"),
                    company("U_3", REVENUE_COMPANY="-5.5"), company("U_4", REVENUE_COMPANY="12,5"),
                    company("U_5", REVENUE_COMPANY="NaN"), company("U_6", REVENUE_COMPANY="Infinity"),
                    company("U_7", REVENUE_COMPANY="-16461799989.37")])
        stub = "REVENUE_COMPANY: возможная техническая заглушка (1000); значение сохранено"
        for key, stored in (("U_1", "1000.0"), ("U_2", "1000"), ("U_8", "1000")):
            p = self.profile(key)
            self.assertEqual(p["revenue_amount"], stored)
            self.assertEqual(json.loads(p["warnings_json"]), [stub])
            self.assertEqual((p["profile_complete"], p["is_large_business"], p["excluded_reason"]), (0, 0, None))
        self.assertEqual(sorted(r["entity_id"] for r in self.issues("revenue_placeholder_1000")),
                         ["U_1", "U_2", "U_8"])
        negative = "REVENUE_COMPANY: отрицательное значение; требуется проверка, значение сохранено"
        for key, stored in (("U_3", "-5.5"), ("U_7", "-16461799989.37")):
            p = self.profile(key)
            self.assertEqual((p["revenue_amount"], p["is_large_business"], p["profile_complete"],
                              p["excluded_reason"]), (stored, 0, 0, None))
            self.assertEqual(json.loads(p["warnings_json"]), [negative])
        self.assertEqual(sorted(r["entity_id"] for r in self.issues("negative_revenue")), ["U_3", "U_7"])
        invalid = "REVENUE_COMPANY: некорректное или неконечное числовое значение; выручка неизвестна"
        for key in ("U_4", "U_5", "U_6"):
            p = self.profile(key)
            self.assertEqual((p["revenue_amount"], p["is_large_business"], p["profile_complete"]), (None, None, 0))
            # A format error does not also produce missing_value.
            self.assertEqual(json.loads(p["warnings_json"]), [invalid])
        issues = self.issues("invalid_revenue")
        self.assertEqual(sorted(r["entity_id"] for r in issues), ["U_4", "U_5", "U_6"])
        self.assertEqual({r["message"] for r in issues}, {invalid})
        self.assertEqual(self.issues("missing_value"), [])
        # Raw unparseable values are never copied into the catalog.
        dump = json.dumps(self.query("SELECT * FROM source_issues"), ensure_ascii=False)
        self.assertNotIn("12,5", dump)

    def test_identical_duplicates_become_one_profile(self):
        self.build([company("U_1"), company("U_2"), company("U_1", CITY=" Город ")])
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM companies")[0]["n"], 2)
        p = self.profile("U_1")
        self.assertIsNone(p["excluded_reason"])
        # Identical duplicates alone do not make the profile incomplete.
        self.assertEqual(p["profile_complete"], 1)
        self.assertEqual(json.loads(p["warnings_json"]),
                         ["SYNTHETIC_U: идентичные исходные записи; сформирован один профиль"])
        issue, = self.issues("identical_duplicate_rows")
        self.assertEqual((issue["entity_id"], json.loads(issue["record_numbers"])), ("U_1", [1, 3]))
        self.assertEqual(issue["source_file"], "companies.csv")
        self.assertEqual(issue["message"], "SYNTHETIC_U: идентичные исходные записи; сформирован один профиль")
        # Duplicate warning comes first, then field warnings in CSV order.
        self.build([company("U_1", REGION=""), company("U_1", REGION="")], overwrite=True)
        self.assertEqual(json.loads(self.profile("U_1")["warnings_json"]), [
            "SYNTHETIC_U: идентичные исходные записи; сформирован один профиль",
            "REGION: значение отсутствует",
        ])

    def test_conflicting_duplicates_are_excluded_for_any_id(self):
        self.build([company("U_77", CITY="A"), company("U_2"), company("U_77", CITY="B", CL_PRODUCT_LOA_MARK="1.0"),
                    company("U_77", CITY="A")])
        p = self.profile("U_77")
        self.assertEqual(p["excluded_reason"], "conflicting_source_records")
        self.assertEqual(p["profile_complete"], 0)
        attributes = {k: v for k, v in p.items()
                      if k not in {"company_id", "profile_complete", "warnings_json", "excluded_reason"}}
        self.assertTrue(all(v is None for v in attributes.values()), attributes)
        # No mass missing_value for the forced NULL attributes.
        self.assertEqual(json.loads(p["warnings_json"]),
                         ["SYNTHETIC_U: конфликтующие исходные записи; профиль исключён из персонализированного анализа"])
        issues = [r for r in self.issues() if r["entity_id"] == "U_77"]
        self.assertEqual([r["code"] for r in issues], ["conflicting_source_records"])
        self.assertEqual(json.loads(issues[0]["record_numbers"]), [1, 3, 4])
        self.assertEqual(issues[0]["field"], "CL_PRODUCT_LOA_MARK,CITY")
        self.assertEqual(self.query("SELECT * FROM company_groups WHERE company_id='U_77'"), [])

    def test_profile_complete_and_warning_order(self):
        self.build([company("U_1", REGION="", CITY="", MAINOKVED_CODE="4.7", FTS_FLAG="?",
                            REVENUE_COMPANY="1000", ECO_MARK_LABEL="", AMOUNT_WORKERS_SPARK_GRADATION=""),
                    company("U_2", ECO_MARK_LABEL="", FTS_COUNTRY_NAME="", OKFS_NAME=""),
                    company("U_3", AMOUNT_WORKERS_SPARK_GRADATION="")])
        self.assertEqual(json.loads(self.profile("U_1")["warnings_json"]), [
            "MAINOKVED_CODE: некорректный формат; значение неизвестно",
            "AMOUNT_WORKERS_SPARK_GRADATION: значение отсутствует",
            "FTS_FLAG: некорректное значение; признак неизвестен",
            "REVENUE_COMPANY: возможная техническая заглушка (1000); значение сохранено",
            "CITY: значение отсутствует",
            "REGION: значение отсутствует",
        ])
        self.assertEqual(self.profile("U_1")["profile_complete"], 0)
        self.assertIsNone(self.profile("U_1")["okved_code"])
        # Fields outside COMPLETENESS_FIELDS may be empty without warnings.
        self.assertEqual((self.profile("U_2")["profile_complete"], self.profile("U_2")["warnings_json"]), (1, "[]"))
        self.assertIsNone(self.profile("U_2")["eco_stage"])
        # The rare SPARK band is required; its absence alone makes the profile incomplete.
        self.assertEqual(self.profile("U_3")["profile_complete"], 0)
        self.assertEqual(json.loads(self.profile("U_3")["warnings_json"]),
                         ["AMOUNT_WORKERS_SPARK_GRADATION: значение отсутствует"])
        # Every warning has a source issue with the same code and exact text.
        u1 = {(r["field"], r["code"], r["message"]) for r in self.issues() if r["entity_id"] == "U_1"}
        self.assertEqual(u1, {
            ("MAINOKVED_CODE", "invalid_format", "MAINOKVED_CODE: некорректный формат; значение неизвестно"),
            ("AMOUNT_WORKERS_SPARK_GRADATION", "missing_value", "AMOUNT_WORKERS_SPARK_GRADATION: значение отсутствует"),
            ("FTS_FLAG", "invalid_flag", "FTS_FLAG: некорректное значение; признак неизвестен"),
            ("REVENUE_COMPANY", "revenue_placeholder_1000",
             "REVENUE_COMPANY: возможная техническая заглушка (1000); значение сохранено"),
            ("CITY", "missing_value", "CITY: значение отсутствует"),
            ("REGION", "missing_value", "REGION: значение отсутствует"),
        })
        for r in self.query("SELECT warnings_json FROM companies"):
            w = json.loads(r["warnings_json"])
            self.assertEqual(len(w), len(set(w)))

    def test_completeness_list_is_final(self):
        flags = ("CL_PRODUCT_RKO_MARK", "CL_PRODUCT_GAR_MARK", "CL_PRODUCT_LOA_MARK", "CL_PRODUCT_LEA_MARK",
                 "CL_PRODUCT_DEP_MARK", "CL_PRODUCT_ZPP_MARK", "FACTORING_MARK")
        self.assertEqual(set(build_catalog.COMPLETENESS_FIELDS), {
            "GROUP_ID", "CL_TYPE", "MAINOKVED_CODE", "MAINOKVED_NAME", "REVENUE_COMPANY", "REGION", "CITY",
            "AMOUNT_WORKERS_FNS_GRADATION", "AMOUNT_WORKERS_SPARK_GRADATION", "FTS_FLAG", *flags})
        rows = [company(f"U_{i}", **{field: ""}) for i, field in enumerate(build_catalog.COMPLETENESS_FIELDS, 1)]
        self.build(rows)
        for i, field in enumerate(build_catalog.COMPLETENESS_FIELDS, 1):
            p = self.profile(f"U_{i}")
            self.assertEqual(p["profile_complete"], 0, field)
            self.assertEqual(json.loads(p["warnings_json"]), [f"{field}: значение отсутствует"])

    def test_okved_is_text_and_groups(self):
        self.build([company("U_1", MAINOKVED_CODE="49.41.2", GROUP_ID="group_7"),
                    company("U_2", MAINOKVED_CODE="47.10", GROUP_ID="group_7"),
                    company("U_3", GROUP_ID=""), company("U_4", GROUP_ID="bad group")])
        self.assertEqual(self.profile("U_1")["okved_code"], "49.41.2")
        self.assertEqual(self.profile("U_2")["okved_code"], "47.10")
        self.assertEqual(self.query("SELECT typeof(okved_code) AS t FROM companies WHERE company_id='U_2'")[0]["t"],
                         "text")
        groups = self.query("SELECT group_id, company_id FROM company_groups ORDER BY 1, 2")
        self.assertEqual(groups, [{"group_id": "group_7", "company_id": "U_1"},
                                  {"group_id": "group_7", "company_id": "U_2"}])
        self.assertEqual([(r["entity_id"], r["field"]) for r in self.issues("invalid_format")],
                         [("U_4", "GROUP_ID")])
        self.assertEqual(json.loads(self.profile("U_4")["warnings_json"]),
                         ["GROUP_ID: некорректный формат; значение неизвестно"])
        self.assertEqual(json.loads(self.profile("U_3")["warnings_json"]), ["GROUP_ID: значение отсутствует"])

    def provenance(self):
        path = self.root / "catalog.provenance.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_provenance_keeps_raw_values_and_links_to_issues(self):
        rows = [company("U_1", FTS_FLAG="  yes ", REVENUE_COMPANY=" 12,5 "),
                company("U_2", MAINOKVED_CODE=" 4.7"), company("U_2", MAINOKVED_CODE="4.7 "),
                company("U_3", REVENUE_COMPANY="-5", REGION=""), company("U_4", REVENUE_COMPANY="1e3"),
                company(" X_9 ")]
        self.write(rows)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = build_catalog.main(["--companies", str(self.csv), "--output", str(self.out)])
        self.assertEqual(code, 0)
        prov = self.provenance()
        source_sha = hashlib.sha256(self.csv.read_bytes()).hexdigest()
        got = {(p["field"], p["record_number"]): (p["raw_value"], p["code"]) for p in prov}
        self.assertEqual(got, {
            ("FTS_FLAG", 1): ("  yes ", "invalid_flag"),
            ("REVENUE_COMPANY", 1): (" 12,5 ", "invalid_revenue"),
            ("MAINOKVED_CODE", 2): (" 4.7", "invalid_format"),
            ("MAINOKVED_CODE", 3): ("4.7 ", "invalid_format"),
            ("SYNTHETIC_U", 6): (" X_9 ", "invalid_company_id"),
        })
        issues = {r["issue_id"]: r for r in self.issues()}
        for p in prov:
            self.assertEqual(set(p), {"issue_id", "source_file", "source_sha256", "record_number",
                                      "field", "raw_value", "code"})
            issue = issues[p["issue_id"]]
            self.assertEqual((issue["code"], issue["field"]), (p["code"], p["field"]))
            self.assertIn(p["record_number"], json.loads(issue["record_numbers"]))
            self.assertEqual((p["source_file"], p["source_sha256"]), ("companies.csv", source_sha))
        # Raw values stay out of the catalog and stdout; stored values (negative, 1000) are not repeated.
        dump = json.dumps({t: self.query(f"SELECT * FROM {t}") for t in ("companies", "source_issues")},
                          ensure_ascii=False)
        for raw in ("yes", "12,5", " 4.7", "X_9"):
            self.assertNotIn(raw, dump)
            self.assertNotIn(raw, out.getvalue())
        self.assertIn("provenance_records=5", out.getvalue())
        meta = {r["key"]: r["value"] for r in self.query("SELECT * FROM catalog_meta")}
        path = self.root / "catalog.provenance.jsonl"
        self.assertEqual(meta["provenance_records"], "5")
        self.assertEqual(meta["provenance_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_provenance_is_always_written_and_never_clobbered(self):
        self.build([company()])
        path = self.root / "catalog.provenance.jsonl"
        self.assertEqual(path.read_bytes(), b"")
        self.out.unlink()
        path.write_bytes(b"keep")
        with self.assertRaises(build_catalog.BuildError):
            self.build()
        self.assertEqual(path.read_bytes(), b"keep")
        self.assertFalse(self.out.exists())
        custom = self.root / "private" / "p.jsonl"
        custom.parent.mkdir()
        self.build(provenance=custom)
        self.assertTrue(custom.exists())
        self.assertEqual(path.read_bytes(), b"keep")

    def test_provenance_write_failure_fails_the_build(self):
        self.write([company("U_1", FTS_FLAG="x")])
        original = build_catalog.write_provenance

        def broken(path, content):
            raise OSError("disk full")

        build_catalog.write_provenance = broken
        self.addCleanup(setattr, build_catalog, "write_provenance", original)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()) as out:
            code = build_catalog.main(["--companies", str(self.csv), "--output", str(self.out)])
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "catalog.provenance.jsonl").exists())
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_bad_company_ids_are_skipped_with_issues(self):
        rows = [company("U_1"), company(""), company("X_5"), company("U_2")]
        summary = self.build(rows)
        self.assertEqual((summary["records_read"], summary["companies"]), (4, 2))
        self.assertEqual([json.loads(r["record_numbers"]) for r in self.issues("missing_company_id")], [[2]])
        self.assertEqual([json.loads(r["record_numbers"]) for r in self.issues("invalid_company_id")], [[3]])

    def test_wrong_width_record_stops_the_build_and_keeps_previous_pair(self):
        self.build([company("U_1")])
        provenance = self.root / "catalog.provenance.jsonl"
        before = (self.out.read_bytes(), provenance.read_bytes())
        # A valid U_1 plus a shortened U_1 with other attributes must not yield a complete profile.
        short = company("U_1", CITY="Другой")[:-1]
        self.write([company("U_1"), short])
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()) as out:
            code = build_catalog.main(["--companies", str(self.csv), "--output", str(self.out), "--overwrite"])
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("record 2 has 23 fields, expected 24", err.getvalue())
        self.assertNotIn("Другой", err.getvalue())
        self.assertEqual((self.out.read_bytes(), provenance.read_bytes()), before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        # Same for a fresh output: nothing is published.
        fresh = self.root / "fresh.sqlite"
        with self.assertRaises(build_catalog.BuildError):
            build_catalog.build(self.csv, fresh)
        self.assertFalse(fresh.exists())
        self.assertFalse((self.root / "fresh.provenance.jsonl").exists())

    def fail_catalog_publish(self):
        original = build_catalog.publish

        def failing(tmp, target, overwrite):
            if target.suffix == ".sqlite":
                raise OSError("simulated catalog publish failure")
            return original(tmp, target, overwrite)

        build_catalog.publish = failing
        self.addCleanup(setattr, build_catalog, "publish", original)

    def test_overwrite_restores_old_pair_when_catalog_publish_fails(self):
        self.build([company("U_1", FTS_FLAG="old")])
        provenance = self.root / "catalog.provenance.jsonl"
        before = (self.out.read_bytes(), provenance.read_bytes())
        self.assertIn(b'"raw_value":"old"', before[1])
        self.write([company("U_1", FTS_FLAG="new"), company("U_2", CITY="")])
        self.fail_catalog_publish()
        with self.assertRaises(OSError):
            build_catalog.build(self.csv, self.out, overwrite=True, now=NOW)
        # The old, matching pair is back in place.
        self.assertEqual((self.out.read_bytes(), provenance.read_bytes()), before)
        meta = {r["key"]: r["value"] for r in self.query("SELECT * FROM catalog_meta")}
        self.assertEqual(meta["provenance_sha256"], hashlib.sha256(provenance.read_bytes()).hexdigest())
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ["catalog.provenance.jsonl", "catalog.sqlite", "companies.csv"])

    def test_new_pair_is_not_left_half_published_when_catalog_publish_fails(self):
        self.write([company("U_1", FTS_FLAG="x")])
        self.fail_catalog_publish()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()) as out:
            code = build_catalog.main(["--companies", str(self.csv), "--output", str(self.out)])
        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["companies.csv"])

    def test_unparseable_values_inside_conflicting_records(self):
        self.build([company("U_1", REVENUE_COMPANY=" bad ", CITY="A"), company("U_2"),
                    company("U_1", CITY="B", FTS_FLAG=" x"), company("U_1", CITY="C", FTS_FLAG="y ")])
        p = self.profile("U_1")
        self.assertEqual(p["excluded_reason"], "conflicting_source_records")
        self.assertEqual(json.loads(p["warnings_json"]),
                         ["SYNTHETIC_U: конфликтующие исходные записи; профиль исключён из персонализированного анализа"])
        issues = {(r["code"], r["field"]): r for r in self.issues() if r["entity_id"] == "U_1"}
        self.assertEqual(set(issues), {("conflicting_source_records", "FTS_FLAG,REVENUE_COMPANY,CITY"),
                                       ("invalid_revenue", "REVENUE_COMPANY"), ("invalid_flag", "FTS_FLAG")})
        self.assertEqual(json.loads(issues[("invalid_revenue", "REVENUE_COMPANY")]["record_numbers"]), [1])
        self.assertEqual(json.loads(issues[("invalid_flag", "FTS_FLAG")]["record_numbers"]), [3, 4])
        self.assertEqual(issues[("invalid_flag", "FTS_FLAG")]["message"],
                         "FTS_FLAG: некорректное значение; признак неизвестен")
        self.assertEqual(self.issues("missing_value"), [])
        prov = {(x["field"], x["record_number"]): (x["raw_value"], x["code"], x["issue_id"]) for x in self.provenance()}
        self.assertEqual({k: v[:2] for k, v in prov.items()}, {
            ("REVENUE_COMPANY", 1): (" bad ", "invalid_revenue"),
            ("FTS_FLAG", 3): (" x", "invalid_flag"),
            ("FTS_FLAG", 4): ("y ", "invalid_flag"),
        })
        self.assertEqual(prov[("FTS_FLAG", 3)][2], issues[("invalid_flag", "FTS_FLAG")]["issue_id"])
        self.assertEqual(prov[("REVENUE_COMPANY", 1)][2], issues[("invalid_revenue", "REVENUE_COMPANY")]["issue_id"])

    def test_header_problems_fail(self):
        header = list(build_catalog.COMPANIES)
        header[-1] = "CITY"
        self.write([], header=header)
        with self.assertRaises(build_catalog.BuildError):
            build_catalog.build(self.csv, self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_rebuild_is_reproducible_except_built_at(self):
        rows = [company("U_3", REVENUE_COMPANY="1000"), company("U_1", FTS_FLAG="z"),
                company("U_1", FTS_FLAG="z"), company("U_2", CITY="")]

        def snapshot():
            return {t: self.query(f"SELECT * FROM {t} ORDER BY 1, 2")
                    for t in ("companies", "company_groups", "source_issues", "financial_links")} | {
                "meta": self.query("SELECT * FROM catalog_meta WHERE key != 'built_at' ORDER BY key")}

        self.build(rows, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
        first = snapshot()
        provenance = (self.root / "catalog.provenance.jsonl").read_bytes()
        self.assertNotEqual(provenance, b"")
        self.build(rows, overwrite=True, now=datetime(2026, 2, 1, tzinfo=timezone.utc))
        self.assertEqual(first, snapshot())
        self.assertEqual(provenance, (self.root / "catalog.provenance.jsonl").read_bytes())

    def test_existing_output_not_overwritten(self):
        self.write([company()])
        self.out.write_bytes(b"keep")
        with self.assertRaises(build_catalog.BuildError):
            build_catalog.build(self.csv, self.out)
        self.assertEqual(self.out.read_bytes(), b"keep")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = build_catalog.main(["--companies", str(self.csv), "--output", str(self.out)])
        self.assertEqual(code, 2)
        self.assertEqual(self.out.read_bytes(), b"keep")
        build_catalog.build(self.csv, self.out, overwrite=True)
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM companies")[0]["n"], 1)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_demo_ids(self):
        self.write([company("U_10", CL_PRODUCT_LOA_MARK="1.0"), company("U_11", MAINOKVED_CODE="49.41.2"),
                    company("U_12", CITY="A"), company("U_12", CITY="B")])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = build_catalog.main(["--companies", str(self.csv), "--output", str(self.out),
                                       "--demo-ids", "U_10,U_11"])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("demo U_10: client_type=CLIENT okved_code=47.71 loa=1 lea=0 gar=0", text)
        self.assertIn("demo U_11: client_type=CLIENT okved_code=49.41.2", text)
        self.assertIn("issue conflicting_source_records=1", text)
        for ids in ("U_10,U_99", "U_10,U_12", "U_10,not-an-id"):
            target = self.root / f"demo-{ids.replace(',', '_')}.sqlite"
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = build_catalog.main(["--companies", str(self.csv), "--output", str(target),
                                           "--demo-ids", ids])
            self.assertNotEqual(code, 0, ids)
            self.assertFalse(target.exists(), ids)
        self.assertEqual(list(self.root.glob("*.tmp")), [])


class PrivateOutputPathTests(unittest.TestCase):
    """Only synthetic inputs/outputs in disposable repositories, never the project."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q")
        self.csv = self.root / "companies.csv"
        with self.csv.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(build_catalog.COMPANIES)
            writer.writerow(company())
        self.out = self.root / "catalog.sqlite"

    def git(self, directory, *args):
        result = subprocess.run(["git", "-C", str(directory), *args],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def symlink(self, link, target, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"real symlink creation unavailable: {type(exc).__name__}, "
                          f"winerror={getattr(exc, 'winerror', None)}")

    def snapshot(self):
        return {str(p.relative_to(self.root)):
                ("link", os.readlink(p)) if p.is_symlink() else
                ("dir",) if p.is_dir() else ("file", p.read_bytes())
                for p in self.root.rglob("*")}

    def rejected(self, output, provenance=None, overwrite=False,
                 message="private output must be outside Git repositories"):
        before = self.snapshot()
        args = ["--companies", str(self.csv), "--output", str(output)]
        if provenance is not None:
            args += ["--provenance", str(provenance)]
        if overwrite:
            args.append("--overwrite")
        # A forbidden destination must be rejected before source IO or any writes.
        with contextlib.ExitStack() as stack:
            guards = [stack.enter_context(mock.patch.object(build_catalog, name,
                       side_effect=AssertionError(f"too early: {name}")))
                      for name in ("read_companies", "sha256", "provenance_content",
                                   "staging_path", "write_catalog", "write_provenance", "publish_pair")]
            err, out = io.StringIO(), io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                code = build_catalog.main(args)
            self.assertEqual(code, 2)
            self.assertEqual(out.getvalue(), "")
            self.assertIn(message, err.getvalue())
            self.assertNotIn(str(self.root), err.getvalue())
            for guard in guards:
                guard.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_external_outputs_succeed_even_from_repository_cwd(self):
        custom = self.root / "private.git-named-folder"
        custom.mkdir()
        with contextlib.chdir(self.repo):
            build_catalog.build(self.csv, self.out, provenance=custom / "p.jsonl")
        self.assertTrue(self.out.is_file())
        self.assertTrue((custom / "p.jsonl").is_file())
        self.assertFalse((self.repo / "catalog.sqlite").exists())

    def test_absolute_catalog_in_repository_root_rejected(self):
        self.rejected(self.repo / "catalog.sqlite")

    def test_catalog_in_ignored_nested_directory_rejected(self):
        (self.repo / ".gitignore").write_text("data/processed/\n", encoding="utf-8")
        processed = self.repo / "data" / "processed"
        processed.mkdir(parents=True)
        self.rejected(processed / "catalog.sqlite")

    def test_nonexistent_nested_parent_still_rejected(self):
        self.rejected(self.repo / "not-created" / "nested" / "catalog.sqlite")

    def test_custom_provenance_in_other_repository_rejected(self):
        other = self.root / "other-repo"
        other.mkdir()
        self.git(other, "init", "-q")
        self.rejected(self.out, other / "p.jsonl")

    def test_default_provenance_checked_independently(self):
        # Catalog is external; only its default sidecar is a link into a repository.
        target = self.repo / "p.jsonl"
        target.write_bytes(b"previous synthetic provenance")
        self.symlink(self.root / "catalog.provenance.jsonl", target)
        self.rejected(self.out, overwrite=True)

    def test_relative_paths_dot_and_dotdot_rejected(self):
        child = self.repo / "child"
        child.mkdir()
        with contextlib.chdir(child):
            self.rejected(Path("..") / "." / "catalog.sqlite")
        with contextlib.chdir(self.root):
            self.rejected(self.out, Path("repo") / "child" / ".." / "p.jsonl")

    def test_relative_dotdot_external_destination_allowed(self):
        with contextlib.chdir(self.repo):
            build_catalog.build(self.csv, Path("..") / "catalog.sqlite")
        self.assertTrue(self.out.is_file())

    def test_existing_pair_kept_when_repository_marked_after_build(self):
        prov = self.root / "p.jsonl"
        # Create a real, coherent synthetic pair before this folder becomes Git.
        outside = self.root / "delivery"
        outside.mkdir()
        inside = outside / "catalog.sqlite"
        build_catalog.build(self.csv, inside, provenance=prov)
        self.git(outside, "init", "-q")
        self.rejected(inside, prov, overwrite=True)
        self.rejected(inside, prov, overwrite=False)

    def test_custom_forbidden_provenance_keeps_existing_external_pair(self):
        build_catalog.build(self.csv, self.out)
        self.rejected(self.out, self.repo / "p.jsonl", overwrite=True)

    def test_parent_symlink_from_outside_into_repository_rejected(self):
        link = self.root / "link"
        self.symlink(link, self.repo, directory=True)
        self.rejected(link / "new.sqlite")
        self.rejected(self.out, link / "new.jsonl")

    def test_parent_symlink_from_repository_outside_rejected(self):
        link = self.repo / "link"
        self.symlink(link, self.root, directory=True)
        self.rejected(link / "new.sqlite")
        self.rejected(self.out, link / "new.jsonl")

    def test_file_symlink_from_outside_into_repository_rejected(self):
        target = self.repo / "existing.sqlite"
        target.write_bytes(b"synthetic previous result")
        self.symlink(self.out, target)
        self.rejected(self.out, overwrite=True)

    def test_file_symlink_from_repository_outside_rejected(self):
        self.out.write_bytes(b"synthetic previous result")
        link = self.repo / "linked.sqlite"
        self.symlink(link, self.out)
        self.rejected(link, overwrite=True)

    def test_link_dotdot_cannot_hide_repository_traversal(self):
        link = self.root / "link"
        self.symlink(link, self.repo, directory=True)
        self.rejected(link / ".." / "catalog.sqlite")

    def test_broken_symlink_fails_closed(self):
        self.symlink(self.out, self.root / "absent.sqlite")
        self.rejected(self.out, overwrite=True,
                      message="cannot safely verify private output path")

    def test_cyclic_symlink_fails_closed(self):
        self.symlink(self.out, self.out)
        self.rejected(self.out, overwrite=True,
                      message="cannot safely verify private output path")

    def test_access_error_fails_closed_without_exposing_path(self):
        original = Path.lstat

        def denied(path):
            if path == self.out:
                raise PermissionError("sensitive-private-path")
            return original(path)

        with mock.patch.object(Path, "lstat", denied):
            self.rejected(self.out, message="cannot safely verify private output path")

    def test_worktree_git_file_rejected(self):
        self.git(self.repo, "-c", "user.name=Synthetic", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "synthetic")
        worktree = self.root / "worktree"
        self.git(self.repo, "worktree", "add", "--detach", str(worktree), "HEAD")
        self.assertTrue((worktree / ".git").is_file())
        self.rejected(worktree / "catalog.sqlite")
        self.rejected(self.out, worktree / "p.jsonl")


class PaymentCatalogTests(unittest.TestCase):
    setUp = BuildCatalogTests.setUp
    write = BuildCatalogTests.write
    query = BuildCatalogTests.query

    def payments(self, rows=()):
        path = self.root / "payments.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(["BENEFICIARY", "PAYER", "PAY_AMT", "PAY_CNT"])
            writer.writerows(rows)
        return path

    def run_build(self, source, **kwargs):
        self.write([company("U_1"), company("U_7", CITY="A"), company("U_7", CITY="B")])
        return build_catalog.build(self.csv, self.out, payments=source, **kwargs)

    def test_payment_catalog_and_indexes(self):
        source = self.payments([["U_2", "U_1", "1.01", "2"]] * 2 + [
            ["U_1", "U_2", "3", "1"], ["U_7", "U_7", "0", "0"],
            ["U_999", "U_7", "123456789012345678901234567890.000000001", "1"]])
        summary = self.run_build(source)
        meta = {r["key"]: r["value"] for r in self.query("SELECT * FROM catalog_meta")}
        self.assertEqual(meta["etl_version"], "0.5.0")
        self.assertTrue({"schema_version", "etl_version", "built_at", "source_companies_sha256",
                         "source_companies_records", "demo_ids", "provenance_records",
                         "provenance_sha256", "payments_imported"} <= meta.keys())
        self.assertTrue(all(isinstance(value, str) for value in meta.values()))
        self.assertEqual(meta["schema_version"], "1")
        self.assertEqual(meta["payments_imported"], "true")
        self.assertEqual(meta["source_payments_sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertEqual(meta["payments_full_duplicate_groups"], "1")
        self.assertEqual(meta["payments_repeated_pair_extra_records"], "1")
        self.assertEqual(summary["payments"]["payments_record_count"], "5")
        links = self.query("SELECT * FROM financial_links ORDER BY payer_id,beneficiary_id")
        self.assertEqual(len(links), 4)
        self.assertEqual(links[0]["pay_amount"], "2.02")
        self.assertEqual(links[0]["record_count"], 2)
        self.assertEqual(links[2]["is_self_loop"], 1)
        self.assertEqual(links[3]["pay_amount"], "123456789012345678901234567890.000000001")
        db = sqlite3.connect(self.out)
        try:
            indexes = [tuple(r[2] for r in db.execute(f'PRAGMA index_info("{index[1]}")'))
                       for index in db.execute("PRAGMA index_list(financial_links)").fetchall()]
            self.assertIn(("payer_id", "beneficiary_id"), indexes)
            self.assertIn(("beneficiary_id",), indexes)
            self.assertNotIn(("payer_id",), indexes)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        finally:
            db.close()
        self.assertFalse(list(self.root.glob("payments-*")))

    def test_empty_payments(self):
        summary = self.run_build(self.payments())
        self.assertEqual(summary["payments"]["payments_imported"], "true")
        self.assertEqual(summary["payments"]["payments_unique_pairs"], "0")

    def test_bad_source_preserves_previous_pair(self):
        self.run_build(None)
        provenance = build_catalog.default_provenance_path(self.out)
        before = self.out.read_bytes(), provenance.read_bytes()
        source = self.payments([["U_2", "U_1", "1", "1"]])
        with source.open("a", encoding="utf-8") as stream:
            stream.write('"unclosed')
        with self.assertRaises(build_catalog.BuildError):
            self.run_build(source, overwrite=True)
        self.assertEqual(before, (self.out.read_bytes(), provenance.read_bytes()))
        self.assertFalse(list(self.root.glob("*.tmp")))
        self.assertFalse(list(self.root.glob("payments-*")))

    def test_source_mutation_rejected(self):
        source = self.payments([["U_2", "U_1", "1", "1"]])
        original = build_catalog.sha256
        seen = 0

        def changed(path):
            nonlocal seen
            if Path(path) == source:
                seen += 1
                if seen == 2:
                    return "0" * 64
            return original(path)

        with mock.patch.object(build_catalog, "sha256", side_effect=changed):
            with self.assertRaisesRegex(build_catalog.BuildError, "source file changed"):
                self.run_build(source)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_all_input_output_collisions_precede_hashing(self):
        self.write([company()])
        source = self.payments()
        for target in (self.csv, source):
            for field in ("output", "provenance"):
                options = dict(output=self.out, provenance=self.root / "p.jsonl")
                options[field] = target
                with mock.patch.object(build_catalog, "sha256", side_effect=AssertionError("source IO")):
                    with self.assertRaises(build_catalog.BuildError):
                        build_catalog.build(self.csv, payments=source, overwrite=True, **options)

    def test_transfer_corruption_rejected(self):
        source = self.payments([["U_2", "U_1", "1", "1"]])
        tools = build_catalog.payment_tools()
        original = tools.PaymentResult.iter_links

        def corrupt(result):
            for row in original(result):
                yield dict(row, pay_amount=Decimal("999"))

        from decimal import Decimal
        with mock.patch.object(tools.PaymentResult, "iter_links", corrupt):
            with self.assertRaisesRegex(build_catalog.BuildError, "totals mismatch"):
                self.run_build(source)
        self.assertFalse(self.out.exists())

    def test_payment_publication_failure_restores_pair(self):
        self.run_build(None)
        provenance = build_catalog.default_provenance_path(self.out)
        before = self.out.read_bytes(), provenance.read_bytes()
        source = self.payments()
        original = build_catalog.publish

        def fail_catalog(tmp, target, overwrite):
            if target == self.out:
                raise OSError("synthetic publication failure")
            return original(tmp, target, overwrite)

        with mock.patch.object(build_catalog, "publish", side_effect=fail_catalog):
            with self.assertRaises(OSError):
                self.run_build(source, overwrite=True)
        self.assertEqual(before, (self.out.read_bytes(), provenance.read_bytes()))
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_cli_payments(self):
        self.write([company()])
        source = self.payments()
        result = subprocess.run([sys.executable, str(SCRIPTS / "build_catalog.py"),
                                 "--companies", str(self.csv), "--output", str(self.out),
                                 "--payments", str(source)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("payments_imported=true", result.stdout)


if __name__ == "__main__":
    unittest.main()
