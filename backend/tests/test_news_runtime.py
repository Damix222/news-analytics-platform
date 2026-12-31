from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier, Event

from pydantic import ValidationError
import pytest

from app.config import Settings, load_settings
from app.main import create_app
from app.storage import news_runtime as runtime
from support.news_fixtures import (
    BASE, news_repository, runtime_clock, runtime_path, synthetic_news,  # noqa: F401
)


def test_roundtrip_reopen_and_dto(news_repository, runtime_path):
    original = synthetic_news()
    assert news_repository.save(original) == original
    snapshot, items = runtime.NewsRuntimeRepository(runtime_path).snapshot()
    assert snapshot == BASE
    assert items == [original]
    assert items[0].topics == ["interest_rates"]
    with closing(sqlite3.connect(runtime_path)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert connection.execute("PRAGMA user_version").fetchone() == (runtime.SCHEMA_VERSION,)
        assert connection.execute("PRAGMA application_id").fetchone() == (runtime.APPLICATION_ID,)
    runtime_path.unlink()  # No handles held by the repository (Windows too).


@pytest.mark.parametrize("key", ["news_id", "source_url", "content_fingerprint", "all"])
def test_each_duplicate_returns_unchanged_first_record(news_repository, runtime_path, key):
    first = synthetic_news()
    news_repository.save(first)
    incoming = synthetic_news(1).model_dump()
    keys = ("news_id", "source_url", "content_fingerprint") if key == "all" else (key,)
    for name in keys:
        incoming[name] = getattr(first, name)
    incoming["topics"] = ["strategy"]
    incoming["fetched_at"] = BASE + timedelta(hours=1)
    assert news_repository.save(type(first).model_validate(incoming)) == first
    assert news_repository.snapshot()[1] == [first]
    with closing(sqlite3.connect(runtime_path)) as connection:
        assert connection.execute("SELECT first_seen_at FROM news_items").fetchone()[0] == runtime._timestamp(BASE)


def test_real_adapter_url_and_fingerprint_dedup(news_repository):
    first = synthetic_news(url="HTTPS://EXAMPLE.ORG/first#fragment")
    same_url = synthetic_news(1, url="https://example.org/first")
    same_text = synthetic_news(url="https://example.org/mirror")
    assert same_url.news_id == first.news_id
    assert same_text.content_fingerprint == first.content_fingerprint
    assert news_repository.save_many([first, same_url, same_text]) == [first, first, first]
    assert news_repository.snapshot()[1] == [first]


@pytest.mark.parametrize("left,right", [
    ("news_id", "source_url"), ("news_id", "content_fingerprint"),
    ("source_url", "content_fingerprint"),
])
def test_ambiguous_identity_rolls_back_entire_batch(news_repository, left, right):
    a, b, fresh = synthetic_news(1), synthetic_news(2), synthetic_news(3)
    news_repository.save_many([a, b])
    conflict = synthetic_news(4).model_dump()
    conflict[left] = getattr(a, left)
    conflict[right] = getattr(b, right)
    with pytest.raises(runtime.NewsIdentityConflict):
        news_repository.save_many([fresh, type(a).model_validate(conflict)])
    assert set(n.news_id for n in news_repository.snapshot()[1]) == {a.news_id, b.news_id}


@pytest.mark.parametrize("key", ["news_id", "source_url", "content_fingerprint"])
def test_sqlite_itself_enforces_unique_keys(news_repository, runtime_path, key):
    original = synthetic_news()
    news_repository.save(original)
    with closing(sqlite3.connect(runtime_path)) as connection:
        row = list(connection.execute("SELECT * FROM news_items").fetchone())
        for position in range(3):
            if position != ["news_id", "source_url", "content_fingerprint"].index(key):
                row[position] += "_other"
        with connection, pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO news_items VALUES (?, ?, ?, ?, ?, ?)", row)


def test_competing_connections_first_write_wins(runtime_path):
    count = 8
    barrier = Barrier(count)

    def save(number):
        repository = runtime.NewsRuntimeRepository(runtime_path)
        # Different content but the same adapter URL / ID.
        item = synthetic_news(number, url="https://example.org/concurrent")
        barrier.wait(timeout=10)
        return repository.save(item)

    with ThreadPoolExecutor(max_workers=count) as executor:
        results = list(executor.map(save, range(count)))
    assert all(item == results[0] for item in results)
    assert runtime.NewsRuntimeRepository(runtime_path).snapshot()[1] == [results[0]]


def test_late_backdated_fetch_excluded_even_with_identical_clock(news_repository, runtime_clock):
    first, late = synthetic_news(1), synthetic_news(2)
    news_repository.save(first)
    snapshot, before = news_repository.snapshot()
    news_repository.save(late)
    assert news_repository.snapshot(snapshot)[1] == before == [first]
    runtime_clock["now"] += timedelta(microseconds=1)
    assert len(news_repository.snapshot()[1]) == 2


def test_boundary_survives_reopen_and_clock_rollback(news_repository, runtime_clock, runtime_path):
    snapshot, _ = news_repository.snapshot()
    runtime_clock["now"] -= timedelta(seconds=1)
    reopened = runtime.NewsRuntimeRepository(runtime_path)
    reopened.save(synthetic_news())
    with pytest.raises(runtime.RuntimeUnavailable):
        reopened.snapshot()
    runtime_clock["now"] = snapshot
    assert reopened.snapshot(snapshot)[1] == []
    runtime_clock["now"] += timedelta(seconds=1)
    assert len(reopened.snapshot()[1]) == 1


def test_reader_waits_for_uncommitted_writer(news_repository, runtime_path, monkeypatch):
    writer_locked, release = Event(), Event()
    real_now = runtime._now

    def blocked_now():
        if not writer_locked.is_set():
            writer_locked.set()
            assert release.wait(10)
        return real_now()

    monkeypatch.setattr(runtime, "_now", blocked_now)
    with ThreadPoolExecutor(max_workers=2) as executor:
        writer = executor.submit(news_repository.save, synthetic_news())
        assert writer_locked.wait(10)
        reader = executor.submit(runtime.NewsRuntimeRepository(runtime_path).snapshot)
        try:
            assert not reader.done()
        finally:
            release.set()
        assert reader.result(timeout=10)[1] == [writer.result(timeout=10)]


def test_writer_waits_for_snapshot_and_cannot_backfill_it(news_repository, monkeypatch):
    original = news_repository.save(synthetic_news())
    reader_locked, release, writer_started = Event(), Event(), Event()
    decode = runtime._decode

    def blocked_decode(row):
        reader_locked.set()
        assert release.wait(10)
        return decode(row)

    monkeypatch.setattr(runtime, "_decode", blocked_decode)

    def save_late():
        writer_started.set()
        return news_repository.save(synthetic_news(1))

    with ThreadPoolExecutor(max_workers=2) as executor:
        reader = executor.submit(news_repository.snapshot)
        assert reader_locked.wait(10)
        writer = executor.submit(save_late)
        try:
            assert writer_started.wait(10)
            assert not writer.done()
        finally:
            release.set()
        snapshot, items = reader.result(timeout=10)
        writer.result(timeout=10)
    assert items == [original]
    assert news_repository.snapshot(snapshot)[1] == items


def test_busy_database_is_safe_and_releases_connection(news_repository, runtime_path, monkeypatch):
    monkeypatch.setattr(runtime, "BUSY_TIMEOUT_MS", 20)
    with closing(sqlite3.connect(runtime_path)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(runtime.RuntimeUnavailable):
                news_repository.snapshot()
        finally:
            blocker.rollback()
    assert news_repository.snapshot()[1] == []


@pytest.mark.parametrize("kind", ["empty", "foreign", "version", "application", "index", "state", "trigger"])
def test_initialize_never_adopts_or_migrates_unknown_file(runtime_path, kind):
    with closing(sqlite3.connect(runtime_path)) as connection:
        with connection:
            if kind == "version":
                connection.execute("PRAGMA user_version=99")
            elif kind == "application":
                connection.execute("PRAGMA application_id=99")
            elif kind == "index":
                connection.execute("DROP INDEX news_snapshot_idx")
            elif kind == "state":
                connection.execute("DELETE FROM runtime_news_state")
            elif kind == "trigger":
                connection.execute("CREATE TRIGGER extra AFTER INSERT ON news_items BEGIN SELECT 1; END")
    if kind in ("empty", "foreign"):
        runtime_path.unlink()
        if kind == "empty":
            runtime_path.touch()
        else:
            with closing(sqlite3.connect(runtime_path)) as connection:
                connection.execute("CREATE TABLE unrelated (id INTEGER)")
    before = runtime_path.read_bytes()
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.initialize_runtime(runtime_path)
    assert runtime_path.read_bytes() == before
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.NewsRuntimeRepository(runtime_path).snapshot()
    runtime_path.unlink()


@pytest.mark.parametrize("kind", ["missing", "corrupt", "directory", "relative", "unset"])
def test_bad_paths_do_not_create_database(tmp_path, kind):
    path = tmp_path / "missing.sqlite"
    if kind == "corrupt":
        path.write_bytes(b"synthetic corrupt database")
    elif kind == "directory":
        path.mkdir()
    elif kind == "relative":
        path = Path("relative.sqlite")
    elif kind == "unset":
        path = None
    with pytest.raises(runtime.RuntimeUnavailable):
        runtime.NewsRuntimeRepository(path).save(synthetic_news())
    if kind == "missing":
        assert not path.exists()


@pytest.mark.parametrize("operation", ["success", "duplicate", "conflict", "corrupt_json"])
def test_all_connections_closed_on_success_and_failure(news_repository, runtime_path, monkeypatch, operation):
    a, b = synthetic_news(1), synthetic_news(2)
    news_repository.save_many([a, b])
    if operation == "corrupt_json":
        with closing(sqlite3.connect(runtime_path)) as connection:
            with connection:
                connection.execute("UPDATE news_items SET item_json='{}'")
    opened = []
    connect = sqlite3.connect

    class ObservedConnection(sqlite3.Connection):
        closed = False

        def close(self):
            super().close()
            self.closed = True

    def observed(*args, **kwargs):
        connection = connect(*args, **kwargs, factory=ObservedConnection)
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", observed)
    if operation == "success":
        news_repository.save(synthetic_news(3))
        news_repository.snapshot()
    elif operation == "duplicate":
        news_repository.save(a)
    elif operation == "conflict":
        with pytest.raises(runtime.NewsIdentityConflict):
            news_repository.save(a.model_copy(update={"source_url": b.source_url}))
    else:
        with pytest.raises(runtime.RuntimeUnavailable):
            news_repository.snapshot()
    assert opened and all(connection.closed for connection in opened)
    runtime_path.unlink()


def test_config_and_import_have_no_io(tmp_path, monkeypatch):
    path = tmp_path / "not-created.sqlite"
    monkeypatch.setenv("RUNTIME_DB_PATH", str(path))
    assert load_settings().runtime_db_path == path
    create_app(Settings(runtime_db_path=path))
    assert not path.exists()
    process = subprocess.run(
        [sys.executable, "-c", "import app.main; import app.storage.news_runtime"],
        env={**os.environ, "RUNTIME_DB_PATH": str(path)}, capture_output=True, timeout=20,
    )
    assert process.returncode == 0, process.stderr
    assert not path.exists()
    monkeypatch.setenv("RUNTIME_DB_PATH", "relative.sqlite")
    with pytest.raises(ValidationError):
        load_settings()
    with pytest.raises(ValidationError):
        Settings(runtime_db_path=path, catalog_db_path=path)


def test_explicit_init_cli_is_idempotent_and_keeps_data(news_repository, runtime_path):
    original = news_repository.save(synthetic_news())
    process = subprocess.run(
        [sys.executable, "-m", "app.storage.news_runtime", "--init"],
        env={**os.environ, "RUNTIME_DB_PATH": str(runtime_path), "CATALOG_DB_PATH": ""},
        capture_output=True, timeout=20,
    )
    assert process.returncode == 0, process.stderr
    assert news_repository.snapshot()[1] == [original]
