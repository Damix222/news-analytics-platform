from typing import Literal

from pydantic import BaseModel, Field


class ValidationIssue(BaseModel):
    # Only the input source is public. Nested locations can contain user-supplied
    # dictionary keys or union tags, so they are deliberately not echoed.
    location: Literal["body", "query", "path", "header", "cookie", "request"]
    message: str = "Некорректные входные данные"


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: list[ValidationIssue] | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail
    request_id: str = Field(pattern=r"^req_[0-9a-f]{32}$")
