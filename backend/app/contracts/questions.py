from typing import Annotated

from pydantic import StringConstraints, model_validator

from app.contracts.common import PublicDTO
from app.contracts.jobs import JobState, TaskError

QuestionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class CreateQuestion(PublicDTO):
    question: QuestionText


class QuestionStatus(PublicDTO):
    question_id: str
    analysis_id: str
    status: JobState
    question: QuestionText
    answer: str | None
    claim_refs: list[str]
    error: TaskError | None

    @model_validator(mode="after")
    def check_answer(self):
        if self.status == "completed" and self.answer is None:
            raise ValueError("completed requires an answer")
        return self
