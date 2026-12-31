import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


CONTRACT_FIXTURES = Path(__file__).resolve().parents[2] / "data/fixtures/contracts/v0.2"


@pytest.fixture
def contract_json():
    """Read a fresh copy of the same JSON that frontend can consume."""
    def read(name):
        return json.loads((CONTRACT_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return read


@pytest.fixture
def application():
    return create_app()


@pytest.fixture
def client(application):
    with TestClient(application, raise_server_exceptions=False) as test_client:
        yield test_client
