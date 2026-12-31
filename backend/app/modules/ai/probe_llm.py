r"""One-shot, low-cost probe of the organizer LLM API.

Reads configuration from the environment, falling back to backend/.env. Prints
only fixed diagnostic labels, HTTP status, timing and numeric token usage;
credentials and arbitrary provider content are never echoed.

Usage (from backend/):
    .\.venv\Scripts\python.exe -m app.modules.ai.probe_llm
"""

import math
import os
import sys
import time
from pathlib import Path

import httpx

ENV_PATH = Path(__file__).resolve().parents[3] / ".env"


def load_env(path: Path = ENV_PATH) -> dict[str, str]:
    """Minimal .env reader; comments and blanks ignored. No dependency added."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip()
    return values


def main() -> int:
    try:
        env = load_env()
    except (OSError, UnicodeError):
        print("CONFIG ERROR: unable to read dotenv")
        return 2
    # An explicitly empty environment variable must not revive a stale .env key.
    base_url = os.environ.get("LLM_BASE_URL", env.get("LLM_BASE_URL", ""))
    api_key = os.environ.get("LLM_API_KEY", env.get("LLM_API_KEY", ""))
    model = os.environ.get("LLM_MODEL_ID", env.get("LLM_MODEL_ID", ""))

    if not base_url or not api_key or not model:
        print("MISSING CONFIG: base_url/api_key/model must be set in environment or backend/.env")
        return 2

    try:
        timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", env.get("LLM_TIMEOUT_SECONDS", "30")))
        url = httpx.URL(base_url)
        valid_url = url.scheme == "https" and bool(url.host)
        if not math.isfinite(timeout) or timeout <= 0 or not valid_url:
            raise ValueError
    except (ValueError, httpx.InvalidURL):
        print("CONFIG ERROR: HTTPS URL and positive finite timeout required")
        return 2

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
        "max_tokens": 8,
        "temperature": 0,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    started = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(f"{base_url.rstrip('/')}/chat/completions",
                                   json=payload, headers=headers)
        elapsed = time.perf_counter() - started
        print(f"http_status={response.status_code}")
        print(f"elapsed_ms={round(elapsed * 1000)}")
        if response.status_code != 200:
            return 1
        try:
            body = response.json()
        except ValueError:
            print("response_error=invalid_json")
            return 1
        choices = body.get("choices") if isinstance(body, dict) else None
        choice = choices[0] if isinstance(choices, list) and choices else None
        message = choice.get("message") if isinstance(choice, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        reply_ok = isinstance(content, str) and content.strip() == "ok"
        print(f"reply_ok={str(reply_ok).lower()}")
        usage = body.get("usage") if isinstance(body, dict) else None
        if isinstance(usage, dict):
            for name in ("prompt_tokens", "completion_tokens"):
                count = usage.get(name)
                if type(count) is int and count >= 0:
                    print(f"usage_{name}={count}")
        return 0 if reply_ok else 1
    except httpx.TimeoutException:
        print("transport_error=timeout")
        return 1
    except httpx.HTTPError:
        print("transport_error=http_error")
        return 1
    except (ValueError, httpx.InvalidURL):
        print("CONFIG ERROR: invalid request configuration")
        return 2


if __name__ == "__main__":
    sys.exit(main())
