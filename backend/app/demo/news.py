"""Shared synthetic v1 content and strict validation for seed and HTTP reads."""

from datetime import datetime, timedelta, timezone

from app.contracts import NewsItem
from app.modules.news.service import to_news_item
from app.storage.news_runtime import RuntimeUnavailable

# Stable v1 URL/text identities. Dates are relative to the first seed's UTC day.
_ARTICLES = (
    ("rates", "Ключевая ставка: учебное изменение", "В вымышленном сценарии обсуждаются процентные ставки.", 0),
    ("credit", "Условия кредитования: учебный пример", "Синтетическая заметка об условиях кредитования проектов.", 1),
    ("liquidity", "Ликвидность: учебный обзор", "Вымышленная заметка о планировании ликвидности.", 2),
    ("strategy", "Стратегия: учебный план", "В синтетическом сценарии рассматривается стратегия развития.", 3),
    ("outlook", "Отраслевой прогноз: учебная модель", "Полностью вымышленный отраслевой прогноз для демонстрации.", 6),
    ("regulation", "Регулирование: учебное правило", "Синтетическое регулирование в воображаемой экономике.", 9),
    ("transport", "Транспорт: учебный маршрут", "Вымышленный транспорт и грузоперевозки по учебному маршруту.", 0),
    ("construction", "Строительство: учебный проект", "Полностью синтетическое строительство учебного объекта.", 2),
    ("retail", "Розничная торговля: учебная витрина", "Вымышленная розничная торговля в синтетическом сценарии.", 4),
    ("transport-credit", "Транспорт и кредитование: учебный пример", "Синтетический транспорт; условия кредитования вымышлены.", 15),
    ("old-retail", "Розничная торговля: учебный архив", "Синтетическая архивная розничная торговля для проверки давности.", 40),
    ("undated", "Регулирование без даты: учебный пример", "Вымышленное регулирование; дата публикации неизвестна.", None),
)


def demo_news(as_of: datetime) -> list[NewsItem]:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("Timezone-aware datetime required")
    anchor = as_of.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return [to_news_item(dict(
        url=f"https://example.org/synthetic-demo/v1/{slug}",
        title=f"[Синтетическая новость] {title}",
        body_text=f"Это полностью синтетическая новость, не реальное событие. {body}",
        summary="Искусственные данные только для локальной демонстрации.",
        source="Synthetic demo source", fetched_at=anchor.isoformat(),
        published_at=None if age is None else (anchor - timedelta(days=age)).isoformat(),
    )) for slug, title, body, age in _ARTICLES]


def validate_demo_set(existing: list[NewsItem]) -> None:
    # Empty/unseeded is not a confirmed demo runtime for serving HTTP news.
    if not existing:
        raise RuntimeUnavailable
    expected = {item.news_id: item for item in demo_news(existing[0].fetched_at)}
    if len(existing) != len(expected) or any(expected.get(item.news_id) != item for item in existing):
        raise RuntimeUnavailable
