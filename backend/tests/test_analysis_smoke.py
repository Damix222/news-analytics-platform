"""Offline CLI, real Uvicorn HTTP, six actor/company combinations and restart."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx

from app.contracts import AnalysisStatus, TraceResponse

BACKEND = Path(__file__).resolve().parents[1]


def test_uvicorn_mock_e2e_and_restart(tmp_path):
    path = tmp_path / "runtime.sqlite"
    env = {**os.environ, "DEMO_MODE": "true", "SYNTHETIC_DEMO_MODE": "true",
           "RUNTIME_DB_PATH": str(path), "CATALOG_DB_PATH": "", "ANALYSIS_EXECUTION_MODE": "mock"}
    for command in (("app.storage.news_runtime", "--init"), ("app.demo.seed_news",), ("app.demo.seed_news",)):
        result = subprocess.run([sys.executable, "-m", *command], cwd=BACKEND, env=env,
                                capture_output=True, timeout=20)
        assert result.returncode == 0, result.stderr
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    completed = []
    routes = set()
    for restart in (False, True, "disabled"):
        env["ANALYSIS_EXECUTION_MODE"] = "disabled" if restart == "disabled" else "mock"
        log_path = tmp_path / f"uvicorn-{restart}.log"
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                 "--port", str(port), "--workers", "1"], cwd=BACKEND, env=env,
                stdout=log, stderr=subprocess.STDOUT,
            )
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=4, trust_env=False) as client:
                deadline = time.monotonic() + 15
                while True:
                    assert process.poll() is None, log_path.read_text(encoding="utf-8")
                    try:
                        if client.get("/api/v1/health").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    assert time.monotonic() < deadline
                    time.sleep(.05)
                assert client.get("/api/v1/ready").status_code == 200
                paths = client.get("/openapi.json").json()["paths"]
                assert "/api/v1/analyses/{analysis_id}/trace" in paths
                if restart:
                    if restart == "disabled":
                        headers, state, _ = completed[0]
                        response = client.post("/api/v1/analyses", headers=headers, json={
                            "company_id": state.insight.company_id, "news_id": state.insight.news_id,
                        })
                        assert response.status_code == 503
                        assert response.json()["error"]["code"] == "analysis_execution_disabled"
                    for headers, state, traces in completed:
                        assert AnalysisStatus.model_validate(client.get(
                            f"/api/v1/analyses/{state.analysis_id}", headers=headers).json()) == state
                        assert client.get(f"/api/v1/analyses/{state.analysis_id}/trace", headers=headers).json() == traces
                    continue
                # A live HTTP owner blocks offline migration and a second worker.
                result = subprocess.run([sys.executable, "-m", "app.storage.news_runtime", "--migrate-v1-v2"],
                                        env=env, cwd=BACKEND, capture_output=True, timeout=20)
                assert result.returncode == 1
                headers = {"X-Demo-Actor-Id": "demo_ceo"}
                news = client.get("/api/v1/news", params={"company_id": "U_10101"}, headers=headers).json()["items"][0]["news"]
                news_id = news["news_id"]
                assert client.get(f"/api/v1/news/{news_id}", headers=headers).json() == news
                routes.update(("GET /api/v1/health", "GET /api/v1/ready", "GET /openapi.json",
                               "GET /api/v1/news", "GET /api/v1/news/{news_id}"))
                for actor in ("demo_ceo", "demo_cfo"):
                    headers = {"X-Demo-Actor-Id": actor}
                    assert client.get("/api/v1/me", headers=headers).json()["role"] == actor[5:]
                    assert client.get("/api/v1/companies", headers=headers).status_code == 200
                    for company_id in ("U_10101", "U_20202", "U_30303"):
                        response = client.post("/api/v1/analyses", headers=headers,
                                               json={"company_id": company_id, "news_id": news_id})
                        assert response.status_code == 202
                        state = AnalysisStatus.model_validate(response.json())
                        assert state.status == "queued" and state.insight is None
                        deadline = time.monotonic() + 8
                        while True:
                            state = AnalysisStatus.model_validate(client.get(
                                f"/api/v1/analyses/{state.analysis_id}", headers=headers).json())
                            if state.status in ("completed", "failed"):
                                break
                            assert time.monotonic() < deadline
                            time.sleep(.01)
                        assert state.status == "completed" and state.llm_mode == "mock"
                        assert state.insight.role == actor[5:] and state.insight.company_id == company_id
                        traces = client.get(f"/api/v1/analyses/{state.analysis_id}/trace", headers=headers).json()
                        assert len(TraceResponse.model_validate(traces).items) == 2
                        completed.append((headers, state, traces))
                        print("MOCK_E2E " + json.dumps({
                            "actor": actor, "company_id": company_id, "news_id": news_id,
                            "analysis_id": state.analysis_id, "status": state.status, "llm_mode": state.llm_mode,
                            "trace_steps": [t["tool_name"] for t in traces["items"]],
                        }))
                routes.update(("GET /api/v1/me", "GET /api/v1/companies", "POST /api/v1/analyses",
                               "GET /api/v1/analyses/{analysis_id}", "GET /api/v1/analyses/{analysis_id}/trace"))
                print("MOCK_HTTP_ROUTES " + json.dumps(sorted(routes)))
                assert client.get(f"/api/v1/analyses/{completed[0][1].analysis_id}",
                                  headers={"X-Demo-Actor-Id": "demo_cfo"}).status_code == 404
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        assert "Traceback" not in log_path.read_text(encoding="utf-8")
    path.unlink()  # Includes Windows handle-release verification after real shutdown.
