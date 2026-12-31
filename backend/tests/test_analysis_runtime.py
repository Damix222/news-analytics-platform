"""Synthetic v1/v2 migration, lifecycle and Windows connection guarantees."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from app.contracts import CreateAnalysis
from app.modules.access.service import ActorResolver
from app.storage import news_runtime as runtime
from app.storage import analysis_runtime as analysis
from support.news_fixtures import synthetic_news


def v1_database(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        with connection:
            for ddl in runtime.SCHEMA_V1.values():
                connection.execute(ddl)
            connection.execute("INSERT INTO runtime_news_state VALUES (1,NULL)")
            connection.execute(f"PRAGMA application_id={runtime.APPLICATION_ID}")
            connection.execute("PRAGMA user_version=1")
    return path


def news_contents(path):
    with closing(sqlite3.connect(path)) as connection:
        return (connection.execute("SELECT * FROM news_items").fetchall(),
                connection.execute("SELECT * FROM runtime_news_state").fetchall())


def test_v1_migration_preserves_every_byte_of_news_and_snapshot(tmp_path):
    path = v1_database(tmp_path / "runtime %.sqlite")
    news = runtime.NewsRuntimeRepository(path)
    original = news.save(synthetic_news())
    snapshot, before = news.snapshot()
    persisted = news_contents(path)
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.initialize_runtime(path)  # No implicit upgrade even in initializer.
    runtime.migrate_runtime_v1_v2(path)
    runtime.migrate_runtime_v1_v2(path)
    runtime.initialize_runtime(path)
    assert news_contents(path) == persisted
    assert news.snapshot(snapshot)[1] == before == [original]
    assert news.save(original) == original
    assert news_contents(path) == persisted
    with runtime._transaction(path, version=2):
        pass
    path.unlink()


@pytest.mark.parametrize("damage", ["version", "table", "index", "json", "corrupt", "missing"])
def test_migration_rejects_unknown_or_damaged_runtime_without_changes(tmp_path, damage):
    path = v1_database(tmp_path / "runtime.sqlite")
    runtime.NewsRuntimeRepository(path).save(synthetic_news())
    if damage in ("version", "table", "index", "json"):
        with closing(sqlite3.connect(path)) as connection:
            with connection:
                connection.execute({
                    "version": "PRAGMA user_version=999",
                    "table": "CREATE TABLE unknown (x TEXT)",
                    "index": "DROP INDEX news_snapshot_idx",
                    "json": "UPDATE news_items SET item_json='{}'",
                }[damage])
    elif damage == "corrupt":
        path.write_bytes(b"synthetic damaged SQLite")
    else:
        path.unlink()
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.migrate_runtime_v1_v2(path)
    assert (path.read_bytes() if path.exists() else None) == before


def test_migration_rolls_back_all_ddl_on_failure(tmp_path, monkeypatch):
    path = v1_database(tmp_path / "runtime.sqlite")
    news = runtime.NewsRuntimeRepository(path)
    news.save(synthetic_news())
    before = news_contents(path)
    validate = runtime._validate_schema

    def fail_after_ddl(connection, version=None):
        if version == 2:
            raise runtime.RuntimeUnavailable
        validate(connection, version)

    monkeypatch.setattr(runtime, "_validate_schema", fail_after_ddl)
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.migrate_runtime_v1_v2(path)
    with closing(sqlite3.connect(path)) as connection:
        validate(connection, 1)
        assert connection.execute("SELECT name FROM sqlite_schema WHERE name='analyses'").fetchall() == []
    assert news_contents(path) == before
    path.unlink()


def test_migration_cli_idempotent_and_refuses_live_lease(tmp_path):
    path = v1_database(tmp_path / "runtime.sqlite")
    command = [sys.executable, "-m", "app.storage.news_runtime", "--migrate-v1-v2"]
    env = {**os.environ, "RUNTIME_DB_PATH": str(path), "CATALOG_DB_PATH": ""}
    with runtime.runtime_lease(path):
        result = subprocess.run(command, env=env, capture_output=True, timeout=20)
        assert result.returncode == 1
    for _ in range(2):
        result = subprocess.run(command, env=env, capture_output=True, timeout=20)
        assert result.returncode == 0, result.stderr
    path.unlink()


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("use_alias", [False, True])
@pytest.mark.parametrize("operation", ["lease", "initialize", "migrate"])
def test_hardlinked_runtime_refused_before_sqlite_io(tmp_path, monkeypatch, version, use_alias, operation):
    path = tmp_path / "runtime.sqlite"
    if version == 1:
        v1_database(path)
    else:
        runtime.initialize_runtime(path)
    before = path.read_bytes()
    alias = tmp_path / "another-runtime.sqlite"
    os.link(path, alias)
    target = alias if use_alias else path
    assert path.samefile(alias) and target.stat().st_nlink == 2

    def forbidden(*args, **kwargs):
        pytest.fail("Hardlink alias reached SQLite")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", forbidden)
        with pytest.raises(runtime.RuntimeUnavailable):
            if operation == "lease":
                with runtime.runtime_lease(target):
                    pytest.fail("Hardlink alias acquired a lease")
            elif operation == "initialize":
                runtime.initialize_runtime(target)
            else:
                runtime.migrate_runtime_v1_v2(target)
    assert path.read_bytes() == before
    alias.unlink()
    # Removing the alias restores normal offline initialization/migration.
    if version == 1:
        runtime.migrate_runtime_v1_v2(path)
    runtime.initialize_runtime(path)
    path.unlink()  # Rejected acquisitions must not retain file handles.


def test_hardlink_added_during_lease_acquisition_is_rejected_and_lock_released(tmp_path, monkeypatch):
    path = tmp_path / "runtime.sqlite"
    runtime.initialize_runtime(path)
    alias = tmp_path / "alias.sqlite"
    lock_path = path.with_name(path.name + ".lock")
    original_open = Path.open

    def link_before_lock(candidate, *args, **kwargs):
        if candidate == lock_path:
            os.link(path, alias)
        return original_open(candidate, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", link_before_lock)
        with pytest.raises(runtime.RuntimeUnavailable):
            with runtime.runtime_lease(path):
                pytest.fail("New hardlink bypassed the post-acquisition check")
    assert path.samefile(alias)
    alias.unlink()
    with runtime.runtime_lease(path):
        pass
    path.unlink()


@pytest.fixture
def analysis_store(tmp_path):
    path = tmp_path / "runtime.sqlite"
    runtime.initialize_runtime(path)
    item = runtime.NewsRuntimeRepository(path).save(synthetic_news())
    actor = ActorResolver(demo_mode=True).resolve("demo_ceo")
    repository = analysis.AnalysisRuntimeRepository(path)
    return path, repository, actor, CreateAnalysis(company_id="U_10101", news_id=item.news_id)


def test_duplicate_guard_atomic_and_queue_bounded(analysis_store, monkeypatch):
    path, repository, actor, request = analysis_store

    def create(_):
        try:
            return repository.create(actor, request)
        except analysis.AnalysisAlreadyActive:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(create, range(6)))
    assert sum(r is not None for r in results) == 1
    monkeypatch.setattr(analysis, "MAX_PENDING", 1)
    other_actor = ActorResolver(demo_mode=True).resolve("demo_cfo")
    with pytest.raises(analysis.AnalysisQueueFull):
        repository.create(other_actor, request)
    state = next(r for r in results if r is not None)
    assert repository.traces(state.analysis_id, actor) == []
    assert repository.get(state.analysis_id, other_actor) is None
    actor.allowed_company_ids = []
    assert repository.get(state.analysis_id, actor) is None
    path.unlink()


@pytest.mark.parametrize("damage", ["state_json", "identity", "trace_json", "trace_identity"])
def test_corrupt_records_fail_closed_and_release_handles(analysis_store, damage):
    path, repository, actor, request = analysis_store
    state = repository.create(actor, request)
    repository.begin_step(state.analysis_id)
    with closing(sqlite3.connect(path)) as connection:
        with connection:
            if damage == "identity":
                connection.execute("PRAGMA ignore_check_constraints=ON")
                connection.execute("UPDATE analyses SET llm_mode='bad'")
            else:
                connection.execute({
                    "state_json": "UPDATE analyses SET created_at='bad'",
                    "trace_json": "UPDATE agent_traces SET trace_json='{}'",
                    "trace_identity": "UPDATE agent_traces SET step_index=99",
                }[damage])
    with pytest.raises(runtime.RuntimeUnavailable):
        repository.traces(state.analysis_id, actor)
    path.unlink()


def legacy_v2_database(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        with connection:
            for ddl in runtime.SCHEMA_V2.values():
                connection.execute(ddl.replace("llm_mode IN ('mock','live')", "llm_mode = 'mock'"))
            connection.execute("INSERT INTO runtime_news_state VALUES (1,NULL)")
            connection.execute(f"PRAGMA application_id={runtime.APPLICATION_ID}")
            connection.execute("PRAGMA user_version=2")
    news = runtime.NewsRuntimeRepository(path).save(synthetic_news())
    actor = ActorResolver(demo_mode=True).resolve("demo_ceo")
    repo = analysis.AnalysisRuntimeRepository(path)
    state = repo.create(actor, CreateAnalysis(company_id=actor.allowed_company_ids[0], news_id=news.news_id))
    trace = repo.begin_step(state.analysis_id)
    return repo, actor, state, trace, news


def test_live_migration_preserves_v2_mock_rows_and_is_idempotent(tmp_path):
    repo, actor, state, trace, news = legacy_v2_database(tmp_path / "runtime.sqlite")
    before = repo.get(state.analysis_id, actor), repo.traces(state.analysis_id, actor), news_contents(repo.path)
    runtime.initialize_runtime(repo.path)  # Existing legacy stores remain supported.
    runtime.migrate_runtime_v2_live(repo.path)
    runtime.migrate_runtime_v2_live(repo.path)
    assert (repo.get(state.analysis_id, actor), repo.traces(state.analysis_id, actor), news_contents(repo.path)) == before
    with closing(sqlite3.connect(repo.path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()
    other = runtime.NewsRuntimeRepository(repo.path).save(synthetic_news(1))
    live = repo.create(actor, CreateAnalysis(company_id=actor.allowed_company_ids[0], news_id=other.news_id), llm_mode="live")
    assert repo.get(live.analysis_id, actor).state.llm_mode == "live"
    repo.recover()
    assert repo.get(state.analysis_id, actor).state.error.code == "interrupted_by_restart"
    assert repo.traces(state.analysis_id, actor)[0].status == "failed"
    assert repo.get(live.analysis_id, actor).state.error.code == "interrupted_by_restart"


def test_live_migration_rollback_and_exclusive_lease(tmp_path, monkeypatch):
    repo, actor, state, trace, news = legacy_v2_database(tmp_path / "runtime.sqlite")
    with closing(sqlite3.connect(repo.path)) as connection:
        schema = connection.execute("SELECT name,sql FROM sqlite_schema ORDER BY name").fetchall()
    with runtime.runtime_lease(repo.path):
        with pytest.raises(runtime.RuntimeUnavailable):
            runtime.migrate_runtime_v2_live(repo.path)
    monkeypatch.setitem(runtime.ANALYSIS_SCHEMA, "analysis_company_idx", "invalid SQL")
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.migrate_runtime_v2_live(repo.path)
    assert repo.get(state.analysis_id, actor).state.status == "running"
    assert repo.traces(state.analysis_id, actor) == [trace]
    with closing(sqlite3.connect(repo.path)) as connection:
        assert connection.execute("SELECT name,sql FROM sqlite_schema ORDER BY name").fetchall() == schema


def test_live_migration_retains_completed_mock_insight(tmp_path):
    from app.modules.ai.builder import build_insight
    from app.modules.ai.inputs import CompanyFact, InsightRequest, NewsInput
    repo, actor, state, trace, news = legacy_v2_database(tmp_path / "runtime.sqlite")
    result = build_insight(InsightRequest(
        analysis_id=state.analysis_id, company_id=actor.allowed_company_ids[0], role=actor.role,
        news=NewsInput(news_id=news.news_id, title=news.title),
        company_facts=(CompanyFact("MAINOKVED_CODE", "OKVED", "47.71"),),
    ))
    repo.finish_step(trace)
    verification = repo.begin_step(state.analysis_id, verification=True)
    repo.finish_step(verification)
    repo.finish(state.analysis_id, insight=result)
    before = repo.get(state.analysis_id, actor), repo.traces(state.analysis_id, actor)
    runtime.migrate_runtime_v2_live(repo.path)
    repo.recover()
    assert (repo.get(state.analysis_id, actor), repo.traces(state.analysis_id, actor)) == before
    assert before[0].state.status == "completed" and before[0].state.insight == result
