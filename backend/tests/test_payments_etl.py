"""Small synthetic sources only; never opens the real competition dataset."""
import csv
from decimal import Decimal, Inexact, Rounded, localcontext
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from unittest import mock

import pytest

from scripts import payments_etl as etl


@pytest.fixture
def workspace():
    # pytest's base temp can be configured inside Git; use the OS private temp.
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory)


def write_source(workspace, rows=(), header=etl.HEADER):
    source = workspace / "synthetic.csv"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(header)
        writer.writerows(rows)
    return source


def calculate(source, workspace, **kwargs):
    before = set(workspace.iterdir())
    checksum = hashlib.sha256(source.read_bytes()).digest()
    with etl.aggregate_payments(source, work_dir=workspace, **kwargs) as result:
        summary, links = result.summary.copy(), list(result.iter_links())
        assert len(list(workspace.glob("payments-*"))) == 1
        assert result._connection.execute("PRAGMA database_list").fetchone()[2]
    assert set(workspace.iterdir()) == before
    assert hashlib.sha256(source.read_bytes()).digest() == checksum
    return summary, links


def test_direction_duplicates_self_unknown_zero_and_totals(workspace):
    source = write_source(workspace, [
        ["U_2", "U_1", "10.10", "2"],
        ["U_2", "U_1", "10.10", "2"],
        ["U_2", "U_1", "0.001", "1.0"],
        ["U_1", "U_2", "3", "4"],
        ["U_9", "U_9", "0", "0"],
        ["U_999999", "U_888888", "2.5", "1"],
    ])
    summary, links = calculate(source, workspace, batch_size=2)
    pairs = {(row["payer_id"], row["beneficiary_id"]): row for row in links}
    assert pairs["U_1", "U_2"]["pay_amount"] == Decimal("20.201")
    assert pairs["U_1", "U_2"]["pay_count"] == 5
    assert pairs["U_1", "U_2"]["record_count"] == 3
    assert pairs["U_2", "U_1"]["pay_amount"] == Decimal("3")
    assert pairs["U_9", "U_9"]["is_self_loop"] is True
    assert pairs["U_888888", "U_999999"]["is_self_loop"] is False
    assert summary == dict(
        source_records=6, accepted_records=6, unique_pairs=4,
        self_loop_records=1, self_loop_pairs=1, zero_amount_records=1,
        zero_count_records=1,
        repeated_pair_groups=1, repeated_pair_records=3, repeated_pair_extra_records=2,
        full_duplicate_groups=1, full_duplicate_records=2, full_duplicate_extra_records=1,
        source_pay_amount=Decimal("25.701"), source_pay_count=10,
        aggregated_pay_amount=Decimal("25.701"), aggregated_pay_count=10,
        record_count=6)


def test_exact_money_independent_of_decimal_context(workspace):
    whole = "12345678901234567890123456789012345678901234567890"
    fraction = "0.00000000000000000000000000000000000000000000000001"
    source = write_source(workspace, [
        ["U_2", "U_1", whole, "1"],
        ["U_2", "U_1", fraction, "1"],
        ["U_3", "U_1", "1e-50", "1"],
    ])
    with localcontext() as context:
        context.prec = 3
        context.Emax, context.Emin = 10, -10
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        summary, links = calculate(source, workspace, batch_size=1)
        assert context.prec == 3
    assert links[0]["pay_amount"] == Decimal(whole + "." + "0" * 49 + "1")
    assert summary["source_pay_amount"] == Decimal(whole + "." + "0" * 49 + "2")
    assert summary["source_pay_amount"] == summary["aggregated_pay_amount"]


def test_count_boundary_and_global_total(workspace):
    source = write_source(workspace, [
        ["U_2", "U_1", "1", str(etl.SQLITE_MAX - 1)],
        ["U_2", "U_1", "1", "1"],
        ["U_3", "U_1", "1", "1"],
    ])
    summary, links = calculate(source, workspace)
    assert links[0]["pay_count"] == etl.SQLITE_MAX
    assert summary["source_pay_count"] == etl.SQLITE_MAX + 1
    assert summary["aggregated_pay_count"] == etl.SQLITE_MAX + 1


