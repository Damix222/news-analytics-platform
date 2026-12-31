"""Shared wire types. Validation checks structure, never source truth or access."""

from datetime import date, datetime
from decimal import Decimal
import re
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import (
    AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field,
    PlainSerializer, StrictInt, WithJsonSchema,
)


class PublicDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")


Role = Literal["ceo", "cfo"]
Scope = Literal["company", "group"]
LLMMode = Literal["live", "mock", "replay"]
NonNegativeInt = Annotated[StrictInt, Field(ge=0)]
PositiveInt = Annotated[StrictInt, Field(ge=1)]


def decimal_amount(value: object) -> Decimal:
    if isinstance(value, Decimal) and value.is_finite():
        return value
    if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("Expected a finite decimal string or Decimal, never float")
    return Decimal(value)


Money = Annotated[
    Decimal,
    BeforeValidator(decimal_amount),
    PlainSerializer(lambda value: format(value, "f"), return_type=str),
    WithJsonSchema({"type": "string", "pattern": r"^-?[0-9]+(?:\.[0-9]+)?$"}),
]


def timestamp_input(value: object) -> object:
    if not isinstance(value, (str, datetime)):
        raise ValueError("Expected an ISO timestamp or datetime with timezone")
    if isinstance(value, str) and not re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T", value):
        raise ValueError("Expected an ISO timestamp, not an epoch value")
    return value


Timestamp = Annotated[AwareDatetime, BeforeValidator(timestamp_input)]


def calendar_date(value: object) -> object:
    if type(value) is date:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return value
    raise ValueError("Expected YYYY-MM-DD or date")


CalendarDate = Annotated[date, BeforeValidator(calendar_date)]
T = TypeVar("T")


class Page(PublicDTO, Generic[T]):
    items: list[T]
    total: NonNegativeInt
    limit: Annotated[StrictInt, Field(ge=1, le=100)]
    offset: NonNegativeInt


class PageQuery(PublicDTO):
    # HTTP query parameters arrive as strings; response counts remain strict.
    limit: Annotated[int, Field(ge=1, le=100)] = 20
    offset: Annotated[int, Field(ge=0)] = 0


def unique(values: list[str], label: str) -> list[str]:
    if len(set(values)) != len(values):
        raise ValueError(f"Duplicate {label}")
    return values
