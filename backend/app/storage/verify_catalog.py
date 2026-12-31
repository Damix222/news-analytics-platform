"""Offline operator verification: python -m app.storage.verify_catalog."""

import argparse

from app.config import load_settings
from app.modules.companies.sqlite_repository import SqliteCompanyRepository
from app.modules.errors import CatalogUnavailable


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify externally supplied catalog SHA-256 and schema")
    parser.parse_args()
    try:
        settings = load_settings()
        if settings.synthetic_demo_mode or settings.catalog_db_path is None:
            raise CatalogUnavailable
        meta = SqliteCompanyRepository(
            settings.catalog_db_path, settings.catalog_expected_sha256,
        ).verify()
    except (CatalogUnavailable, ValueError, OSError):
        parser.exit(1, "Catalog verification failed; check trusted checksum, schema and configuration\n")
    print(f'Catalog verified: schema_version={meta["schema_version"]} '
          f'etl_version={meta["etl_version"]} built_at={meta["built_at"]}')


if __name__ == "__main__":
    main()
