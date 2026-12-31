"""Offline seed for a dedicated, explicitly configured synthetic runtime."""

import argparse
from datetime import datetime, timezone

from pydantic import ValidationError

from app.config import Settings, load_settings
from app.contracts import NewsItem
from app.demo.news import demo_news, validate_demo_set
from app.storage.news_runtime import NewsRuntimeRepository, RuntimeUnavailable


class SeedRefused(Exception):
    """Unsafe configuration or content: never include private diagnostics."""


def _validate_demo_set(existing: list[NewsItem]) -> None:
    # Only the initializer/seed may accept empty storage, never HTTP reads.
    if existing:
        validate_demo_set(existing)


def seed_news(settings: Settings) -> list[NewsItem]:
    path = settings.runtime_db_path
    if not (settings.demo_mode and settings.synthetic_demo_mode) or path is None:
        raise SeedRefused
    if not path.is_absolute() or "catalog.sqlite" in (
        path.name.casefold(), path.resolve().name.casefold(),
    ):
        raise SeedRefused
    # The repository requires an existing, initialized schema. No implicit init.
    return NewsRuntimeRepository(path).save_many(
        demo_news(datetime.now(timezone.utc)), validate_existing=_validate_demo_set,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed 12 synthetic news items into a dedicated demo runtime")
    parser.parse_args()
    try:
        saved = seed_news(load_settings())
    except (ValidationError, SeedRefused, RuntimeUnavailable, OSError):
        parser.exit(1, "Seed refused; require both demo flags, a dedicated initialized runtime and an unchanged synthetic set\n")
    print(f"Synthetic demo news verified: {len(saved)} items (existing records preserved)")


if __name__ == "__main__":
    main()
