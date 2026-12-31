from typing import Literal

from pydantic import model_validator

from app.contracts.common import LLMMode, PublicDTO, Scope, Timestamp
from app.contracts.insights import BusinessInsight
from app.contracts.jobs import TaskError

AnalysisState = Literal["queued", "planning", "running", "verifying", "completed", "failed"]


class CreateAnalysis(PublicDTO):
    company_id: str
    news_id: str
    scope: Scope = "company"


class AnalysisStatus(PublicDTO):
    analysis_id: str
    status: AnalysisState
    llm_mode: LLMMode
    insight: BusinessInsight | None
    error: TaskError | None
    created_at: Timestamp
    updated_at: Timestamp

    @model_validator(mode="after")
    def check_completion(self):
        if self.status == "completed":
            if self.insight is None:
                raise ValueError("completed requires an insight")
            if self.insight.analysis_id != self.analysis_id or self.insight.llm_mode != self.llm_mode:
                raise ValueError("Insight analysis ID and LLM mode must match status")
        elif self.insight is not None:
            raise ValueError("An insight is available only when completed")
        return self
