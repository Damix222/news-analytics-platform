"""Runtime v3 (AI-QUESTIONS-01): v2/v3 compatibility, backup, migration and restore."""

from contextlib import closing
import json
import shutil
import sqlite3
import time

import pytest

from app.config import Settings
from app.contracts import ActorContext
from app.demo.seed_news import seed_news
from app.modules.questions.repository import QuestionRepository
from app.storage import news_runtime as runtime
from test_analysis_runtime import legacy_v2_database, v1_database
from test_core import assert_envelope
from test_questions_api import C1, FakeProvider, ask, client_for, wait_question

CEO = ActorContext(actor_id="demo_ceo", role="ceo", allowed_company_ids=["U_10101", "U_20202", "U_30303"], demo=True)
V2_TABLES = runtime.SCHEMA_V2_TABLES


def v2_runtime(path):
    """A store exactly as the pre-AI-QUESTIONS code created it (live-capable v2)."""
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        with connection:
            for ddl in runtime.SCHEMA_V2.values():
                connection.execute(ddl)
            connection.execute("INSERT INTO runtime_news_state VALUES (1,NULL)")
            connection.execute(f"PRAGMA application_id={runtime.APPLICATION_ID}")
            connection.execute("PRAGMA user_version=2")
    return path


def settings_for(path, mode="mock"):
    settings = Settings(demo_mode=True, synthetic_demo_mode=True, runtime_db_path=path,
                        analysis_execution_mode=mode)
    seed_news(settings)
    return settings


def version(path):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("PRAGMA user_version").fetchone()[0]


def contents(path, tables=V2_TABLES):
    with closing(sqlite3.connect(path)) as connection:
        return {t: connection.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in tables}


def run_analysis(client):
    news = client.get("/api/v1/news", params={"company_id": "U_10101"}).json()["items"][0]["news"]
    aid = client.post("/api/v1/analyses", json={"company_id": "U_10101", "news_id": news["news_id"]}).json()["analysis_id"]
    deadline = time.monotonic() + 8
    while (state := client.get(f"/api/v1/analyses/{aid}").json())["status"] not in ("completed", "failed"):
        assert time.monotonic() < deadline
        time.sleep(.01)
    assert state["status"] == "completed"
    return aid, state


@pytest.fixture(params=[2, 3])
def store(request, tmp_path):
    path = tmp_path / "runtime.sqlite"
    if request.param == 2:
        v2_runtime(path)
    else:
        runtime.initialize_runtime(path)
    return request.param, settings_for(path)


def test_news_analyses_and_traces_work_on_v2_and_v3(store):
    expected, settings = store
    with client_for(settings) as client:
        aid, state = run_analysis(client)
        trace = client.get(f"/api/v1/analyses/{aid}/trace").json()
        assert trace["items"] and client.get("/api/v1/news", params={"company_id": "U_20202"}).status_code == 200
    with client_for(settings) as restarted:  # Startup recovery runs on both versions.
        assert restarted.get(f"/api/v1/analyses/{aid}").json() == state
        assert restarted.get(f"/api/v1/analyses/{aid}/trace").json() == trace
    with client_for(settings, FakeProvider(C1), analysis_execution_mode="live") as client:
        response = ask(client, aid)
        if expected == 2:
            assert_envelope(response, 503, "http_503")
            assert_envelope(client.get(f"/api/v1/analyses/{aid}/questions/question_x"), 503, "http_503")
        else:
            assert wait_question(client, aid, response.json()["question_id"]).status == "completed"
    assert version(settings.runtime_db_path) == expected  # Nothing migrated implicitly.


def test_init_creates_v3_and_only_verifies_existing_v2(tmp_path):
    fresh = tmp_path / "fresh.sqlite"
    runtime.initialize_runtime(fresh)
    assert version(fresh) == 3
    old = v2_runtime(tmp_path / "old.sqlite")
    runtime.initialize_runtime(old)
    assert version(old) == 2


