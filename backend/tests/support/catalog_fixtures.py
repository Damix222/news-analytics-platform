"""CAT-01 builder over invented CSV only; no test-specific production DDL."""

from contextlib import closing
import csv
from hashlib import sha256
import sqlite3

import pytest

from scripts.build_catalog import COMPANIES, build

IDS = ("U_10101", "U_20202", "U_30303")
EXACT = "999999999999999999999999999999.12345678901234567890"


def company(key, **changes):
    row = dict.fromkeys(COMPANIES, "")
    row.update(SYNTHETIC_U=key, MAINOKVED_CODE="01.01", MAINOKVED_NAME="Тестовая отрасль",
               CL_TYPE="TEST_CLIENT", GROUP_ID="group_01_test", REVENUE_COMPANY=EXACT,
               CITY="Тестовый город", REGION="Тестовый регион",
               AMOUNT_WORKERS_FNS_GRADATION="Тестовая категория")
    row.update({key: "1" for key in COMPANIES if key.endswith("_MARK")})
    row.update(FTS_FLAG="0", NEGATIVEMARK="0")
    row.update(changes)
    return [row[key] for key in COMPANIES]


def make_catalog(directory, rows=None):
    source, target = directory / "invented.csv", directory / "catalog.sqlite"
    with source.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(COMPANIES)
        writer.writerows(rows if rows is not None else [
            company(IDS[0]), company(IDS[1], REVENUE_COMPANY="1000"),
            company(IDS[2], REVENUE_COMPANY="", CL_PRODUCT_LOA_MARK=""),
            company("U_999999"),
        ])
    build(source, target)
    return target


def checksum(path):
    return sha256(path.read_bytes()).hexdigest()


def mutate(path, sql, parameters=()):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA ignore_check_constraints=ON")
        connection.execute(sql, parameters)


@pytest.fixture
def catalog_path(tmp_path):
    directory = tmp_path / "Каталог # % с пробелами"
    directory.mkdir()
    return make_catalog(directory)
