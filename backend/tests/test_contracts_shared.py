import json
from pathlib import Path
import subprocess
import sys

import pytest

import app.contracts as contracts
from app.contracts.schema_export import SCHEMA_PATH, public_models, render_schemas
from conftest import CONTRACT_FIXTURES

MANIFEST = json.loads((CONTRACT_FIXTURES / "manifest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("filename,model_name", MANIFEST["fixtures"].items())
def test_shared_fixture_validates_and_roundtrips(filename, model_name):
    model = getattr(contracts, model_name)
    raw = (CONTRACT_FIXTURES / filename).read_text(encoding="utf-8")
    parsed = model.model_validate_json(raw)
    assert json.loads(parsed.model_dump_json()) == json.loads(raw)
    assert model.model_validate_json(parsed.model_dump_json()) == parsed


def test_manifest_covers_every_public_concrete_dto():
    assert MANIFEST["synthetic"] is True
    assert MANIFEST["contract_version"] == "0.2"
    assert set(MANIFEST["fixtures"].values()) == set(public_models())
    assert set(MANIFEST["fixtures"]) == {
        path.name for path in CONTRACT_FIXTURES.glob("*.json") if path.name != "manifest.json"
    }


def test_schema_bundle_is_current_and_deterministic():
    assert SCHEMA_PATH.read_bytes() == render_schemas().encode("utf-8")
    assert render_schemas() == render_schemas()


def test_schema_wire_types_and_local_references():
    schemas = json.loads(render_schemas())["schemas"]
    for name, modes in schemas.items():
        for schema in modes.values():
            def visit(value):
                if isinstance(value, dict):
                    if "$ref" in value:
                        ref = value["$ref"]
                        assert ref.startswith("#/$defs/"), (name, ref)
                        assert ref.removeprefix("#/$defs/") in schema["$defs"]
                    for child in value.values():
                        visit(child)
                elif isinstance(value, list):
                    for child in value:
                        visit(child)
            visit(schema)
    company = schemas["CompanyProfile"]["serialization"]
    assert company["properties"]["company_id"]["type"] == "string"
    assert company["properties"]["okved_code"]["anyOf"] == [{"type": "string"}, {"type": "null"}]
    assert company["properties"]["revenue_amount"]["anyOf"][0]["type"] == "string"
    assert "revenue_amount" in company["required"]
    edge = schemas["GraphEdge"]["serialization"]
    assert edge["properties"]["pay_amount"]["type"] == "string"
    assert schemas["NewsItem"]["validation"]["properties"]["topics"]["items"] == {"type": "string"}
    for model_name in ("ErrorDetail", "TaskError"):
        assert schemas[model_name]["validation"]["properties"]["code"]["type"] == "string"
        assert "enum" not in schemas[model_name]["validation"]["properties"]["code"]
    features = schemas["RelevanceReason"]["validation"]["properties"]["feature"]["enum"]
    assert set(features) == {"industry_match", "product_match", "counterparty_match", "region_match", "role_priority", "freshness"}
    page = schemas["NewsPage"]["validation"]
    assert {"ranking_as_of", "ranking_version"} <= set(page["required"])
    assert schemas["ActorContext"]["validation"]["properties"]["role"]["enum"] == ["ceo", "cfo"]


def test_schema_check_cli_and_stale_detection():
    # Patch only the target path in a child process: never alter the tracked bundle.
    backend = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-m", "app.contracts.schema_export", "--check"], cwd=backend, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    script = """
import tempfile
from pathlib import Path
from unittest.mock import patch
from app.contracts import schema_export
with tempfile.TemporaryDirectory() as directory:
    schema_export.SCHEMA_PATH = Path(directory) / 'schemas.json'
    with patch('sys.argv', ['schema_export', '--check']):
        assert schema_export.main() == 1
    with patch('sys.argv', ['schema_export']):
        assert schema_export.main() == 0
    with patch('sys.argv', ['schema_export', '--check']):
        assert schema_export.main() == 0
    schema_export.SCHEMA_PATH.write_text('{}')
    with patch('sys.argv', ['schema_export', '--check']):
        assert schema_export.main() == 1
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=backend, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_contract_import_has_no_external_io():
    script = """
import sys
def audit(event, args):
    if event in {'sqlite3.connect', 'socket.connect', 'socket.getaddrinfo'}:
        raise AssertionError(event)
sys.addaudithook(audit)
import app.contracts
from app.contracts.schema_export import render_schemas
assert render_schemas()
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
