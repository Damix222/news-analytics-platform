"""TEST-ONLY schema and invented profiles, not catalog DDL or real company data."""

from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from app.contracts import CompanyProfile

DEMO_IDS = ("U_10101", "U_20202", "U_30303")
EXACT_REVENUE = "987654321098765432109876543210.987654321"


@pytest.fixture
def sqlite_profiles():
    # Only the three demo IDs are shared with the real demo selection.
    # Flags are explicitly assigned, never calculated from invented revenue.
    def profile(company_id, number, large, revenue):
        return CompanyProfile.model_validate({
            "company_id": company_id,
            "display_name": f"Тестовая компания {number}",
            "group_id": None, "client_type": None,
            "okved_code": "00.01", "okved_name": "Тестовая деятельность",
            "revenue_amount": revenue, "is_large_business": large,
            "city": None, "region": None,
            "employee_fns_band": None, "employee_spark_band": None,
            "product_flags": {"rko": True, "gar": False, "loa": None,
                              "lea": False, "dep": None, "zpp": True,
                              "factoring": None},
            "fts_flag": None, "fts_country_name": None,
            "data_quality": {"profile_complete": False,
                             "warnings": ["Синтетический профиль только для тестов"]},
        })

    return [
        profile(DEMO_IDS[2], 3, None, None),
        profile("U_TEST_SECOND_LARGE", 4, True, "2.50"),
        profile(DEMO_IDS[1], 2, False, EXACT_REVENUE),
        profile("U_TEST_OUTSIDE", 5, True, "3.75"),
        profile(DEMO_IDS[0], 1, True, "1.25"),
    ]


@pytest.fixture
def sqlite_catalog(tmp_path: Path, sqlite_profiles):
    # Reserved URI characters exercise percent encoding, not URI options.
    directory = tmp_path / "Тестовый каталог # %"
    directory.mkdir()
    path = directory / "профили %.sqlite"
    # The only writes belong to fixture setup. No committed SQLite artifacts.
    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute(
                "CREATE TABLE test_company_profiles "
                "(company_id TEXT PRIMARY KEY, profile_json TEXT NOT NULL)"
            )
            connection.executemany(
                "INSERT INTO test_company_profiles VALUES (?, ?)",
                [(p.company_id, p.model_dump_json()) for p in sqlite_profiles],
            )
    return path
