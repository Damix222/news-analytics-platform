"""Probe regressions using synthetic credentials and an in-memory transport."""

import json
from pathlib import Path

import httpx
import pytest

from app.modules.ai import probe_llm as probe


API_KEY = "synthetic-probe-key-do-not-log"
PRIVATE_DETAIL = "synthetic-private-provider-detail"


@pytest.fixture
def config(monkeypatch):
    values = {
        "LLM_BASE_URL": "https://example.test/v1",
        "LLM_API_KEY": API_KEY,
        "LLM_MODEL_ID": "synthetic-model",
        "LLM_TIMEOUT_SECONDS": "30",
    }
    for name in values:
        monkeypatch.delenv(name, raising=False)
    # Never read the developer's real .env or send requests to a real provider.
    monkeypatch.setattr(probe, "load_env", lambda: dict(values))
    return values


@pytest.fixture
def mock_provider(monkeypatch):
    original_client = httpx.Client
    requests = []

    def install(result):
        def handle(request):
            requests.append(request)
            if isinstance(result, Exception):
                raise result
            return result

        def client(**kwargs):
            return original_client(transport=httpx.MockTransport(handle), **kwargs)

        monkeypatch.setattr(probe.httpx, "Client", client)
        return requests

    return install


def assert_private_output_absent(capsys):
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert API_KEY not in output
    assert API_KEY[:3] not in output
    assert PRIVATE_DETAIL not in output
    assert "error_body=" not in output
    return output


def test_load_env_reads_pairs_and_ignores_comments(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n\nLLM_BASE_URL=https://example.test/v1\nLLM_API_KEY=secret\n",
        encoding="utf-8",
    )
    values = probe.load_env(env_file)
    assert values["LLM_BASE_URL"] == "https://example.test/v1"
    assert values["LLM_API_KEY"] == "secret"
    assert "# comment" not in values


def test_load_env_missing_file_is_empty(tmp_path: Path):
    assert probe.load_env(tmp_path / "absent.env") == {}


def test_env_overrides_dotenv_for_credentials_model_url_and_timeout(
    config, monkeypatch, mock_provider, capsys,
):
    monkeypatch.setenv("LLM_BASE_URL", "https://expert.example.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "expert-own-key")
    monkeypatch.setenv("LLM_MODEL_ID", "expert-model")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "7")
    requests = mock_provider(httpx.Response(200, json={
        "choices": [{"message": {"content": " ok\n"}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 1},
    }))
    assert probe.main() == 0
    assert len(requests) == 1
    sent = requests[0]
    assert str(sent.url) == "https://expert.example.test/v1/chat/completions"
    assert sent.headers["Authorization"] == "Bearer expert-own-key"
    assert json.loads(sent.content)["model"] == "expert-model"
    assert set(sent.extensions["timeout"].values()) == {7.0}
    output = assert_private_output_absent(capsys)
    assert "expert-own-key" not in output
    assert "reply_ok=true" in output
    assert "usage_prompt_tokens=12" in output
    assert "usage_completion_tokens=1" in output


def test_dotenv_is_used_when_environment_is_absent(config, mock_provider, capsys):
    requests = mock_provider(httpx.Response(200, json={
        "choices": [{"message": {"content": "ok"}}],
    }))
    assert probe.main() == 0
    assert requests[0].headers["Authorization"] == f"Bearer {API_KEY}"
    assert str(requests[0].url) == "https://example.test/v1/chat/completions"
    assert json.loads(requests[0].content)["model"] == config["LLM_MODEL_ID"]
    assert set(requests[0].extensions["timeout"].values()) == {30.0}
    assert_private_output_absent(capsys)


@pytest.mark.parametrize("source", ["dotenv", "environment"])
def test_http_url_is_rejected_before_any_request(
    config, monkeypatch, mock_provider, capsys, source,
):
    insecure_url = "http://example.test/v1"
    if source == "dotenv":
        config["LLM_BASE_URL"] = insecure_url
    else:
        monkeypatch.setenv("LLM_BASE_URL", insecure_url)
    requests = mock_provider(httpx.Response(200, json={
        "choices": [{"message": {"content": "ok"}}],
    }))
    assert probe.main() == 2
    assert requests == []
    assert "CONFIG ERROR:" in assert_private_output_absent(capsys)


@pytest.mark.parametrize("name", ["LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL_ID"])
def test_empty_environment_override_does_not_use_dotenv(
    config, monkeypatch, mock_provider, capsys, name,
):
    monkeypatch.setenv(name, "")
    requests = mock_provider(httpx.Response(200))
    assert probe.main() == 2
    assert requests == []
    assert_private_output_absent(capsys)


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_http_errors_do_not_echo_provider_response(config, mock_provider, capsys, status):
    mock_provider(httpx.Response(status, text=f"{API_KEY}: {PRIVATE_DETAIL}"))
    assert probe.main() == 1
    output = assert_private_output_absent(capsys)
    assert f"http_status={status}" in output


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError])
def test_transport_error_messages_are_not_logged(config, mock_provider, capsys, error):
    mock_provider(error(f"{API_KEY}: {PRIVATE_DETAIL}"))
    assert probe.main() == 1
    assert "transport_error=" in assert_private_output_absent(capsys)


def test_success_response_cannot_echo_sensitive_content_or_usage(config, mock_provider, capsys):
    config["LLM_BASE_URL"] = f"https://user:{API_KEY}@example.test/v1"
    config["LLM_MODEL_ID"] = PRIVATE_DETAIL
    mock_provider(httpx.Response(200, json={
        "choices": [{"message": {"content": f"{API_KEY}: {PRIVATE_DETAIL}"}}],
        "usage": {"prompt_tokens": PRIVATE_DETAIL, "completion_tokens": API_KEY},
    }))
    assert probe.main() == 1
    output = assert_private_output_absent(capsys)
    assert "reply_ok=false" in output
    assert "usage_" not in output


@pytest.mark.parametrize("body", [None, [], {}, {"choices": None}, {"choices": [None]},
    {"choices": [{"message": None}]}, {"choices": [{"message": {"content": []}}]},
])
def test_malformed_success_payload_is_a_safe_failure(config, mock_provider, capsys, body):
    mock_provider(httpx.Response(200, content=json.dumps(body), headers={
        "Content-Type": "application/json",
    }))
    assert probe.main() == 1
    assert_private_output_absent(capsys)


def test_invalid_json_does_not_print_body_or_traceback(config, mock_provider, capsys):
    mock_provider(httpx.Response(200, text=f"{API_KEY}: {PRIVATE_DETAIL}"))
    assert probe.main() == 1
    output = assert_private_output_absent(capsys)
    assert "response_error=invalid_json" in output


@pytest.mark.parametrize("timeout", ["", "0", "-1", "nan", "inf", PRIVATE_DETAIL])
def test_invalid_timeout_is_safe_and_makes_no_request(
    config, monkeypatch, mock_provider, capsys, timeout,
):
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", timeout)
    requests = mock_provider(httpx.Response(200))
    assert probe.main() == 2
    assert requests == []
    assert_private_output_absent(capsys)
