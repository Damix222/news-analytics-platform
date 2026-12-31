"""Clarifying questions in the shared runtime v2 (`analysis_questions`)."""

import json
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from app.contracts import ActorContext, QuestionStatus
from app.contracts.jobs import TaskError
from app.modules.errors import CompanyAccessDenied
from app.modules.questions.errors import AnalysisAccessDenied, QuestionAnalysisNotFound, QuestionQueueFull
from app.storage.analysis_runtime import _COLUMNS as _ANALYSIS_COLUMNS
from app.storage.analysis_runtime import AnalysisRecord, _decode as _decode_analysis
from app.storage.news_runtime import (
    ANALYSIS_VERSIONS, RuntimeUnavailable, _now, _stored_timestamp, _timestamp, _transaction,
)

QUESTION_VERSION = 3  # A v2 store answers 503 until the offline --migrate-v2-v3.

ACTIVE = ("queued", "running")
MAX_PENDING = 16  # Separate from analyses; bounds the shared executor's queue.
_COLUMNS = ("question_id, analysis_id, actor_id, status, llm_mode, question, answer, "
            "claim_refs_json, error_json, created_at, updated_at")


def _decode(row: tuple) -> QuestionStatus:
    try:
        refs = json.loads(row[7])
        if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
            raise ValueError
        state = QuestionStatus(
            question_id=row[0], analysis_id=row[1], status=row[3], question=row[5], answer=row[6],
            claim_refs=refs, error=None if row[8] is None else TaskError.model_validate_json(row[8]),
        )
        created, updated = _stored_timestamp(row[9]), _stored_timestamp(row[10])
        if (row[4] != "live" or (state.status == "failed") != (state.error is not None)
                or (state.status != "completed" and (state.answer is not None or refs))
                or (state.status == "completed" and not refs) or updated < created):
            raise ValueError
        return state
    except (ValidationError, ValueError, TypeError, OverflowError):
        raise RuntimeUnavailable from None


class QuestionRepository:
    def __init__(self, path: Path | None):
        self.path = path

    def recover(self) -> None:
        """Called once under the process lease, together with analysis recovery."""
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            if connection.execute("PRAGMA user_version").fetchone()[0] != QUESTION_VERSION:
                return
            error = TaskError(code="interrupted_by_restart", message="Задание прервано перезапуском сервера")
            for row in connection.execute(f"SELECT {_COLUMNS} FROM analysis_questions").fetchall():
                state = _decode(row)
                if state.status not in ACTIVE:
                    continue
                stamp = _timestamp(max(_now(), _stored_timestamp(row[10])))
                connection.execute(
                    "UPDATE analysis_questions SET status='failed', answer=NULL, claim_refs_json='[]', "
                    "error_json=?, updated_at=? WHERE question_id=?",
                    (error.model_dump_json(), stamp, state.question_id),
                )

    def analysis(self, analysis_id: str, actor: ActorContext) -> AnalysisRecord:
        """404 for an unknown analysis, 403 for another actor's or company's analysis."""
        with _transaction(self.path, version=ANALYSIS_VERSIONS) as connection:
            return self._analysis(connection, analysis_id, actor)

    def _analysis(self, connection, analysis_id: str, actor: ActorContext) -> AnalysisRecord:
        row = connection.execute(f"SELECT {_ANALYSIS_COLUMNS} FROM analyses WHERE analysis_id=?",
                                 (analysis_id,)).fetchone()
        if row is None:
            raise QuestionAnalysisNotFound
        if row[2] not in actor.allowed_company_ids:
            raise CompanyAccessDenied
        if (row[1], row[4]) != (actor.actor_id, actor.role):
            raise AnalysisAccessDenied
        return _decode_analysis(row)

    def create(self, analysis_id: str, actor: ActorContext, question: str) -> QuestionStatus:
        with _transaction(self.path, version=QUESTION_VERSION) as connection:
            self._analysis(connection, analysis_id, actor)
            count = connection.execute(
                "SELECT count(*) FROM analysis_questions WHERE status IN ('queued','running')"
            ).fetchone()[0]
            if count >= MAX_PENDING:
                raise QuestionQueueFull
            now = _timestamp(_now())
            state = QuestionStatus(
                question_id=f"question_{uuid4().hex}", analysis_id=analysis_id, status="queued",
                question=question, answer=None, claim_refs=[], error=None,
            )
            connection.execute(
                f"INSERT INTO analysis_questions ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (state.question_id, analysis_id, actor.actor_id, state.status, "live",
                 state.question, None, "[]", None, now, now),
            )
            return state

    def get(self, analysis_id: str, question_id: str, actor: ActorContext) -> QuestionStatus | None:
        with _transaction(self.path, version=QUESTION_VERSION) as connection:
            self._analysis(connection, analysis_id, actor)
            row = connection.execute(
                f"SELECT {_COLUMNS} FROM analysis_questions "
                "WHERE question_id=? AND analysis_id=? AND actor_id=?",
                (question_id, analysis_id, actor.actor_id),
            ).fetchone()
            return None if row is None else _decode(row)

    def start(self, question_id: str) -> bool:
        """queued → running; False if the question is no longer queued."""
        with _transaction(self.path, version=QUESTION_VERSION) as connection:
            cursor = connection.execute(
                "UPDATE analysis_questions SET status='running', updated_at=? "
                "WHERE question_id=? AND status='queued'", (_timestamp(_now()), question_id),
            )
            return cursor.rowcount == 1

    def finish(self, question_id: str, *, answer: str | None = None, claim_refs: list[str] | None = None,
               error: TaskError | None = None) -> None:
        if (answer is None) == (error is None) or (answer is not None and not claim_refs):
            raise RuntimeUnavailable
        with _transaction(self.path, version=QUESTION_VERSION) as connection:
            row = connection.execute(f"SELECT {_COLUMNS} FROM analysis_questions WHERE question_id=?",
                                     (question_id,)).fetchone()
            if row is None or _decode(row).status not in ACTIVE:
                raise RuntimeUnavailable
            if answer is not None and row[3] != "running":
                raise RuntimeUnavailable
            stamp = _timestamp(max(_now(), _stored_timestamp(row[10])))
            new_row = (*row[:3], "failed" if error else "completed", row[4], row[5], answer,
                       json.dumps(claim_refs or []), error.model_dump_json() if error else None, row[9], stamp)
            _decode(new_row)  # Reuse the persisted-record checks before any write.
            connection.execute(
                "UPDATE analysis_questions SET status=?, answer=?, claim_refs_json=?, error_json=?, "
                "updated_at=? WHERE question_id=?", (*new_row[3:4], *new_row[6:9], stamp, question_id),
            )
