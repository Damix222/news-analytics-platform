from typing import Literal

from pydantic import JsonValue

from app.contracts.common import NonNegativeInt, PublicDTO

JobState = Literal["queued", "running", "completed", "failed"]


class TaskError(PublicDTO):
    code: str
    message: str


class JobAccepted(PublicDTO):
    job_id: str
    status: Literal["queued"]


class NewsRefreshResult(PublicDTO):
    imported: NonNegativeInt
    duplicates: NonNegativeInt
    failed: NonNegativeInt


class JobStatus(PublicDTO):
    job_id: str
    status: JobState
    # Only news refresh has documented keys. Other jobs remain JSON objects;
    # no job discriminator or new mandatory fields are invented here.
    result: dict[str, JsonValue] | None
    error: TaskError | None
