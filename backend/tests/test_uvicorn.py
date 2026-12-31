"""Exercise the documented ASGI entry point through a real loopback server."""

from pathlib import Path
import os
import re
import socket
import subprocess
import sys
import time

import httpx
import pytest

from test_core import assert_envelope


@pytest.mark.parametrize("demo_mode", [False, True])
def test_uvicorn_entry_point(demo_mode):
    backend_dir = Path(__file__).resolve().parents[1]
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]

    # There is a small free-port allocation race; any bind/start failure is
    # reported as a failing smoke test rather than silently skipped.
    process = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(port),
            "--workers", "1", "--no-access-log",
        ],
        cwd=backend_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "DEMO_MODE": str(demo_mode).lower(),
             "SYNTHETIC_DEMO_MODE": "false", "CATALOG_DB_PATH": "", "RUNTIME_DB_PATH": ""},
    )
    logs = ""
    try:
        # OpenAPI is generated lazily on the first request. This smoke checks
        # correctness, not a 500 ms latency SLA under a loaded Windows suite.
        # Keep a bounded request timeout and the separate 10 s startup deadline;
        # requests after startup are never retried to mask application failures.
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False
        ) as client:
            deadline = time.monotonic() + 10
            while True:
                assert process.poll() is None, "Uvicorn exited before readiness"
                try:
                    response = client.get("/api/v1/health")
                    break
                except httpx.TransportError:
                    if time.monotonic() >= deadline:
                        raise AssertionError("Uvicorn did not start within 10 seconds")
                    time.sleep(0.05)
            assert response.status_code == 200
            assert response.json() == {"status": "ok"}
            schema = client.get("/openapi.json")
            assert schema.status_code == 200
            assert "/api/v1/health" in schema.json()["paths"]
            assert "/api/v1/news" in schema.json()["paths"]
            assert client.get("/api/v1/ready").status_code == 503
            assert client.get("/api/v1/me").status_code == 401
            headers = {"X-Demo-Actor-Id": "demo_ceo"}
            me = client.get("/api/v1/me", headers=headers)
            assert me.status_code == (200 if demo_mode else 401)
            if demo_mode:
                assert me.json()["role"] == "ceo"
                assert client.get("/api/v1/me", headers={"X-Demo-Actor-Id": "demo_cfo"}).json()["role"] == "cfo"
            assert client.get("/api/v1/companies", headers=headers).status_code == (503 if demo_mode else 401)
            assert client.get("/api/v1/companies/U_10101", headers=headers).status_code == (503 if demo_mode else 401)
            denied = client.get("/api/v1/companies/U_SECRET", headers=headers)
            assert denied.status_code == (403 if demo_mode else 401)
            if demo_mode:
                assert denied.json()["error"]["code"] == "company_access_denied"
            assert client.get("/api/v1/news", params={
                "company_id": "U_10101",
            }).status_code == 401
            news = client.get("/api/v1/news", params={
                "company_id": "U_10101",
            }, headers=headers)
            assert news.status_code == (503 if demo_mode else 401)
            denied_news = client.get("/api/v1/news", params={
                "company_id": "U_SECRET",
            }, headers=headers)
            assert denied_news.status_code == (403 if demo_mode else 401)
            group = client.get("/api/v1/news", params={
                "company_id": "U_10101", "scope": "group",
            }, headers=headers)
            assert group.status_code == (409 if demo_mode else 401)
            if demo_mode:
                assert group.json()["error"]["code"] == "group_analysis_not_enabled"
    finally:
        process.terminate()
        try:
            logs, _ = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            logs, _ = process.communicate(timeout=5)
        print(logs)


@pytest.mark.parametrize("streaming", [False, True])
def test_uvicorn_does_not_log_private_unhandled_exception(tmp_path, streaming):
    """The real ASGI server must not re-log the exception after a safe 500."""
    backend_dir = Path(__file__).resolve().parents[1]
    private = "synthetic-private-error-marker /private/runtime.sqlite"
    code = '''
import sys
import uvicorn
from app.main import create_app
from starlette.responses import StreamingResponse

app = create_app()

@app.get("/_test/private-error")
async def private_error():
    raise RuntimeError("synthetic-private-error-marker /private/runtime.sqlite")

@app.get("/_test/stream-error")
async def stream_error():
    async def chunks():
        yield b"partial body"
        raise RuntimeError("synthetic-private-error-marker /private/runtime.sqlite")
    return StreamingResponse(chunks())

uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), access_log=False)
'''
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    log_path = tmp_path / "uvicorn.log"
    # Drain to a file: a full stderr pipe can block the server before its 500 body.
    with log_path.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            [sys.executable, "-c", code, str(port)], cwd=backend_dir,
            stdout=output, stderr=subprocess.STDOUT,
            env={**os.environ, "DEMO_MODE": "false", "CATALOG_DB_PATH": "",
                 "SYNTHETIC_DEMO_MODE": "false", "RUNTIME_DB_PATH": "", "PYTHONIOENCODING": "utf-8"},
        )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=1, trust_env=False) as client:
            deadline = time.monotonic() + 10
            while True:
                try:
                    assert client.get("/api/v1/health").status_code == 200
                    break
                except httpx.TransportError:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        pytest.fail("Synthetic error server did not start")
                    time.sleep(0.05)
            if streaming:
                with pytest.raises(httpx.RemoteProtocolError):
                    client.get("/_test/stream-error")
            else:
                response = client.get("/_test/private-error")
                payload = assert_envelope(response, 500, "internal_error")
                assert private not in response.text
            assert client.get("/api/v1/health").status_code == 200
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    logs = log_path.read_text(encoding="utf-8")
    assert re.search(r"req_[0-9a-f]{32}", logs)
    if not streaming:
        assert payload["request_id"] in logs
    assert private not in logs