def test_migration_of_filled_v2_with_verified_backup(tmp_path):
    settings = settings_for(v2_runtime(tmp_path / "runtime.sqlite"))
    path, backup = settings.runtime_db_path, tmp_path / "backup" / "runtime-v2.sqlite"
    backup.parent.mkdir()
    with client_for(settings) as client:
        aid, state = run_analysis(client)
        trace = client.get(f"/api/v1/analyses/{aid}/trace").json()
    before = contents(path)
    assert all(before[t] for t in ("news_items", "analyses", "agent_traces"))

    runtime.migrate_runtime_v2_v3(path, backup)
    assert version(path) == 3 and contents(path) == before
    assert version(backup) == 2 and contents(backup) == before
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()
        assert connection.execute("PRAGMA application_id").fetchone()[0] == runtime.APPLICATION_ID

    # v3 → v3 is a no-op and needs no new backup.
    stamp = backup.stat().st_mtime_ns
    runtime.migrate_runtime_v2_v3(path)
    runtime.migrate_runtime_v2_v3(path, tmp_path / "unused.sqlite")
    assert not (tmp_path / "unused.sqlite").exists() and backup.stat().st_mtime_ns == stamp
    assert contents(path) == before

    with client_for(settings, FakeProvider(C1), analysis_execution_mode="live") as client:
        assert client.get(f"/api/v1/analyses/{aid}").json() == state
        assert client.get(f"/api/v1/analyses/{aid}/trace").json() == trace
        assert wait_question(client, aid, ask(client, aid).json()["question_id"]).status == "completed"


def test_v2_migration_requires_a_new_backup(tmp_path):
    path = v2_runtime(tmp_path / "runtime.sqlite")
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.migrate_runtime_v2_v3(path)
    existing = tmp_path / "existing.sqlite"
    existing.write_bytes(b"keep")
    for target in (existing, path, runtime.Path("relative.sqlite")):
        with pytest.raises(runtime.RuntimeUnavailable):
            runtime.migrate_runtime_v2_v3(path, target)
    assert existing.read_bytes() == b"keep" and version(path) == 2


def test_backup_includes_uncheckpointed_wal(tmp_path):
    path = v2_runtime(tmp_path / "runtime.sqlite")
    settings = settings_for(path)  # Seeded rows may still be only in the WAL file.
    with closing(sqlite3.connect(path)) as holder:  # Keeps the WAL from being checkpointed away.
        holder.execute("SELECT count(*) FROM news_items").fetchone()  # Opens the WAL as a reader.
        with client_for(settings) as client:
            run_analysis(client)
        wal = path.with_name(path.name + "-wal")
        assert wal.exists() and wal.stat().st_size > 0
        before = contents(path)
        naive = tmp_path / "naive" / "runtime.sqlite"
        naive.parent.mkdir()
        shutil.copyfile(path, naive)
        backup = tmp_path / "backup.sqlite"
        with runtime.runtime_lease(path):
            runtime.backup_runtime(path, backup)
    # A plain copy of the main file alone misses these WAL pages; the backup does not.
    assert contents(backup) == before and before["analyses"]
    assert contents(naive)["analyses"] != before["analyses"]


def test_failure_inside_transaction_rolls_back_to_working_v2(tmp_path, monkeypatch):
    settings = settings_for(v2_runtime(tmp_path / "runtime.sqlite"))
    path = settings.runtime_db_path
    with client_for(settings) as client:
        aid, state = run_analysis(client)
    before = contents(path)
    validate = runtime._validate_schema

    def fail_after_ddl(connection, version=None):
        if version == 3:
            raise runtime.RuntimeUnavailable
        validate(connection, version)

    monkeypatch.setattr(runtime, "_validate_schema", fail_after_ddl)
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.migrate_runtime_v2_v3(path, tmp_path / "backup.sqlite")
    monkeypatch.undo()
    assert version(path) == 2 and contents(path) == before
    with closing(sqlite3.connect(path)) as connection:
        assert not connection.execute("SELECT 1 FROM sqlite_schema WHERE name LIKE 'analysis_questions%'").fetchall()
    with client_for(settings) as client:
        assert client.get(f"/api/v1/analyses/{aid}").json() == state


