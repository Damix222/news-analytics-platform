"""Analyses and real execution traces in the shared runtime v2."""

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from app.contracts import ActorContext, AgentTrace, AnalysisStatus, BusinessInsight, CreateAnalysis
from app.contracts.jobs import TaskError
from app.storage.news_runtime import ANALYSIS_VERSIONS, RuntimeUnavailable, _now, _stored_timestamp, _timestamp, _transaction

ACTIVE = ("queued", "planning", "running", "verifying")
MAX_PENDING = 16  # Includes the single running task; bounds the executor's queue.
_COLUMNS = ("analysis_id, actor_id, company_id, news_id, role, scope, status, "
            "llm_mode, insight_json, error_json, created_at, updated_at")


class AnalysisAlreadyActive(Exception):
    pass


class AnalysisQueueFull(Exception):
    pass


@dataclass(frozen=True)
class AnalysisRecord:
    actor_id: str
    company_id: str
    news_id: str
    role: str
    scope: str
    state: AnalysisStatus


def _decode(row: tuple) -> AnalysisRecord:
    try:
        insight = None if row[8] is None else BusinessInsight.model_validate_json(row[8])
        error = None if row[9] is None else TaskError.model_validate_json(row[9])
        state = AnalysisStatus(
            analysis_id=row[0], status=row[6], llm_mode=row[7], insight=insight,
            error=error, created_at=_stored_timestamp(row[10]), updated_at=_stored_timestamp(row[11]),
        )
        if (row[4] not in ("ceo", "cfo") or row[5] != "company" or row[7] not in ("mock", "live")
                or (state.status == "failed") != (error is not None)
                or state.updated_at < state.created_at):
            raise ValueError
        if insight is not None and (
            insight.company_id, insight.news_id, insight.role, insight.scope
        ) != (row[2], row[3], row[4], row[5]):
            raise ValueError
        return AnalysisRecord(row[1], row[2], row[3], row[4], row[5], state)
    except (ValidationError, ValueError, TypeError, OverflowError):
        raise RuntimeUnavailable from None


def _trace(row: tuple) -> AgentTrace:
    try:
        trace = AgentTrace.model_validate_json(row[3])
        if (trace.trace_id, trace.analysis_id, trace.step_index) != row[:3]:
            raise ValueError
        if (trace.status == "started") != (trace.finished_at is None):
            raise ValueError
        if trace.finished_at is not None and trace.finished_at < trace.started_at:
            raise ValueError
        return trace
    except (ValidationError, ValueError, TypeError):
        raise RuntimeUnavailable from None