@pytest.mark.parametrize("field,value,code", [
    ("PAYER", "", "invalid_id"),
    ("BENEFICIARY", "private-bad-id", "invalid_id"),
    ("PAYER", "F_1", "invalid_id"),
    ("PAY_AMT", "", "invalid_number"),
    ("PAY_CNT", "", "invalid_number"),
    ("PAY_AMT", "private-not-a-number", "invalid_number"),
    ("PAY_CNT", "NaN", "invalid_number"),
    ("PAY_AMT", "Infinity", "invalid_number"),
    ("PAY_AMT", "NaN", "invalid_number"),
    ("PAY_CNT", "Infinity", "invalid_number"),
    ("PAY_AMT", "1_000", "invalid_number"),
    ("PAY_AMT", "-0.01", "negative_value"),
    ("PAY_CNT", "-1", "negative_value"),
    ("PAY_CNT", "1.5", "non_integral_count"),
    ("PAY_CNT", str(etl.SQLITE_MAX + 1), "count_overflow"),
    ("PAY_CNT", "1e100", "count_overflow"),
])
def test_invalid_value_rejects_entire_calculation(workspace, field, value, code):
    row = ["U_2", "U_1", "1", "1"]
    row[etl.HEADER.index(field)] = value
    source = write_source(workspace, [["U_3", "U_1", "1", "1"], row])
    before = source.read_bytes()
    with pytest.raises(etl.PaymentError) as error:
        with etl.aggregate_payments(source, work_dir=workspace, batch_size=1):
            pytest.fail("partial result must never be yielded")
    assert error.value.code == code
    assert error.value.record_number == 2
    assert error.value.field == field
    assert "private-" not in str(error.value)
    assert source.read_bytes() == before
    assert list(workspace.iterdir()) == [source]


def test_pair_count_overflow_after_committed_batch(workspace):
    source = write_source(workspace, [
        ["U_2", "U_1", "1", str(etl.SQLITE_MAX)], ["U_2", "U_1", "1", "1"]])
    with pytest.raises(etl.PaymentError, match="count_overflow"):
        with etl.aggregate_payments(source, work_dir=workspace, batch_size=1):
            pytest.fail("must not yield")
    assert list(workspace.iterdir()) == [source]


@pytest.mark.parametrize("header", [(), ("PAYER",),
    ("PAYER", "PAYER", "PAY_AMT", "PAY_CNT"), (*etl.HEADER, "EXTRA")])
def test_bad_header(workspace, header):
    source = write_source(workspace, header=header)
    with pytest.raises(etl.PaymentError, match="invalid_header"):
        with etl.aggregate_payments(source, work_dir=workspace):
            pytest.fail("must not yield")
    assert list(workspace.iterdir()) == [source]


@pytest.mark.parametrize("content,code", [
    (b"", "invalid_header"),
    (b"BENEFICIARY;PAYER;PAY_AMT;PAY_CNT\nU_2;U_1;1\n", "invalid_width"),
    (b"BENEFICIARY;PAYER;PAY_AMT;PAY_CNT\nU_2;U_1;1;1;extra\n", "invalid_width"),
    (b'BENEFICIARY;PAYER;PAY_AMT;PAY_CNT\n"unterminated', "invalid_csv"),
    (b'BENEFICIARY;PAYER;PAY_AMT;PAY_CNT\n"U_2"x;U_1;1;1', "invalid_csv"),
    (b"BENEFICIARY;PAYER;PAY_AMT;PAY_CNT\n\xff;U_1;1;1", "invalid_csv"),
    (b"BENEFICIARY;PAYER;PAY_AMT;PAY_CNT\n\n", "invalid_width"),
])
def test_bad_file(workspace, content, code):
    source = workspace / "synthetic.csv"
    source.write_bytes(content)
    with pytest.raises(etl.PaymentError, match=code):
        with etl.aggregate_payments(source, work_dir=workspace):
            pytest.fail("must not yield")
    assert list(workspace.iterdir()) == [source]


def test_logical_record_number_for_multiline_field(workspace):
    source = write_source(workspace, [["U_2", "U_1", "1", "1"],
                                      ["U_3", "U_1", "private\nvalue", "1"]])
    with pytest.raises(etl.PaymentError) as error:
        with etl.aggregate_payments(source, work_dir=workspace):
            pytest.fail("must not yield")
    assert error.value.record_number == 2
    assert "private" not in str(error.value)


def test_empty_dataset(workspace):
    summary, links = calculate(write_source(workspace), workspace)
    assert not links
    assert all(value == 0 for value in summary.values())


