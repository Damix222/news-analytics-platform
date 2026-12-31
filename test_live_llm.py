"""One explicit live smoke call. Run from repository root; import performs no I/O.

Configuration: process environment, then backend/.env (same as the HTTP path).
This spends LLM quota when invoked with valid credentials. No raw output is printed.
"""
import sys
from pathlib import Path


def main() -> int:
    backend = str(Path(__file__).resolve().parent / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)
    from app.modules.ai.llm_provider import build_provider_from_env

    try:
        provider = build_provider_from_env()
    except Exception:
        print("CONFIG ERROR: check environment or backend/.env", file=sys.stderr)
        return 2
    # Exactly one attempt for this explicit smoke check.
    provider.max_retries = 1
    try:
        reply = provider.complete(
            messages=[{"role": "user", "content": "Reply with the single word: ok"}],
            max_tokens=8, temperature=0.0,
        )
    except Exception:
        print("LLM ERROR: request failed", file=sys.stderr)
        return 1
    if reply.strip().lower() != "ok":
        print("LLM ERROR: unexpected reply", file=sys.stderr)
        return 1
    print("LLM OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

