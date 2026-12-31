from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app


def test_portfolio_graph():
    app = create_app(Settings(demo_mode=True, synthetic_demo_mode=True, analysis_execution_mode="mock"))
    with TestClient(app) as client:
        for actor in ("demo_ceo", "demo_cfo"):
            headers = {"X-Demo-Actor-Id": actor}
            for company in ("U_10101", "U_20202", "U_30303"):
                url = f"/api/v1/companies/{company}/graph"
                graph = client.get(url, headers=headers).json()
                assert len(graph["nodes"]) == 3 and graph["returned_edges"] == 2
                assert client.get(url + "?limit=1", headers=headers).json()["has_more"]
                assert client.get(url).status_code == 401

