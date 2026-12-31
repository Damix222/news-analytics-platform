"""Environment configuration; no .env loading, database opening or creation."""

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    app_name: str = Field(default="Alfa Hack API", min_length=1, max_length=100)
    demo_mode: bool = False
    synthetic_demo_mode: bool = False
    catalog_db_path: Path | None = None
    catalog_expected_sha256: str | None = None
    runtime_db_path: Path | None = None
    bank_index_path: Path | None = None
    bank_index_expected_sha256: str | None = None
    # BANK-ACCEPT-01: opt-in; partial values fail closed in AcceptedBankSource.
    bank_accepted_registry_path: Path | None = None
    bank_accepted_registry_expected_sha256: str | None = None
    bank_qa_journal_path: Path | None = None
    bank_qa_journal_expected_sha256: str | None = None
    bank_pdf_dir: Path | None = None
    analysis_execution_mode: Literal["disabled", "mock", "live"] = "disabled"

    @field_validator("catalog_db_path")
    @classmethod
    def absolute_catalog_path(cls, value: Path | None) -> Path | None:
        # Existence/schema checks belong to storage, never app import/liveness.
        if value is not None and not value.is_absolute():
            raise ValueError("CATALOG_DB_PATH must be absolute")
        return value

    @field_validator("runtime_db_path")
    @classmethod
    def absolute_runtime_path(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("RUNTIME_DB_PATH must be absolute")
        return value

    @field_validator("bank_index_path")
    @classmethod
    def absolute_bank_path(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("BANK_INDEX_PATH must be absolute")
        return value

    @property
    def bank_accepted_requested(self) -> bool:
        return any(value is not None for value in (
            self.bank_accepted_registry_path, self.bank_accepted_registry_expected_sha256,
            self.bank_qa_journal_path, self.bank_qa_journal_expected_sha256, self.bank_pdf_dir))

    @model_validator(mode="after")
    def separate_stores(self):
        catalog, runtime = self.catalog_db_path, self.runtime_db_path
        for other in (catalog, runtime):
            bank = self.bank_index_path
            if bank is not None and other is not None and (
                bank.resolve() == other.resolve()
                or (bank.exists() and other.exists() and bank.samefile(other))
            ):
                raise ValueError("Bank index, catalog and runtime must be separate files")
        if self.synthetic_demo_mode and catalog is not None:
            raise ValueError("SYNTHETIC_DEMO_MODE cannot be combined with CATALOG_DB_PATH")
        if catalog is not None and runtime is not None:
            if catalog.resolve() == runtime.resolve() or (
                catalog.exists() and runtime.exists() and catalog.samefile(runtime)
            ):
                raise ValueError("Catalog and runtime must be separate files")
        return self


def load_settings() -> Settings:
    return Settings(
        app_name=os.environ.get("ALFA_APP_NAME", "Alfa Hack API").strip(),
        demo_mode=os.environ.get("DEMO_MODE", "false"),
        synthetic_demo_mode=os.environ.get("SYNTHETIC_DEMO_MODE", "false"),
        catalog_db_path=os.environ.get("CATALOG_DB_PATH") or None,
        catalog_expected_sha256=os.environ.get("CATALOG_EXPECTED_SHA256") or None,
        runtime_db_path=os.environ.get("RUNTIME_DB_PATH") or None,
        analysis_execution_mode=os.environ.get("ANALYSIS_EXECUTION_MODE", "disabled"),
        bank_index_path=os.environ.get("BANK_INDEX_PATH") or None,
        bank_index_expected_sha256=os.environ.get("BANK_INDEX_EXPECTED_SHA256") or None,
        bank_accepted_registry_path=os.environ.get("BANK_ACCEPTED_REGISTRY_PATH") or None,
        bank_accepted_registry_expected_sha256=os.environ.get("BANK_ACCEPTED_REGISTRY_SHA256") or None,
        bank_qa_journal_path=os.environ.get("BANK_QA_JOURNAL_PATH") or None,
        bank_qa_journal_expected_sha256=os.environ.get("BANK_QA_JOURNAL_SHA256") or None,
        bank_pdf_dir=os.environ.get("BANK_PDF_DIR") or None,
    )