def test_restore_from_backup_returns_a_working_v2(tmp_path):
    settings = settings_for(v2_runtime(tmp_path / "runtime.sqlite"))
    path, backup = settings.runtime_db_path, tmp_path / "backup.sqlite"
    with client_for(settings) as client:
        aid, state = run_analysis(client)
    before = contents(path)
    runtime.migrate_runtime_v2_v3(path, backup)
    with client_for(settings, FakeProvider(C1), analysis_execution_mode="live") as client:
        wait_question(client, aid, ask(client, aid).json()["question_id"])

    # Restore procedure from the runbook: server stopped, drop WAL/SHM sidecars, copy back.
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    shutil.copyfile(backup, path)
    assert version(path) == 2 and contents(path) == before
    with client_for(settings, FakeProvider(), analysis_execution_mode="live") as client:
        assert client.get(f"/api/v1/analyses/{aid}").json() == state
        assert_envelope(ask(client, aid), 503, "http_503")


@pytest.mark.parametrize("damage", ["extra_table", "changed_ddl", "extra_index", "application_id", "unknown_version"])
def test_strict_v3_schema(tmp_path, damage):
    path = tmp_path / "runtime.sqlite"
    runtime.initialize_runtime(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute({
            "extra_table": "CREATE TABLE shadow (x TEXT)",
            "changed_ddl": "ALTER TABLE analysis_questions ADD COLUMN note TEXT",
            "extra_index": "CREATE INDEX extra_idx ON analysis_questions (status)",
            "application_id": "PRAGMA application_id=1",
            "unknown_version": "PRAGMA user_version=4",
        }[damage])
        connection.commit()
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.initialize_runtime(path)
    with pytest.raises(runtime.RuntimeUnavailable):
        QuestionRepository(path).recover()


def test_v2_with_question_table_is_not_a_valid_v2_or_v3(tmp_path):
    """A silently extended v2 (table added, version left at 2) is refused."""
    path = v2_runtime(tmp_path / "runtime.sqlite")
    with closing(sqlite3.connect(path)) as connection:
        for ddl in runtime.QUESTION_SCHEMA.values():
            connection.execute(ddl)
        connection.commit()
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.initialize_runtime(path)
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.migrate_runtime_v2_v3(path, tmp_path / "backup.sqlite")


def test_v1_and_held_lease_are_refused(tmp_path):
    v1 = v1_database(tmp_path / "v1.sqlite")
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.migrate_runtime_v2_v3(v1, tmp_path / "b1.sqlite")
    v2 = v2_runtime(tmp_path / "v2.sqlite")
    with runtime.runtime_lease(v2):
        with pytest.raises(runtime.RuntimeUnavailable):
            runtime.migrate_runtime_v2_v3(v2, tmp_path / "b2.sqlite")
    assert version(v2) == 2 and not (tmp_path / "b2.sqlite").exists()


def test_live_migration_on_v3_keeps_question_rows_referencing_analyses(tmp_path):
    """Regression: migrate_runtime_v2_live replaces `analyses` while questions point at it."""
    repo, actor, state, trace, news = legacy_v2_database(tmp_path / "runtime.sqlite")
    runtime.migrate_runtime_v2_v3(repo.path, tmp_path / "backup.sqlite")
    stamp = "2026-10-24T00:00:00.000000+00:00"
    with closing(sqlite3.connect(repo.path)) as connection:
        connection.executemany("INSERT INTO analysis_questions VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            ("question_ok", state.analysis_id, actor.actor_id, "completed", "live", "Что?", "Ответ [1].",
             json.dumps([f"{state.analysis_id}.e"]), None, stamp, stamp),
            ("question_failed", state.analysis_id, actor.actor_id, "failed", "live", "А это?", None, "[]",
             '{"code":"llm_error","message":"LLM не ответила"}', stamp, stamp),
        ])
        connection.commit()
    before = contents(repo.path, (*V2_TABLES, "analysis_questions"))
    assert len(before["analysis_questions"]) == 2

    runtime.migrate_runtime_v2_live(repo.path)
    runtime.migrate_runtime_v2_live(repo.path)
    after = contents(repo.path, (*V2_TABLES, "analysis_questions"))
    assert after == before and version(repo.path) == 3
    with closing(sqlite3.connect(repo.path)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()
        assert "llm_mode IN ('mock','live')" in connection.execute(
            "SELECT sql FROM sqlite_schema WHERE name='analyses'").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError):  # The foreign key is still enforced.
            connection.execute("INSERT INTO analysis_questions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                               ("q_orphan", "analysis_missing", actor.actor_id, "queued", "live", "?", None,
                                "[]", None, stamp, stamp))
    runtime.initialize_runtime(repo.path)  # Still a valid v3.
