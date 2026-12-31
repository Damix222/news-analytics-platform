"""Fake-model answers in the four-line Live format (no network)."""

# Distinct, cautious and digit-free: each passes the self-check on its own and
# none repeats another, so a test can swap in one part and judge only that part.
SAFE_PARTS = {
    "why": "Событие касается отрасли компании и её банковских продуктов. Прямое влияние не подтверждено.",
    "risk": "Может вырасти стоимость заёмных средств и сократиться запас ликвидности.",
    "opportunity": "Можно заранее пересмотреть условия с поставщиками и клиентами; выгода не подтверждена.",
    "action": "Сверить действующие договоры и платёжный календарь с условиями из новости.",
}
LABELS = {"why": "Почему важно", "risk": "Риск", "opportunity": "Возможность",
          "action": "Что проверить"}


def labelled(**parts: str) -> str:
    """A four-line answer; any part passed by name replaces the safe default."""
    unknown = set(parts) - set(SAFE_PARTS)
    assert not unknown, unknown
    return "\n".join(f"{LABELS[key]}: {parts.get(key, SAFE_PARTS[key])}" for key in SAFE_PARTS)
