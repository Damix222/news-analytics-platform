"""LLM provider for the organizer API (provider.example.invalid/v1).

Reads credentials from backend/.env, never echoes the key, and returns a plain
string (`complete(...) -> str`): the whole HTTP response shape and every error
is handled inside this class. Used only in live mode; tests inject a mock
transport so no real key or network is required.
"""

import math
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.modules.ai.errors import LLMProviderError

ENV_PATH = Path(__file__).resolve().parents[3] / ".env"

# Model named by the team for the MVP: its plain `content` answer was verified.
# Other reasoning-style models may answer only in `reasoning_content`; that
# field is accepted only after format validation (see `_validated_reasoning`).
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"
ALLOWED_GATEWAYS = {
    "https://provider.example.invalid/v1", "https://gateway.example.invalid/v1",
}
ALLOWED_MODELS = {
    "google/gemma-4-26b-a4b-it", "z-ai/glm-5.3-flash", "qwen/qwen3.6-35b-a3b",
    "deepseek/deepseek-v4.1-flash", "qwen/qwen3-vl-30b-a3b-instruct", "moonshotai/kimi-k2.6",
}
REASONING_MODELS = {"z-ai/glm-5.3-flash"}

# A reasoning fallback that looks like this is a deliberation transcript, not an
# answer for the user; it is rejected instead of being pasted into a Claim.
_REASONING_MARKERS = (
    "мысл", "reasoning", "thinking process", "let me ", "i should ",
    "i need to ", "the user ", "we should ", "step 1", "шаг 1",
)


def load_env(path: Path | None = None) -> dict[str, str]:
    """Minimal .env reader; comments and blanks ignored. No dependency added.

    `path` defaults to the module-global `ENV_PATH` and is read at call time so
    tests can monkeypatch it.
    """
    target = path if path is not None else ENV_PATH
    values: dict[str, str] = {}
    if not target.exists():
        return values
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip()
    return values


class OrganizerLLMProvider:
    """Thin HTTP client over the organizer LLM endpoint.

    Responsibilities:
      * build the chat/completions request with Bearer auth;
      * apply timeout and a small, bounded retry budget;
      * extract the assistant text (content preferred, reasoning_content only
        as a validated fallback);
      * reject truncated answers (finish_reason == "length");
      * never leak the API key.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not base_url or not api_key or not model:
            raise ValueError("base_url, api_key and model are required")
        # Same rule as probe_llm: credentials are never sent over plain HTTP.
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("base_url must be an absolute HTTPS URL")
        if not (isinstance(timeout_seconds, (int, float))
                and math.isfinite(timeout_seconds) and timeout_seconds > 0):
            raise ValueError("timeout_seconds must be a positive finite number")
        if type(max_retries) is not int or not 1 <= max_retries <= 2:
            raise ValueError("max_retries must be between 1 and 2")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self._transport = transport

    def complete(
        self,
        messages: list[dict],
        max_tokens: int = 256,
        temperature: float = 0.0,
    ) -> str:
        """Return the assistant's reply as a single string.

        Raises:
            LLMProviderError: transport failure, auth error, unusable answer
                (empty or truncated), or non-2xx HTTP status.
        """
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            started = time.perf_counter()
            try:
                with httpx.Client(timeout=self.timeout_seconds, transport=self._transport) as client:
                    response = client.post(
                        f"{self.base_url}/chat/completions",
                        json=payload,
                        headers=headers,
                    )
                elapsed_ms = round((time.perf_counter() - started) * 1000)
            except httpx.TimeoutException as exc:
                last_error = exc
                # Retry only on transport timeouts; do not burn quota on auth errors.
                if attempt + 1 < self.max_retries:
                    continue
                raise LLMProviderError(f"LLM timeout after {self.timeout_seconds}s") from exc
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self.max_retries:
                    continue
                raise LLMProviderError(f"LLM transport error: {type(exc).__name__}") from exc

            if response.status_code == 401:
                raise LLMProviderError("LLM authorisation failed (401)") from None
            if response.status_code == 429:
                raise LLMProviderError("LLM quota exhausted (429)") from None
            if response.status_code >= 500 and attempt + 1 < self.max_retries:
                last_error = LLMProviderError(f"LLM server error ({response.status_code})")
                continue
            if response.status_code != 200:
                raise LLMProviderError(f"LLM HTTP {response.status_code}") from None

            try:
                body = response.json()
            except ValueError as exc:
                raise LLMProviderError("LLM returned non-JSON response") from exc

            choice = (body.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            content = message.get("content") or ""
            reasoning = message.get("reasoning_content") or ""
            finish_reason = choice.get("finish_reason")

            # A truncated answer is never a usable analysis: the model stopped
            # mid-thought, so even non-empty text is incomplete.
            if finish_reason == "length":
                raise LLMProviderError("LLM answer truncated by token limit (finish_reason=length)")

            # Prefer the regular `content` field; it is the verified contract of
            # the MVP model. Reasoning is only a fallback for models that answer
            # there instead, and only when it passes format validation.
            if isinstance(content, str) and content.strip():
                return content.strip()
            validated = self._validated_reasoning(reasoning)
            if validated:
                return validated
            raise LLMProviderError(
                "LLM answer has no usable content (content empty, reasoning "
                "missing or not a plain answer)"
            )

        raise LLMProviderError("LLM request failed")

    @staticmethod
    def _validated_reasoning(raw: object) -> str:
        """Return `reasoning_content` only if it is a ready-to-show answer.

        The field is a chain-of-thought channel, not a deliverable. It is used
        only when the model is known to answer there and the text is plain
        prose: no JSON/markdown envelope, no deliberation markers, at least a
        full sentence. Everything else yields an empty string, so the caller
        receives a controlled error instead of a transcript.
        """
        if not isinstance(raw, str):
            return ""
        text = " ".join(raw.split())
        if len(text) < 40 or text[0] in "{[-*#<`" or "```" in text:
            return ""
        lowered = text.lower()
        if any(marker in lowered for marker in _REASONING_MARKERS):
            return ""
        if not text.endswith((".", "!", "?", "…")):
            return ""
        return text


def build_provider_from_env() -> OrganizerLLMProvider:
    """Environment wins, including explicit blanks; validate before sending credentials."""
    local = load_env()
    def value(name, default=""):
        return os.environ.get(name, local.get(name, default)).strip()

    base_url = value("LLM_BASE_URL").rstrip("/")
    model = value("LLM_MODEL_ID", DEFAULT_MODEL)
    if base_url not in ALLOWED_GATEWAYS or model not in ALLOWED_MODELS:
        raise ValueError("Unsupported LLM gateway or model")
    try:
        timeout = float(value("LLM_TIMEOUT_SECONDS", "30"))
        retries = int(value("LLM_MAX_RETRIES", "2"))
    except ValueError:
        raise ValueError("Invalid LLM limits") from None
    return OrganizerLLMProvider(
        base_url=base_url, api_key=value("LLM_API_KEY"), model=model,
        timeout_seconds=timeout, max_retries=retries,
    )
