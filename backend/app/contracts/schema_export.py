"""Deterministic schema bundle from public Pydantic exports, without fake routes."""

import argparse
import json
from pathlib import Path

from pydantic import BaseModel

import app.contracts as contracts

SCHEMA_PATH = Path(__file__).resolve().parents[3] / "docs/generated/public-dto-schemas.json"


def public_models() -> dict[str, type[BaseModel]]:
    # The generic Page[T] is exported through its concrete CompanyPage and
    # NewsPage instantiations; an unbound TypeVar has no public item contract.
    return {
        name: getattr(contracts, name)
        for name in sorted(contracts.__all__) if name != "Page"
    }


def schema_bundle() -> dict:
    return {
        "contract_version": "0.2",
        "schemas": {
            name: {
                mode: model.model_json_schema(mode=mode)
                for mode in ("validation", "serialization")
            }
            for name, model in public_models().items()
        },
    }


def render_schemas() -> str:
    return json.dumps(schema_bundle(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if the committed bundle is stale")
    args = parser.parse_args()
    expected = render_schemas().encode("utf-8")
    if args.check:
        if not SCHEMA_PATH.exists() or SCHEMA_PATH.read_bytes() != expected:
            print("Public DTO schemas are stale. Run: python -m app.contracts.schema_export")
            return 1
        print("Public DTO schemas are up to date.")
    else:
        SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
        SCHEMA_PATH.write_bytes(expected)
        print(f"Exported {len(public_models())} public DTO schemas: {SCHEMA_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
