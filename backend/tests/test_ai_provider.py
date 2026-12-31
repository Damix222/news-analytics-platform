"""Tests for OrganizerLLMProvider with mocked httpx transport.

No real key, no network, no quota consumption.
"""

import httpx
import pytest

from app.modules.ai.errors import LLMProviderError
from app.modules.ai.llm_provider import OrganizerLLMProvider, build_provider_from_env


def _make_provider(transport: httpx.MockTransport) -> OrganizerLLMProvider:
    return OrganizerLLMProvider(
        base_url="https://example.test/v1",
        api_key="test-key-12345",
        model="deepseek/deepseek-v4.1-flash",
        timeout_seconds=10.0,
        max_retries=2,
        transport=transport,
    )


def _make_handler_200_json(content: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "id": "rai-test",
            "model": "deepseek/deepseek-v4.1-flash",
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        }
        return httpx.Response(200, json=body)
    return httpx.MockTransport(handler)


def test_complete_returns_content_string():
    provider = _make_provider(_make_handler_200_json('{"ok": true}'))
    result = provider.complete([{"role": "user", "content": "Say ok"}])
    assert result == '{"ok": true}'


def test_complete_rejects_truncated_answer():
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
        }
        return httpx.Response(200, json=body)
    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="truncated"):
        provider.complete([{"role": "user", "content": "x"}])


def test_complete_rejects_empty_answer():
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "choices": [{"message": {"content": ""}, "finish_reason": "stop"}],
        }
        return httpx.Response(200, json=body)
    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="empty"):
        provider.complete([{"role": "user", "content": "x"}])


def test_complete_handles_401():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})
    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="authorisation"):
        provider.complete([{"role": "user", "content": "x"}])


def test_complete_handles_timeout(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("boom", request=request)
    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="timeout"):
        provider.complete([{"role": "user", "content": "x"}])


def test_complete_reasoning_content_fallback_requires_a_plain_answer():
    # A validated, plain-prose reasoning channel may stand in for `content`.
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "choices": [{
                "message": {
                    "content": "",
                    "reasoning_content": "Ставка может повлиять на стоимость фондирования "
                                         "компании, но масштаб эффекта не подтверждён.",
                },
                "finish_reason": "stop",
            }],
        }
        return httpx.Response(200, json=body)
    provider = _make_provider(httpx.MockTransport(handler))
    result = provider.complete([{"role": "user", "content": "x"}])
    assert result.startswith("Ставка может повлиять")


@pytest.mark.parametrize(
    "reasoning",
    [
        '{"hypothesis": "выдуманная потеря 1 000 000"}',
        "Let me think about the user request first.",
        "Сначала я подумаю о том, что нужно ответить пользователю, и разберу шаг 1.",
        "Коротко",
        "```json\n{\"a\": 1}\n```",
    ],
)
def test_complete_rejects_unusable_reasoning_content(reasoning):
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "choices": [{
                "message": {"content": "", "reasoning_content": reasoning},
                "finish_reason": "stop",
            }],
        }
        return httpx.Response(200, json=body)
    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="no usable content"):
        provider.complete([{"role": "user", "content": "x"}])


def test_complete_prefers_content_over_reasoning():
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "choices": [{
                "message": {
                    "content": "Обычный ответ модели.",
                    "reasoning_content": "Let me think about the user request first.",
                },
                "finish_reason": "stop",
            }],
        }
        return httpx.Response(200, json=body)
    provider = _make_provider(httpx.MockTransport(handler))
    assert provider.complete([{"role": "user", "content": "x"}]) == "Обычный ответ модели."


def test_complete_rejects_truncated_answer_even_with_text():
    # finish_reason="length" means the answer stopped mid-sentence.
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "choices": [{
                "message": {"content": "Гипотеза: влияние возможно, но"},
                "finish_reason": "length",
            }],
        }
        return httpx.Response(200, json=body)
    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="finish_reason=length"):
        provider.complete([{"role": "user", "content": "x"}])


def test_complete_rejects_malformed_choices():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})
    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="no usable content"):
        provider.complete([{"role": "user", "content": "x"}])


def test_plain_http_base_url_is_rejected():
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with pytest.raises(ValueError, match="HTTPS"):
        OrganizerLLMProvider(
            base_url="http://example.test/v1", api_key="k", model="m", transport=transport
        )


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_non_positive_or_infinite_timeout_is_rejected(timeout):
    with pytest.raises(ValueError, match="timeout"):
        OrganizerLLMProvider(
            base_url="https://example.test/v1", api_key="k", model="m",
            timeout_seconds=timeout,
        )


def test_build_provider_from_env_uses_the_mvp_model(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_BASE_URL=https://provider.example.invalid/v1\nLLM_API_KEY=test-key\n", encoding="utf-8"
    )
    monkeypatch.setattr("app.modules.ai.llm_provider.ENV_PATH", env_file)
    provider = build_provider_from_env()
    assert provider.model == "deepseek/deepseek-v4.1-flash"


def test_build_provider_from_env_requires_a_key_without_echoing_it(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_BASE_URL=https://provider.example.invalid/v1\nLLM_MODEL_ID=deepseek/deepseek-v4.1-flash\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("app.modules.ai.llm_provider.ENV_PATH", env_file)
    with pytest.raises(ValueError) as excinfo:
        build_provider_from_env()
    assert "api_key" in str(excinfo.value)


def test_complete_handles_429_without_retry():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(429, json={"error": "quota"})

    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="quota"):
        provider.complete([{"role": "user", "content": "x"}])
    # Quota errors are not retried: they would only burn the daily limit.
    assert len(calls) == 1


def test_complete_retries_5xx_then_succeeds():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )

    provider = _make_provider(httpx.MockTransport(handler))
    assert provider.complete([{"role": "user", "content": "x"}]) == "ok"
    assert len(calls) == 2


def test_complete_rejects_non_json_body():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>gateway</html>")

    provider = _make_provider(httpx.MockTransport(handler))
    with pytest.raises(LLMProviderError, match="non-JSON"):
        provider.complete([{"role": "user", "content": "x"}])


def test_provider_requires_complete_configuration():
    with pytest.raises(ValueError):
        OrganizerLLMProvider(base_url="", api_key="k", model="m")
    with pytest.raises(ValueError):
        OrganizerLLMProvider(base_url="https://x/v1", api_key="", model="m")
    with pytest.raises(ValueError):
        OrganizerLLMProvider(base_url="https://x/v1", api_key="k", model="")


def test_error_messages_never_contain_the_api_key():
    secret = "sk-live-SECRET-999"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    provider = _make_provider(httpx.MockTransport(handler))
    provider.api_key = secret
    with pytest.raises(LLMProviderError) as excinfo:
        provider.complete([{"role": "user", "content": "x"}])
    assert secret not in str(excinfo.value)
