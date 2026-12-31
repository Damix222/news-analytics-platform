from typing import Literal

from app.contracts.common import NonNegativeInt, PublicDTO, Timestamp


class AgentTrace(PublicDTO):
    trace_id: str
    analysis_id: str
    step_index: NonNegativeInt
    phase: Literal["planning", "tool_call", "verification", "revision", "finalization"]
    tool_name: str | None
    status: Literal["started", "succeeded", "failed"]
    summary: str
    # Trace tool refs can identify an entire profile (company:{id}), unlike Claims.
    source_refs: list[str]
    started_at: Timestamp
    finished_at: Timestamp | None
    error_code: str | None


class TraceResponse(PublicDTO):
    items: list[AgentTrace]
