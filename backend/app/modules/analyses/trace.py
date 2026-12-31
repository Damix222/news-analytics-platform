"""Backend-owned scope for actual operations in the existing mock lifecycle.

This is the B.0 foundation, not an API for arbitrary live agent steps.
The processor receives no repository or lifecycle transition capability.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from app.contracts import AgentTrace
from app.contracts.jobs import TaskError
from app.storage.analysis_runtime import AnalysisRuntimeRepository


class TraceRecorder:
    def __init__(self, repository: AnalysisRuntimeRepository, analysis_id: str,
                 error_mapper: Callable[[Exception], TaskError]):
        self._repository = repository
        self._analysis_id = analysis_id
        self._error_mapper = error_mapper

    @contextmanager
    def step(self, *, verification: bool = False) -> Iterator[AgentTrace]:
        trace = self._repository.begin_step(self._analysis_id, verification=verification)
        try:
            yield trace
            self._repository.finish_step(trace, refs=trace.source_refs)
        except Exception as exc:
            try:
                self._repository.finish_step(trace, error=self._error_mapper(exc))
            except Exception:
                # Disk failure leaves an interrupted step for startup recovery.
                pass
            raise