class AnalysisRuntimeRepository:
    def __init__(self, path: Path | None):
        self.path = path

    def recover(self) -> None:
        """Called once under the process lease, before accepting analysis work."""
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            rows = connection.execute(f"SELECT {_COLUMNS} FROM analyses").fetchall()
            for row in rows:
                record = _decode(row)
                if record.state.status not in ACTIVE:
                    continue
                stamp = _timestamp(max(_now(), record.state.updated_at))
                error = TaskError(code="interrupted_by_restart", message="Задание прервано перезапуском сервера")
                connection.execute(
                    "UPDATE analyses SET status='failed', insight_json=NULL, error_json=?, updated_at=? "
                    "WHERE analysis_id=?", (error.model_dump_json(), stamp, record.state.analysis_id),
                )
                for trace_row in connection.execute(
                    "SELECT trace_id, analysis_id, step_index, trace_json FROM agent_traces "
                    "WHERE analysis_id=?", (record.state.analysis_id,),
                ).fetchall():
                    trace = _trace(trace_row)
                    if trace.status == "started":
                        trace.status, trace.finished_at, trace.error_code = "failed", max(_now(), trace.started_at), error.code
                        connection.execute("UPDATE agent_traces SET trace_json=? WHERE trace_id=?",
                                           (trace.model_dump_json(), trace.trace_id))

    def create(self, actor: ActorContext, request: CreateAnalysis, *, llm_mode: str = "mock") -> AnalysisStatus:
        if llm_mode not in ("mock", "live"):
            raise ValueError("Unsupported execution mode")
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            active = connection.execute(
                "SELECT 1 FROM analyses WHERE actor_id=? AND company_id=? AND news_id=? "
                "AND status IN ('queued','planning','running','verifying')",
                (actor.actor_id, request.company_id, request.news_id),
            ).fetchone()
            if active:
                raise AnalysisAlreadyActive
            count = connection.execute(
                "SELECT count(*) FROM analyses WHERE status IN ('queued','planning','running','verifying')"
            ).fetchone()[0]
            if count >= MAX_PENDING:
                raise AnalysisQueueFull
            now = _now()
            state = AnalysisStatus(
                analysis_id=f"analysis_{uuid4().hex}", status="queued", llm_mode=llm_mode,
                insight=None, error=None, created_at=now, updated_at=now,
            )
            connection.execute(
                f"INSERT INTO analyses ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (state.analysis_id, actor.actor_id, request.company_id, request.news_id,
                 actor.role, request.scope, state.status, state.llm_mode, None, None,
                 _timestamp(now), _timestamp(now)),
            )
            return state

    def _authorized(self, connection, analysis_id: str, actor: ActorContext) -> AnalysisRecord | None:
        row = connection.execute(
            f"SELECT {_COLUMNS} FROM analyses WHERE analysis_id=? AND actor_id=? AND role=?",
            (analysis_id, actor.actor_id, actor.role),
        ).fetchone()
        if row is None or row[2] not in actor.allowed_company_ids:
            return None
        return _decode(row)

    def get(self, analysis_id: str, actor: ActorContext) -> AnalysisRecord | None:
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            return self._authorized(connection, analysis_id, actor)

    def traces(self, analysis_id: str, actor: ActorContext) -> list[AgentTrace] | None:
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            if self._authorized(connection, analysis_id, actor) is None:
                return None
            rows = connection.execute(
                "SELECT trace_id, analysis_id, step_index, trace_json FROM agent_traces "
                "WHERE analysis_id=? ORDER BY step_index", (analysis_id,),
            ).fetchall()
            return [_trace(row) for row in rows]

    def begin_step(self, analysis_id: str, *, verification: bool = False) -> AgentTrace:
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            row = connection.execute(f"SELECT {_COLUMNS} FROM analyses WHERE analysis_id=?",
                                     (analysis_id,)).fetchone()
            if row is None:
                raise RuntimeUnavailable
            record = _decode(row)
            expected = "running" if verification else "queued"
            if record.state.status != expected:
                raise RuntimeUnavailable
            now = _now()
            step_index = connection.execute(
                "SELECT coalesce(max(step_index), -1)+1 FROM agent_traces WHERE analysis_id=?",
                (analysis_id,),
            ).fetchone()[0]
            trace = AgentTrace(
                trace_id=f"trace_{uuid4().hex}", analysis_id=analysis_id, step_index=step_index,
                phase="verification" if verification else "tool_call",
                tool_name=("verify_live_insight" if record.state.llm_mode == "live" else "verify_mock_insight")
                if verification else "build_insight_mock",
                status="started", summary=("Сервер проверяет вывод и сохранённые источники" if verification
                                           else "Сборка демо-вывода без модели AI"),
                source_refs=[], started_at=now, finished_at=None, error_code=None,
            )
            connection.execute("INSERT INTO agent_traces VALUES (?,?,?,?)",
                               (trace.trace_id, analysis_id, step_index, trace.model_dump_json()))
            connection.execute("UPDATE analyses SET status=?, updated_at=? WHERE analysis_id=?",
                               ("verifying" if verification else "running", _timestamp(now), analysis_id))
            return trace

    def record_live_trace(self, trace: AgentTrace) -> None:
        """Persist an event emitted during execution, independently of job verification."""
        trace = _trace((trace.trace_id, trace.analysis_id, trace.step_index, trace.model_dump_json()))
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            row = connection.execute(f"SELECT {_COLUMNS} FROM analyses WHERE analysis_id=?",
                                     (trace.analysis_id,)).fetchone()
            if row is None:
                raise RuntimeUnavailable
            record = _decode(row)
            if record.state.llm_mode != "live" or record.state.status not in ("queued", "running"):
                raise RuntimeUnavailable
            previous = connection.execute(
                "SELECT trace_id, analysis_id, step_index, trace_json FROM agent_traces WHERE trace_id=?",
                (trace.trace_id,),
            ).fetchone()
            if previous:
                old = _trace(previous)
                if (old.status != "started" or trace.status == "started"
                        or (old.analysis_id, old.step_index, old.started_at, old.phase, old.tool_name) !=
                        (trace.analysis_id, trace.step_index, trace.started_at, trace.phase, trace.tool_name)):
                    raise RuntimeUnavailable
                connection.execute("UPDATE agent_traces SET trace_json=? WHERE trace_id=?",
                                   (trace.model_dump_json(), trace.trace_id))
            else:
                index = connection.execute(
                    "SELECT coalesce(max(step_index), -1)+1 FROM agent_traces WHERE analysis_id=?",
                    (trace.analysis_id,),
                ).fetchone()[0]
                if trace.step_index != index:
                    raise RuntimeUnavailable
                connection.execute("INSERT INTO agent_traces VALUES (?,?,?,?)",
                                   (trace.trace_id, trace.analysis_id, trace.step_index, trace.model_dump_json()))
            connection.execute("UPDATE analyses SET status='running', updated_at=? WHERE analysis_id=?",
                               (_timestamp(_now()), trace.analysis_id))

    def finish_step(self, trace: AgentTrace, *, error: TaskError | None = None, refs=()) -> None:
        trace = AgentTrace.model_validate({
            **trace.model_dump(), "status": "failed" if error else "succeeded",
            "finished_at": _now(), "error_code": error.code if error else None,
            "source_refs": list(refs),
        })
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            row = connection.execute(
                "SELECT trace_id, analysis_id, step_index, trace_json FROM agent_traces WHERE trace_id=?",
                (trace.trace_id,),
            ).fetchone()
            if row is None or _trace(row).status != "started" or row[:3] != (
                trace.trace_id, trace.analysis_id, trace.step_index,
            ):
                raise RuntimeUnavailable
            connection.execute("UPDATE agent_traces SET trace_json=? WHERE trace_id=?",
                               (trace.model_dump_json(), trace.trace_id))

    def finish(self, analysis_id: str, *, insight: BusinessInsight | None = None,
               error: TaskError | None = None) -> None:
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            row = connection.execute(f"SELECT {_COLUMNS} FROM analyses WHERE analysis_id=?",
                                     (analysis_id,)).fetchone()
            if row is None:
                raise RuntimeUnavailable
            record = _decode(row)
            if record.state.status not in ACTIVE or (insight is None) == (error is None):
                raise RuntimeUnavailable
            payload = {**record.state.model_dump(), "status": "failed" if error else "completed",
                       "insight": insight, "error": error, "updated_at": _now()}
            state = AnalysisStatus.model_validate(payload)
            # Reuse the persisted-record checks before any write.
            new_row = (*row[:6], state.status, state.llm_mode,
                       state.insight.model_dump_json() if state.insight else None,
                       state.error.model_dump_json() if state.error else None,
                       row[10], _timestamp(state.updated_at))
            _decode(new_row)
            if insight is not None and record.state.status != "verifying":
                raise RuntimeUnavailable
            connection.execute(
                "UPDATE analyses SET status=?, insight_json=?, error_json=?, updated_at=? WHERE analysis_id=?",
                (state.status, new_row[8], new_row[9], new_row[11], analysis_id),
            )
