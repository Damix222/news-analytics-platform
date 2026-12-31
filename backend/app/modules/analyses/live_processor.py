"""Live adapter over authorized snapshots and backend-bound source tools."""
from collections.abc import Callable
from datetime import datetime, timezone
from uuid import uuid4

from app.contracts import AgentTrace, BusinessInsight, TaskError
from app.modules.ai import llm_provider, orchestrator
from app.modules.analyses.mock_processor import make_request
from app.modules.analyses.processor import AnalysisExecutionContext


class LiveExecutionError(Exception):
    def __init__(self, error: TaskError):
        self.error = error
        super().__init__(error.code)


class SnapshotTools:
    # Optional bank/graph tools are intentionally unavailable.
    pass


class LiveAnalysisProcessor:
    def __init__(self, trace_sink: Callable[[AgentTrace], None], tools=None):
        self.trace_sink = trace_sink
        self.tools = tools if tools is not None else SnapshotTools()

    def process(self, context: AnalysisExecutionContext) -> BusinessInsight:
        pending: dict[str, AgentTrace] = {}

        def emit(trace: AgentTrace) -> None:
            if trace.analysis_id != context.analysis_id:
                raise ValueError("Trace analysis identity mismatch")
            self.trace_sink(trace)
            if trace.status == "started":
                pending[trace.trace_id] = trace
            else:
                pending.pop(trace.trace_id, None)

        try:
            try:
                provider = llm_provider.build_provider_from_env()
            except Exception:
                raise LiveExecutionError(TaskError(
                    code="llm_error", message="Invalid LLM configuration")) from None
            result = orchestrator.run_analysis(
                make_request(context.analysis_id, context.role, context.company, context.news),
                self.tools, provider, analysis_id=context.analysis_id,
                trace_id=f"trace_{uuid4().hex}", llm_mode="live", trace_sink=emit,
            )
            if result.error is not None:
                raise LiveExecutionError(result.error)
            if result.insight is None:
                raise ValueError("Missing live insight")
            return result.insight
        finally:
            for trace in pending.values():
                self.trace_sink(trace.model_copy(update={
                    "status": "failed", "finished_at": datetime.now(timezone.utc),
                    "error_code": "analysis_execution_failed",
                }))