def test_repeat_order_ids_and_numeric_equivalents_are_not_full_duplicates(workspace):
    rows = [["U_2", "U_1", "1.00", "1.0"], ["U_2", "U_1", "1e0", "1"],
            ["U_1", "U_2", "3.5", "1"]]
    source = write_source(workspace, rows)
    first = calculate(source, workspace)
    assert calculate(source, workspace) == first
    write_source(workspace, list(reversed(rows)))
    assert calculate(source, workspace) == first
    assert first[0]["repeated_pair_groups"] == 1
    assert first[0]["repeated_pair_records"] == 2
    assert first[0]["repeated_pair_extra_records"] == 1
    assert first[0]["full_duplicate_groups"] == 0
    assert first[0]["full_duplicate_records"] == 0
    assert first[0]["full_duplicate_extra_records"] == 0
    assert etl.edge_id("U_1", "U_2") != etl.edge_id("U_2", "U_1")
    payload = b'["payments-v1","U_1","U_2"]'
    assert etl.edge_id("U_1", "U_2") == "payments-v1_" + hashlib.sha256(payload).hexdigest()


def test_payment_reference_validates_with_real_claim():
    from app.contracts.insights import Claim
    from pydantic import ValidationError

    identifier = etl.edge_id("U_1", "U_2")
    assert identifier == "payments-v1_4f52f421c1328983f81f01742d73925e6b9964e9159bdc3a161d6482d71526ae"
    assert identifier == etl.edge_id("U_1", "U_2")
    assert identifier != etl.edge_id("U_2", "U_1")
    data = dict(claim_id="synthetic_payment_claim", kind="payment_fact",
                text="Synthetic observed payment.", uncertainty=None,
                source_refs=["payment:" + identifier])
    claim = Claim.model_validate(data)
    assert claim.source_refs == ["payment:" + identifier]
    assert Claim.model_validate_json(claim.model_dump_json()) == claim
    with pytest.raises(ValidationError):
        Claim.model_validate(dict(data, source_refs=["payment:" + identifier.replace("_", ":", 1)]))


def test_repetition_groups_participating_and_extra_records(workspace):
    a = ["U_2", "U_1", "10.10", "2"]
    b = ["U_2", "U_1", "0.001", "1.0"]
    reverse = ["U_1", "U_2", "10.10", "2"]
    source = write_source(workspace, [a, b, reverse, a, b, reverse, a,
                                     ["U_9", "U_9", "0", "0"],
                                     ["U_99", "U_88", "10.10", "2"]])
    first = calculate(source, workspace, batch_size=2)
    summary, links = first
    assert summary["source_records"] == summary["accepted_records"] == summary["record_count"] == 9
    assert summary["unique_pairs"] == 4
    assert (summary["repeated_pair_groups"], summary["repeated_pair_records"],
            summary["repeated_pair_extra_records"]) == (2, 7, 5)
    assert (summary["full_duplicate_groups"], summary["full_duplicate_records"],
            summary["full_duplicate_extra_records"]) == (3, 7, 4)
    assert summary["source_pay_amount"] == summary["aggregated_pay_amount"] == Decimal("60.602")
    assert summary["source_pay_count"] == summary["aggregated_pay_count"] == 14
    pairs = {(link["payer_id"], link["beneficiary_id"]): link for link in links}
    assert pairs["U_1", "U_2"]["record_count"] == 5
    assert pairs["U_2", "U_1"]["record_count"] == 2
    assert calculate(source, workspace, batch_size=1) == first


def test_full_duplicates_preserve_field_spelling_and_whitespace(workspace):
    source = write_source(workspace, [
        ["U_2", "U_1", "1", "1"], ["U_2", "U_1", "1.0", "1"],
        ["U_2", "U_1", "1", "1.0"], [" U_2", "U_1", "1", "1"],
        ["U_2", " U_1 ", "1", "1"], ["U_2", "U_1", " 1 ", "1"],
        ["U_2", "U_1", "1", " 1 "], ["U_2", "U_1", "1", "1"],
    ])
    summary, links = calculate(source, workspace)
    assert summary["repeated_pair_records"] == 8
    assert summary["repeated_pair_extra_records"] == 7
    assert summary["full_duplicate_groups"] == 1
    assert summary["full_duplicate_records"] == 2
    assert summary["full_duplicate_extra_records"] == 1
    assert links[0]["pay_amount"] == Decimal(8)
    assert links[0]["pay_count"] == links[0]["record_count"] == 8


def test_reordered_header(workspace):
    header = ("PAY_CNT", "PAY_AMT", "PAYER", "BENEFICIARY")
    source = write_source(workspace, [["1", "2", "U_1", "U_2"]], header)
    assert calculate(source, workspace)[1][0]["payer_id"] == "U_1"


