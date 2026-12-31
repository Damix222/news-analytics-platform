"""Only invented news and temporary runtime files."""

from datetime import datetime, timedelta, timezone

import pytest

from app.modules.news.service import to_news_item
from app.storage import news_runtime

BASE = datetime.now(timezone.utc) - timedelta(days=1)


def synthetic_news(number=0, **changes):
    raw = {
        "title": f"Синтетический тест {number}: ключевая ставка",
        "url": f"https://example.org/synthetic/{number}",
        "source": "Synthetic tests",
        "summary": f"Искусственный текст номер {number}",
        "published_at": (BASE - timedelta(days=1)).isoformat(),
        "fetched_at": (BASE - timedelta(hours=1)).isoformat(),
    }
    raw.update(changes)
    return to_news_item(raw)


@pytest.fixture
def runtime_clock(monkeypatch):
    clock = {"now": BASE}
    monkeypatch.setattr(news_runtime, "_now", lambda: clock["now"])
    return clock


@pytest.fixture
def runtime_path(tmp_path, runtime_clock):
    directory = tmp_path / "Runtime # % тест"
    directory.mkdir()
    path = directory / "news %.sqlite"
    news_runtime.initialize_runtime(path)
    return path


@pytest.fixture
def news_repository(runtime_path):
    return news_runtime.NewsRuntimeRepository(runtime_path)
