"""Synthetic tests only; private datasets are never required."""
import csv
import hashlib
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_csv.py"
SPEC = importlib.util.spec_from_file_location("audit_csv", SCRIPT)
audit_csv = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit_csv)


def company(key="U_1", **overrides):
    row = {c: "" for c in audit_csv.COMPANIES}
    row.update(SYNTHETIC_U=key, MAINOKVED_CODE="01.01", CL_TYPE="CLIENT",
               REVENUE_COMPANY="0", GROUP_ID="group_01_sb")
    row.update({c: "0.0" for c in audit_csv.FLAGS})
    row.update(overrides)
    return [row[c] for c in audit_csv.COMPANIES]


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.paths = {name: self.root / (name + ".csv") for name in audit_csv.SCHEMAS}
        self.write("companies", [company(), company("U_2")])
        self.write("payments", [["U_2", "U_1", "0.10", "1"]])
        self.write("person_links", [["F_01", "", "", "U_1"]])

    def write(self, name, rows, header=None, encoding="utf-8-sig"):
        with self.paths[name].open("w", encoding=encoding, newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(audit_csv.SCHEMAS[name] if header is None else header)
            writer.writerows(rows)

    def run_audit(self, directory="out", **kwargs):
        return audit_csv.audit(self.paths, self.root / directory, **kwargs)

    def test_valid_bom_quoted_multiline_strings_and_unchanged_inputs(self):
        self.write("companies", [company("U_001", CITY='A; "B"\nC', MAINOKVED_CODE="01.01")])
        self.write("payments", [["U_001", "U_001", "0.10", "1.0"]])
        before = {k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in self.paths.items()}
        report = self.run_audit()
        c = report["metrics"]["files"]["companies"]
        self.assertEqual(c["records_read"], 1)
        self.assertEqual(c["header"][0], "SYNTHETIC_U")
        self.assertEqual(c["unique_valid_ids"], 1)
        okved = next(x for x in c["columns"] if x["name"] == "MAINOKVED_CODE")
        self.assertEqual(okved["value_examples"], [{"value": "01.01", "records": 1}])
        self.assertEqual(before, {k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in self.paths.items()})
        self.assertTrue(all(f["input_unchanged"] for f in report["metrics"]["files"].values()))
        self.assertEqual(sorted(p.name for p in (self.root / "out").iterdir()), ["audit.json", "audit.md"])

    def test_exact_large_fractional_totals_and_independent_fields(self):
        huge = "1234567890123456789012345678901234567890.123456789"
        self.write("payments", [["U_2", "U_1", huge, "999999999999999999999999999999"],
                                ["U_2", "U_1", "0.000000001", "1"],
                                ["bad", "U_1", "-0.1", "2"]])
        f = self.run_audit()["metrics"]["files"]["payments"]
        self.assertEqual(f["numeric_totals"]["PAY_AMT"]["sum"],
                         "1234567890123456789012345678901234567890.023456790")
        self.assertEqual(f["numeric_totals"]["PAY_CNT"]["sum"], "1000000000000000000000000000002")
        self.assertEqual(f["numeric_totals"]["PAY_AMT"]["included_records"], 3)
        self.assertEqual(f["pair_excluded_records"], 1)

    def test_empty_zero_na_nonfinite_and_fractional_count(self):
        self.write("payments", [["U_2", "U_1", "", " "], ["U_2", "U_1", "0", "0"],
                                ["U_2", "U_1", "NaN", "1.5"], ["U_2", "U_1", "Infinity", "NaN"],
                                ["U_2", "U_1", "NA", "Infinity"], ["U_2", "U_1", "-1.2", "-2"]])
        totals = self.run_audit()["metrics"]["files"]["payments"]["numeric_totals"]
        for col in ("PAY_AMT", "PAY_CNT"):
            self.assertEqual(totals[col]["excluded_empty"], 1)
            self.assertEqual(totals[col]["excluded_invalid"], 3)
            self.assertEqual(totals[col]["zero_records"], 1)
            self.assertEqual(totals[col]["negative_records"], 1)

    def test_duplicates_pairs_reverse_self_loops_and_coverage(self):
        self.write("companies", [company(), company(), company("U_2"), company("U_2", GROUP_ID="group_02_sb")])
        self.write("payments", [["U_2", "U_1", "1", "1"], ["U_2", "U_1", "1", "1"],
                                ["U_2", "U_1", "2", "1"], ["U_1", "U_2", "3", "1"],
                                ["U_1", "U_1", "4", "1"], ["U_9", "U_1", "5", "1"],
                                ["U_1", "U_9", "6", "1"], ["U_8", "U_9", "7", "1"]])
        self.write("person_links", [["F_1", "", "", "U_1"], ["F_1", "", "", "U_1"],
                                    ["F_2", "", "", "U_2"], ["F_3", "", "", "U_9"]])
        fs = self.run_audit()["metrics"]["files"]
        self.assertEqual(fs["companies"]["identical_only_repeated_ids"], 1)
        self.assertEqual(fs["companies"]["conflicting_ids"], 1)
        self.assertEqual(fs["companies"]["conflict_examples"][0]["differing_fields"], ["GROUP_ID"])
        p = fs["payments"]
        self.assertEqual(p["full_duplicates"], {"groups": 1, "participating_records": 2, "additional_records": 1})
        self.assertEqual(p["repeated_pairs"], {"groups": 1, "participating_records": 3, "additional_records": 2})
        self.assertEqual(p["self_loops"], 1)
        self.assertEqual(p["profile_presence"], {"both": 5, "payer_only": 1, "beneficiary_only": 1, "neither": 1})
        self.assertEqual(p["profile_availability"], {"both": 1, "payer_only": 4, "beneficiary_only": 2, "neither": 1})
        self.assertEqual(fs["person_links"]["profile_references"], {"absent": 1, "conflicting": 1, "unambiguous": 2})
        self.assertEqual(fs["person_links"]["repeated_pairs"]["additional_records"], 1)

    def test_raw_duplicate_comparison_before_strip(self):
        self.write("payments", [["U_2", "U_1", "1", "1"], ["U_2", " U_1 ", "1", "1"]])
        f = self.run_audit()["metrics"]["files"]["payments"]
        self.assertEqual(f["full_duplicates"]["groups"], 0)
        self.assertEqual(f["repeated_pairs"]["groups"], 1)

    def test_missing_duplicate_extra_and_reordered_headers(self):
        self.write("payments", [["U_2", "U_1", "1", "1"]], ["BENEFICIARY", "PAYER", "PAY_AMT", "PAY_AMT"])
        f = self.run_audit()["metrics"]["files"]["payments"]
        self.assertEqual(f["header_check"]["missing"], ["PAY_CNT"])
        self.assertEqual(f["header_check"]["repeated"], ["PAY_AMT"])
        self.assertFalse(f["semantic_checks_available"])
        self.assertEqual(f["numeric_totals"]["PAY_AMT"]["excluded_unusable_header"], 1)
        self.write("payments", [["1", "1", "U_1", "U_2", "extra"]],
                   ["PAY_CNT", "PAY_AMT", "PAYER", "BENEFICIARY", "EXTRA"])
        f = self.run_audit("out2")["metrics"]["files"]["payments"]
        self.assertEqual(f["header_check"]["extra"], ["EXTRA"])
        self.assertFalse(f["header_check"]["order_matches"])
        self.assertTrue(f["semantic_checks_available"])
        self.assertEqual(f["numeric_totals"]["PAY_AMT"]["sum"], "1")

    def test_wrong_width_flag_and_open_category(self):
        self.write("companies", [company(CL_PRODUCT_LOA_MARK="2", CL_TYPE="NEW_CATEGORY")])
        self.write("payments", [["U_1"], ["U_2", "U_1", "0", "0"]])
        fs = self.run_audit()["metrics"]["files"]
        cols = {x["name"]: x for x in fs["companies"]["columns"]}
        self.assertEqual(cols["CL_PRODUCT_LOA_MARK"]["invalid_nonempty"], 1)
        self.assertEqual(cols["CL_TYPE"]["invalid_nonempty"], 0)
        self.assertEqual(fs["payments"]["wrong_width_records"], 1)
        self.assertEqual(fs["payments"]["numeric_totals"]["PAY_AMT"]["excluded_wrong_width"], 1)

    def test_stable_metrics_bounded_examples_and_overwrite_guard(self):
        self.write("person_links", [[f"F_{n}", f"City {n:02}", "", "U_1"] for n in range(20)])
        first = self.run_audit()
        second = self.run_audit("out2")
        self.assertEqual(first["metrics"], second["metrics"])
        col = first["metrics"]["files"]["person_links"]["columns"][1]
        self.assertEqual(col["distinct_raw_values"], 20)
        self.assertEqual(len(col["value_examples"]), 10)
        with self.assertRaisesRegex(audit_csv.AuditError, "already exists"):
            self.run_audit()
        self.assertEqual(first["metrics"], self.run_audit(overwrite=True)["metrics"])

    def test_missing_file_and_cli_safe_error(self):
        self.paths["companies"].unlink()
        with self.assertRaisesRegex(audit_csv.AuditError, "input file not found"):
            self.run_audit()
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = audit_csv.main(["--companies", str(self.paths["companies"]),
                "--payments", str(self.paths["payments"]), "--person-links", str(self.paths["person_links"]),
                "--output-dir", str(self.root / "out")])
        self.assertEqual(code, 1)
        self.assertIn("input file not found", stderr.getvalue())

    def test_strict_encoding_and_cleanup(self):
        self.write("companies", [company(CITY="Город")], encoding="cp1251")
        with self.assertRaisesRegex(audit_csv.AuditError, "strict decoding failed"):
            self.run_audit()
        self.assertEqual(list((self.root / "out").iterdir()), [])
        self.run_audit(encoding="cp1251")

    def test_malformed_csv_stops_with_partial_metrics(self):
        self.paths["payments"].write_text('BENEFICIARY;PAYER;PAY_AMT;PAY_CNT\n"unclosed', encoding="utf-8")
        f = self.run_audit()["metrics"]["files"]["payments"]
        self.assertFalse(f["complete"])
        self.assertEqual(f["erroneous_records"], 1)

    def test_malformed_header_is_reported_without_crash(self):
        self.paths["payments"].write_text('"unclosed header', encoding="utf-8")
        f = self.run_audit()["metrics"]["files"]["payments"]
        self.assertFalse(f["complete"])
        self.assertFalse(f["semantic_checks_available"])
        self.assertEqual(f["records_read"], 0)

    def test_external_control_records_do_not_require_valid_counterpart(self):
        self.write("payments", [["invalid-id", "U_10101", "1", "1"]])
        r = self.run_audit()
        checks = {c["metric"]: c for c in r["metrics"]["comparisons"]}
        self.assertEqual(checks["U_10101.external_source_records"]["observed"], 1)
        self.assertEqual(r["metrics"]["files"]["payments"]["pair_excluded_records"], 1)

    def test_control_expectations_never_replace_observations(self):
        checks = {c["metric"]: c for c in self.run_audit()["metrics"]["comparisons"]}
        c = checks["U_10101.external_source_records"]
        self.assertEqual((c["observed"], c["expected_v0_2"], c["status"]), (0, 164, "mismatch"))

    def assert_profile_checks_unavailable(self, report, reason):
        fs = report["metrics"]["files"]
        index = fs["companies"]["profile_index"]
        self.assertFalse(index["complete"])
        self.assertIn(reason, [r["code"] for r in index["reasons"]])
        self.assertEqual(fs["companies"]["profile_metrics_scope"], "observed_index_only")
        for name in ("payments", "person_links"):
            self.assertEqual(fs[name]["profile_checks"]["status"], "unavailable")
            self.assertEqual(fs[name]["profile_checks"]["reasons"], index["reasons"])
        self.assertIsNone(fs["payments"]["profile_presence"])
        self.assertIsNone(fs["payments"]["profile_availability"])
        self.assertIsNone(fs["payments"]["conflicting_endpoint_records"])
        self.assertIsNone(fs["person_links"]["profile_references"])
        checks = {c["metric"]: c for c in report["metrics"]["comparisons"]}
        for metric in ("companies.unique_valid_ids", "companies.conflicting_ids",
                       "companies.distinct_ids_with_any_revenue_gt_15e9",
                       "payments.both_profiles_present_source_records",
                       "payments.neither_profile_present_source_records",
                       "U_10101.CL_TYPE", "U_428697.conflicting"):
            self.assertEqual(checks[metric]["status"], "unavailable", metric)
            self.assertIsNone(checks[metric]["observed"], metric)
        text = (self.root / "out" / "audit.md").read_text(encoding="utf-8")
        self.assertIn(reason, text)
        self.assertIn("null/unavailable", text)

    def test_unusable_company_header_disables_reference_totals(self):
        header = ["WRONG_ID" if c == "SYNTHETIC_U" else c for c in audit_csv.COMPANIES]
        self.write("companies", [company()], header=header)
        r = self.run_audit()
        self.assert_profile_checks_unavailable(r, "unusable_header")
        self.assertEqual(r["metrics"]["files"]["companies"]["profile_index"]["status"], "unusable")

    def test_truncated_company_csv_keeps_found_profile_only_as_observation(self):
        self.write("companies", [company("U_10101", MAINOKVED_CODE="47.71",
                   CL_PRODUCT_LOA_MARK="1", CL_PRODUCT_LEA_MARK="1", CL_PRODUCT_GAR_MARK="0")])
        with self.paths["companies"].open("a", encoding="utf-8") as f:
            f.write('"unclosed')
        self.write("payments", [["U_9", "U_10101", "0.10", "1"]])
        self.write("person_links", [["F_1", "", "", "U_10101"]])
        r = self.run_audit()
        self.assert_profile_checks_unavailable(r, "csv_parse_error")
        c = r["metrics"]["files"]["companies"]
        self.assertEqual(c["unique_valid_ids"], 1)
        self.assertEqual(c["profile_index"]["status"], "partial")
        self.assertFalse(c["complete"])
        check = next(x for x in r["metrics"]["comparisons"] if x["metric"] == "U_10101.external_source_records")
        self.assertEqual(check["observed"], 1)
        self.assertNotEqual(check["status"], "unavailable")

    def test_wrong_width_company_record_makes_index_partial(self):
        self.write("companies", [company(), ["U_2"]])
        r = self.run_audit()
        self.assert_profile_checks_unavailable(r, "wrong_width_records")
        c = r["metrics"]["files"]["companies"]
        self.assertTrue(c["complete"])
        self.assertEqual(c["profile_index"]["status"], "partial")
        self.assertEqual(c["profile_index"]["reasons"], [{"code": "wrong_width_records", "records": 1}])

    def test_empty_or_invalid_company_id_makes_index_partial(self):
        for key, reason in (("", "empty_company_id"), ("  ", "empty_company_id"), ("invalid", "invalid_company_id")):
            with self.subTest(key=key):
                self.write("companies", [company(), company(key)])
                r = self.run_audit(overwrite=True)
                self.assert_profile_checks_unavailable(r, reason)
                c = r["metrics"]["files"]["companies"]
                self.assertEqual(c["unique_valid_ids"], 1)
                self.assertEqual(c["profile_index"]["status"], "partial")
                self.assertEqual(c["profile_index"]["reasons"], [{"code": reason, "records": 1}])

    def test_complete_index_proves_unknown_profile_despite_optional_gaps(self):
        self.write("companies", [company(CITY="", REGION="", REVENUE_COMPANY="")])
        self.write("payments", [["U_9", "U_1", "0.1", "1"]])
        self.write("person_links", [["F_1", "", "", "U_9"]])
        r = self.run_audit()
        fs = r["metrics"]["files"]
        self.assertEqual(fs["companies"]["profile_index"],
                         {"status": "complete", "usable": True, "complete": True, "reasons": []})
        self.assertEqual(fs["companies"]["profile_metrics_scope"], "full_source")
        self.assertEqual(fs["payments"]["profile_presence"]["payer_only"], 1)
        self.assertEqual(fs["payments"]["profile_availability"]["payer_only"], 1)
        self.assertEqual(fs["person_links"]["profile_references"]["absent"], 1)
        self.assertEqual(fs["payments"]["profile_checks"]["status"], "available")

    def test_unusable_company_index_preserves_independent_payment_metrics(self):
        self.write("payments", [["U_2", "U_1", "0.10", "1"], ["U_2", "U_1", "0.10", "1"],
                                ["U_1", "U_1", "0.20", "2"], ["U_1", "U_2", "0.30", "3"]])
        baseline = self.run_audit("baseline")["metrics"]
        self.write("companies", [company()], header=["WRONG_ID"] + audit_csv.COMPANIES[1:])
        r = self.run_audit()
        self.assert_profile_checks_unavailable(r, "unusable_header")
        p = r["metrics"]["files"]["payments"]
        for key in ("records_read", "numeric_totals", "full_duplicates", "repeated_pairs", "self_loops",
                    "pair_eligible_records", "pair_excluded_records"):
            self.assertEqual(p[key], baseline["files"]["payments"][key], key)
        self.assertEqual(p["numeric_totals"]["PAY_AMT"]["sum"], "0.70")
        self.assertEqual(p["self_loops"], 1)
        independent = ("payments.repeated_pair_additional_records", "payments.full_duplicate_additional_records",
                       "payments.self_loop_source_records", "U_10101.external_source_records")
        before = {c["metric"]: c for c in baseline["comparisons"]}
        after = {c["metric"]: c for c in r["metrics"]["comparisons"]}
        for key in independent:
            self.assertEqual(before[key], after[key], key)

    def test_cli_help(self):
        p = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        self.assertIn("--encoding", p.stdout)
        self.assertIn("--overwrite", p.stdout)


if __name__ == "__main__":
    unittest.main()