def test_missing_source_and_unknown_encoding(workspace):
    for source, encoding, code in [
        (workspace / "missing.csv", "utf-8-sig", "source_unavailable"),
        (write_source(workspace), "invalid-codec-name", "unknown_encoding"),
    ]:
        with pytest.raises(etl.PaymentError, match=code):
            with etl.aggregate_payments(source, work_dir=workspace, encoding=encoding):
                pytest.fail("must not yield")
    assert not list(workspace.glob("payments-*"))


def test_consumer_exception_closes_connection_and_cleans_up(workspace):
    source = write_source(workspace, [["U_2", "U_1", "1", "1"]])
    with pytest.raises(RuntimeError, match="consumer failed"):
        with etl.aggregate_payments(source, work_dir=workspace) as result:
            connection = result._connection
            raise RuntimeError("consumer failed")
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")
    with pytest.raises(etl.PaymentError, match="result_closed"):
        list(result.iter_links())
    assert list(workspace.iterdir()) == [source]


def test_consumer_sqlite_exception_is_not_relabelled(workspace):
    source = write_source(workspace)
    with pytest.raises(sqlite3.OperationalError, match="consumer failed"):
        with etl.aggregate_payments(source, work_dir=workspace):
            raise sqlite3.OperationalError("consumer failed")
    assert list(workspace.iterdir()) == [source]


def test_partially_consumed_iterator_cleanup(workspace):
    source = write_source(workspace, [["U_2", "U_1", "1", "1"],
                                      ["U_3", "U_1", "2", "1"]])
    with etl.aggregate_payments(source, work_dir=workspace) as result:
        iterator = result.iter_links()
        assert next(iterator)["payer_id"] == "U_1"
    iterator.close()
    assert list(workspace.iterdir()) == [source]


def test_storage_exception_cleanup(workspace):
    source = write_source(workspace)
    with mock.patch.object(etl, "_calculate", side_effect=sqlite3.OperationalError("private-path")):
        with pytest.raises(etl.PaymentError, match="storage_error") as error:
            with etl.aggregate_payments(source, work_dir=workspace):
                pytest.fail("must not yield")
    assert "private-path" not in str(error.value)
    assert list(workspace.iterdir()) == [source]


@pytest.mark.parametrize("batch_size", [0, -1, 1.5, True])
def test_invalid_batch_size(workspace, batch_size):
    with pytest.raises(etl.PaymentError, match="invalid_batch_size"):
        with etl.aggregate_payments(workspace / "missing", work_dir=workspace,
                                    batch_size=batch_size):
            pytest.fail("must not yield")
    assert not list(workspace.iterdir())


def test_workspace_git_and_onedrive_rejected_before_source_open(workspace):
    for name, code in [("repository", "unsafe_workspace"),
                       ("OneDrive - Example", "workspace_in_onedrive")]:
        directory = workspace / name
        directory.mkdir()
        if name == "repository":
            (directory / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
        with pytest.raises(etl.PaymentError, match=code):
            with etl.aggregate_payments(workspace / "missing", work_dir=directory):
                pytest.fail("must not yield")
        assert not list(directory.glob("payments-*"))


def test_nonexistent_workspace(workspace):
    with pytest.raises(etl.PaymentError, match="workspace_unavailable"):
        with etl.aggregate_payments(workspace / "missing", work_dir=workspace / "missing-dir"):
            pytest.fail("must not yield")


def test_custom_onedrive_root_rejected(workspace):
    directory = workspace / "custom-sync-root"
    directory.mkdir()
    with mock.patch.dict(os.environ, {"OneDriveCommercial": str(directory)}):
        with pytest.raises(etl.PaymentError, match="workspace_in_onedrive"):
            with etl.aggregate_payments(workspace / "missing", work_dir=directory):
                pytest.fail("must not yield")
    assert not list(directory.iterdir())


def test_workspace_creation_error_is_safe(workspace):
    with mock.patch.object(etl.tempfile, "TemporaryDirectory", side_effect=OSError("private-path")):
        with pytest.raises(etl.PaymentError, match="workspace_unavailable") as error:
            with etl.aggregate_payments(workspace / "missing", work_dir=workspace):
                pytest.fail("must not yield")
    assert "private-path" not in str(error.value)


def test_sibling_import_for_future_builder_cli():
    scripts = Path(etl.__file__).parent
    completed = subprocess.run([sys.executable, "-c", "import payments_etl"],
                               cwd=scripts, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
