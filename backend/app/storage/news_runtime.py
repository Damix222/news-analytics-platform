"""Versioned shared runtime. Never opens SQLite at import time."""

from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import sqlite3

from pydantic import ValidationError

from app.contracts import NewsItem

APPLICATION_ID = 0x414C464E  # ALFN: distinct from the offline catalog/prototype.
SCHEMA_VERSION = 3
# Versions whose news and analysis tables the server reads; v3 adds clarifying questions.
ANALYSIS_VERSIONS = (2, 3)
BUSY_TIMEOUT_MS = 5000
SCHEMA_V1 = {
    "news_items": """CREATE TABLE news_items (
        news_id TEXT PRIMARY KEY NOT NULL,
        source_url TEXT NOT NULL UNIQUE,
        content_fingerprint TEXT NOT NULL UNIQUE,
        fetched_at TEXT NOT NULL,
        first_seen_at TEXT NOT NULL,
        item_json TEXT NOT NULL
    )""",
    "runtime_news_state": """CREATE TABLE runtime_news_state (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        latest_snapshot_at TEXT
    )""",
    "news_snapshot_idx": """CREATE INDEX news_snapshot_idx
        ON news_items (first_seen_at, fetched_at)""",
}

ANALYSIS_SCHEMA = {
    "analyses": """CREATE TABLE analyses (
        analysis_id TEXT PRIMARY KEY NOT NULL,
        actor_id TEXT NOT NULL,
        company_id TEXT NOT NULL,
        news_id TEXT NOT NULL REFERENCES news_items(news_id),
        role TEXT NOT NULL CHECK (role IN ('ceo','cfo')),
        scope TEXT NOT NULL CHECK (scope = 'company'),
        status TEXT NOT NULL CHECK (status IN
            ('queued','planning','running','verifying','completed','failed')),
        llm_mode TEXT NOT NULL CHECK (llm_mode IN ('mock','live')),
        insight_json TEXT,
        error_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((status = 'completed' AND insight_json IS NOT NULL AND error_json IS NULL)
            OR (status = 'failed' AND insight_json IS NULL AND error_json IS NOT NULL)
            OR (status IN ('queued','planning','running','verifying')
                AND insight_json IS NULL AND error_json IS NULL))
    )""",
    "analysis_active_idx": """CREATE UNIQUE INDEX analysis_active_idx
        ON analyses (actor_id, company_id, news_id)
        WHERE status IN ('queued','planning','running','verifying')""",
    "analysis_company_idx": """CREATE INDEX analysis_company_idx
        ON analyses (company_id, news_id, status)""",
    "agent_traces": """CREATE TABLE agent_traces (
        trace_id TEXT PRIMARY KEY NOT NULL,
        analysis_id TEXT NOT NULL REFERENCES analyses(analysis_id),
        step_index INTEGER NOT NULL CHECK (step_index >= 0),
        trace_json TEXT NOT NULL,
        UNIQUE (analysis_id, step_index)
    )""",
}
# v3 = v2 unchanged + clarifying questions (AI-QUESTIONS-01). Existing v2 stores
# stay readable; `--migrate-v2-v3` adds these objects offline.
QUESTION_SCHEMA = {
    "analysis_questions": """CREATE TABLE analysis_questions (
        question_id TEXT PRIMARY KEY NOT NULL,
        analysis_id TEXT NOT NULL REFERENCES analyses(analysis_id),
        actor_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued','running','completed','failed')),
        llm_mode TEXT NOT NULL CHECK (llm_mode = 'live'),
        question TEXT NOT NULL,
        answer TEXT,
        claim_refs_json TEXT NOT NULL,
        error_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((status = 'completed' AND answer IS NOT NULL AND error_json IS NULL)
            OR (status = 'failed' AND answer IS NULL AND error_json IS NOT NULL)
            OR (status IN ('queued','running') AND answer IS NULL AND error_json IS NULL))
    )""",
    "analysis_questions_idx": """CREATE INDEX analysis_questions_idx
        ON analysis_questions (analysis_id, actor_id)""",
}
SCHEMA_V2 = {**SCHEMA_V1, **ANALYSIS_SCHEMA}
SCHEMA_V2_TABLES = ("news_items", "runtime_news_state", "analyses", "agent_traces")
SCHEMA = {**SCHEMA_V2, **QUESTION_SCHEMA}


class RuntimeUnavailable(Exception):
    """Missing, corrupt, locked or unsupported runtime; no private diagnostics."""


class NewsIdentityConflict(Exception):
    """Different unique keys resolve to different rows; nothing is overwritten."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware datetime required")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _stored_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if _timestamp(parsed) != value:
        raise ValueError("Noncanonical runtime timestamp")
    return parsed


def _validate_schema(connection: sqlite3.Connection, version: int | tuple[int, ...] | None = None) -> None:
    if connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
        raise RuntimeUnavailable
    actual_version = connection.execute("PRAGMA user_version").fetchone()[0]
    allowed = (version,) if isinstance(version, int) else version
    if actual_version not in (1, 2, 3) or (allowed is not None and actual_version not in allowed):
        raise RuntimeUnavailable
    actual = {
        name: " ".join(sql.split())
        for name, sql in connection.execute(
            "SELECT name, sql FROM sqlite_schema WHERE sql IS NOT NULL"
        )
    }
    expected = {1: SCHEMA_V1, 2: SCHEMA_V2, 3: SCHEMA}[actual_version]
    normalized = {name: " ".join(sql.split()) for name, sql in expected.items()}
    legacy = dict(normalized)
    if actual_version >= 2:
        # A mock-only v2 analyses table stays valid, also after a v2→v3 migration.
        legacy["analyses"] = legacy["analyses"].replace(
            "llm_mode IN ('mock','live')", "llm_mode = 'mock'")
    if actual != normalized and actual != legacy:
        raise RuntimeUnavailable
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise RuntimeUnavailable
    rows = connection.execute(
        "SELECT singleton, latest_snapshot_at FROM runtime_news_state"
    ).fetchall()
    if len(rows) != 1 or rows[0][0] != 1:
        raise RuntimeUnavailable
    if rows[0][1] is not None:
        _stored_timestamp(rows[0][1])


@contextmanager
def _open(path: Path | None) -> Iterator[sqlite3.Connection]:
    try:
        if path is None or not path.is_absolute() or not path.is_file():
            raise RuntimeUnavailable
        connection = sqlite3.connect(
            f"{path.as_uri()}?mode=rw", uri=True,
            timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None,
        )
        try:
            connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            connection.execute("PRAGMA foreign_keys=ON")
            yield connection
        finally:
            connection.close()
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        raise RuntimeUnavailable from None


@contextmanager
def runtime_lease(path: Path | None) -> Iterator[None]:
    """Exclusive process lease shared by HTTP lifespan and offline operators.

    The sidecar stays on disk; OS locks are released even on process death.
    It contains no application data. Older v1 servers must be stopped manually.
    Resolve symbolic aliases and refuse multiply linked database files: their
    different names would have independent lease and SQLite WAL sidecars.
    """
    try:
        if path is None or not path.is_absolute() or not path.is_file():
            raise RuntimeUnavailable
        path = path.resolve(strict=True)
        if path.stat().st_nlink != 1:
            raise RuntimeUnavailable
        with path.with_name(path.name + ".lock").open("a+b") as handle:
            if handle.seek(0, 2) == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                # Check again after acquiring the lock, before any recovery or
                # migration can open SQLite, including links added during acquisition.
                if path.stat().st_nlink != 1:
                    raise RuntimeUnavailable
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        raise RuntimeUnavailable from None


def initialize_runtime(path: Path) -> None:
    try:
        if not path.is_absolute():
            raise RuntimeUnavailable
        try:
            with path.open("xb"):
                pass
            created = True
        except FileExistsError:
            created = False
        with runtime_lease(path):
            _initialize_runtime(path, created=created)
    except (OSError, ValueError):
        raise RuntimeUnavailable from None


def _initialize_runtime(path: Path, *, created: bool) -> None:
    """Create a NEW file only, or verify our existing schema; never migrate.

    Parent must already exist. An existing empty/foreign file is rejected before
    journal configuration or DDL. Failed new initialization may leave an empty
    file for operator inspection; it is never silently adopted on the next run.
    """
    try:
        if not path.is_absolute():
            raise RuntimeUnavailable
        with _open(path) as connection:
            if not created:
                _validate_schema(connection, ANALYSIS_VERSIONS)
            if connection.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                raise RuntimeUnavailable
            connection.execute("BEGIN IMMEDIATE")
            try:
                if created:
                    for ddl in SCHEMA.values():
                        connection.execute(ddl)
                    connection.execute("INSERT INTO runtime_news_state VALUES (1, NULL)")
                    connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                _validate_schema(connection, SCHEMA_VERSION if created else ANALYSIS_VERSIONS)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
    except (OSError, sqlite3.Error, ValueError):
        raise RuntimeUnavailable from None


@contextmanager
def _transaction(path: Path | None, *, version: int | None = None) -> Iterator[sqlite3.Connection]:
    with _open(path) as connection:
        # A read of a new snapshot and an insert share the writer lock. Thus a
        # pending write cannot commit retroactively into an already read page.
        connection.execute("BEGIN IMMEDIATE")
        try:
            _validate_schema(connection, version)
            if connection.execute("PRAGMA journal_mode").fetchone() != ("wal",):
                raise RuntimeUnavailable
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise


def migrate_runtime_v1_v2(path: Path) -> None:
    """Offline, transactional and idempotent; never rewrite news or snapshots."""
    with runtime_lease(path):
        with _transaction(path) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 2:
                return
            _validate_schema(connection, 1)
            # Validate persisted news too before accepting this as a v1 source.
            for row in connection.execute(f"SELECT {_COLUMNS} FROM news_items").fetchall():
                _decode(row)
            for ddl in ANALYSIS_SCHEMA.values():
                connection.execute(ddl)
            connection.execute("PRAGMA user_version=2")
            _validate_schema(connection, 2)


def migrate_runtime_v2_live(path: Path) -> None:
    """Offline, leased and atomic v2 constraint extension; retain all rows and IDs.

    Existing v2 mock stores stay readable before migration. Older binaries reject
    the extended schema, so rollback requires a backup instead of a code downgrade.
    """
    with runtime_lease(path):
        with _open(path) as connection:
            # Must be outside a transaction to disable FK enforcement while replacing
            # the parent table. The complete result is checked before commit.
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("BEGIN IMMEDIATE")
            try:
                _validate_schema(connection, ANALYSIS_VERSIONS)
                ddl = connection.execute(
                    "SELECT sql FROM sqlite_schema WHERE name='analyses'").fetchone()[0]
                if "llm_mode IN ('mock','live')" not in ddl:
                    connection.execute("CREATE TEMP TABLE saved_analyses AS SELECT * FROM analyses")
                    connection.execute("DROP TABLE analyses")
                    connection.execute(ANALYSIS_SCHEMA["analyses"])
                    connection.execute("INSERT INTO analyses SELECT * FROM saved_analyses")
                    connection.execute("DROP TABLE saved_analyses")
                    connection.execute(ANALYSIS_SCHEMA["analysis_active_idx"])
                    connection.execute(ANALYSIS_SCHEMA["analysis_company_idx"])
                if connection.execute("PRAGMA foreign_key_check").fetchall():
                    raise RuntimeUnavailable
                _validate_schema(connection, ANALYSIS_VERSIONS)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.execute("PRAGMA foreign_keys=ON")


def _contents(connection: sqlite3.Connection, tables: Iterable[str]) -> dict[str, list[tuple]]:
    return {table: connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables}


def backup_runtime(path: Path, backup_path: Path) -> None:
    """Consistent copy, WAL included, via the SQLite online backup API; then verified.

    The caller holds the runtime lease. The target must be a new absolute file
    outside Git; an existing file is never overwritten.
    """
    try:
        if not backup_path.is_absolute() or backup_path.exists() or backup_path.resolve() == path.resolve():
            raise RuntimeUnavailable
        with _open(path) as source:
            with closing(sqlite3.connect(backup_path)) as target:
                source.backup(target)
            source.execute("BEGIN")
            try:
                _validate_schema(source, ANALYSIS_VERSIONS)
                tables = [row[0] for row in source.execute("SELECT name FROM sqlite_schema WHERE type='table'")]
                expected = _contents(source, tables)
            finally:
                source.rollback()
        with _open(backup_path) as copy:
            _validate_schema(copy, ANALYSIS_VERSIONS)
            if _contents(copy, tables) != expected:
                raise RuntimeUnavailable
    except (OSError, sqlite3.Error, ValueError):
        raise RuntimeUnavailable from None


def migrate_runtime_v2_v3(path: Path, backup_path: Path | None = None) -> None:
    """Offline, leased, atomic and idempotent: v2 + clarifying questions = v3.

    A v2 store is first copied to `backup_path` and the copy is verified; no
    migration runs without it. Existing news, analyses and traces are compared
    before commit. v3 is a no-op. v2 binaries reject v3, so a code rollback
    means restoring that backup.
    """
    with runtime_lease(path):
        with _transaction(path, version=ANALYSIS_VERSIONS) as connection:
            if connection.execute("PRAGMA user_version").fetchone()[0] == 3:
                return
        if backup_path is None:
            raise RuntimeUnavailable
        backup_runtime(path, backup_path)
        with _transaction(path, version=2) as connection:
            before = _contents(connection, SCHEMA_V2_TABLES)
            for ddl in QUESTION_SCHEMA.values():
                connection.execute(ddl)
            connection.execute("PRAGMA user_version=3")
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeUnavailable
            _validate_schema(connection, 3)
            if _contents(connection, SCHEMA_V2_TABLES) != before:
                raise RuntimeUnavailable


_COLUMNS = "news_id, source_url, content_fingerprint, fetched_at, first_seen_at, item_json"


def _decode(row: tuple) -> NewsItem:
    try:
        item = NewsItem.model_validate_json(row[5])
        if (item.news_id, item.source_url, item.content_fingerprint,
                _timestamp(item.fetched_at)) != row[:4]:
            raise ValueError("Indexed fields disagree with NewsItem")
        _stored_timestamp(row[4])
        return item
    except (ValidationError, ValueError, TypeError, OverflowError):
        raise RuntimeUnavailable from None


class NewsRuntimeRepository:
    def __init__(
        self, path: Path | None, *,
        validate_read: Callable[[list[NewsItem]], None] | None = None,
        runtime_access: Callable[[], bool] | None = None,
    ):
        self.path = path  # Construction is I/O-free; missing configuration is 503 at use.
        self._read_validator = validate_read
        self._runtime_access = runtime_access

    def _require_runtime_access(self) -> None:
        if self._runtime_access is not None and not self._runtime_access():
            raise RuntimeUnavailable

    def _validate_read(self, connection: sqlite3.Connection) -> None:
        if self._read_validator is not None:
            # Validate ALL stored content, including rows outside a requested
            # snapshot, under the same lock as the read. Never cache approval.
            # Consume the cursor before decoding: error tracebacks must not
            # retain an active cursor and its file handle on Windows.
            self._read_validator([_decode(row) for row in connection.execute(
                f"SELECT {_COLUMNS} FROM news_items"
            ).fetchall()])

    def save(self, item: NewsItem) -> NewsItem:
        return self.save_many([item])[0]

    def check_available(self) -> None:
        """Check ownership/schema before external I/O, without advancing a snapshot."""
        self._require_runtime_access()
        with _transaction(self.path) as connection:
            self._validate_read(connection)

    def save_with_status(self, item: NewsItem) -> tuple[NewsItem, bool]:
        """Return the immutable winner and whether THIS transaction inserted it."""
        return self._save_many([item])[0]

    def save_many(
        self, items: Iterable[NewsItem], *,
        validate_existing: Callable[[list[NewsItem]], None] | None = None,
    ) -> list[NewsItem]:
        return [item for item, _ in self._save_many(items, validate_existing=validate_existing)]

    def _save_many(
        self, items: Iterable[NewsItem], *,
        validate_existing: Callable[[list[NewsItem]], None] | None = None,
    ) -> list[tuple[NewsItem, bool]]:
        self._require_runtime_access()
        # Revalidate even mutated DTO instances, before beginning the transaction.
        items = [NewsItem.model_validate(item.model_dump()) for item in items]
        result = []
        with _transaction(self.path) as connection:
            # Optional offline seed guard shares the insert lock. Checking in a
            # separate transaction would allow a concurrent foreign import.
            # As on reads, fetch all rows before any decode can raise.
            if validate_existing is not None:
                validate_existing([_decode(row) for row in connection.execute(
                    f"SELECT {_COLUMNS} FROM news_items"
                ).fetchall()])
            boundary = connection.execute(
                "SELECT latest_snapshot_at FROM runtime_news_state WHERE singleton=1"
            ).fetchone()[0]
            first_seen = _now()
            if boundary is not None:
                first_seen = max(first_seen, _stored_timestamp(boundary) + timedelta(microseconds=1))
            for item in items:
                matches = connection.execute(
                    f"SELECT {_COLUMNS} FROM news_items "
                    "WHERE news_id=? OR source_url=? OR content_fingerprint=?",
                    (item.news_id, item.source_url, item.content_fingerprint),
                ).fetchall()
                if len(matches) > 1:
                    raise NewsIdentityConflict
                if matches:
                    result.append((_decode(matches[0]), False))
                    continue
                connection.execute(
                    "INSERT INTO news_items VALUES (?, ?, ?, ?, ?, ?)",
                    (item.news_id, item.source_url, item.content_fingerprint,
                     _timestamp(item.fetched_at), _timestamp(first_seen), item.model_dump_json()),
                )
                result.append((item, True))
        return result

    def get_by_id(self, news_id: str) -> NewsItem | None:
        self._require_runtime_access()
        # Unlike snapshot(), a detail read never advances the snapshot boundary.
        with _transaction(self.path) as connection:
            self._validate_read(connection)
            row = connection.execute(
                f"SELECT {_COLUMNS} FROM news_items WHERE news_id=?", (news_id,)
            ).fetchone()
            return None if row is None else _decode(row)

    def snapshot(self, ranking_as_of: datetime | None = None) -> tuple[datetime, list[NewsItem]]:
        self._require_runtime_access()
        with _transaction(self.path) as connection:
            self._validate_read(connection)
            snapshot, stamp = _issue_snapshot(connection, ranking_as_of)
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM news_items WHERE first_seen_at<=? AND fetched_at<=?",
                (stamp, stamp),
            ).fetchall()
            return snapshot, [_decode(row) for row in rows]

    def snapshot_item(
        self, news_id: str, ranking_as_of: datetime | None = None,
    ) -> tuple[datetime, NewsItem | None]:
        """One row of snapshot(): same boundary and visibility rules, read by primary key."""
        self._require_runtime_access()
        with _transaction(self.path) as connection:
            self._validate_read(connection)
            snapshot, stamp = _issue_snapshot(connection, ranking_as_of)
            row = connection.execute(
                f"SELECT {_COLUMNS} FROM news_items WHERE news_id=? AND first_seen_at<=? AND fetched_at<=?",
                (news_id, stamp, stamp),
            ).fetchone()
            return snapshot, None if row is None else _decode(row)


def _issue_snapshot(connection, ranking_as_of: datetime | None) -> tuple[datetime, str]:
    now = _now()
    snapshot = ranking_as_of if ranking_as_of is not None else now
    stamp = _timestamp(snapshot)
    if snapshot > now:
        raise ValueError("Future snapshot")
    boundary = connection.execute(
        "SELECT latest_snapshot_at FROM runtime_news_state WHERE singleton=1"
    ).fetchone()[0]
    # Fail closed on a clock rollback behind an already issued snapshot.
    if boundary is not None and _timestamp(now) < boundary:
        raise RuntimeUnavailable
    if boundary is None or stamp > boundary:
        connection.execute(
            "UPDATE runtime_news_state SET latest_snapshot_at=? WHERE singleton=1", (stamp,)
        )
    return snapshot, stamp


if __name__ == "__main__":
    import argparse

    from app.config import load_settings

    parser = argparse.ArgumentParser(description="Offline runtime v3 initialization/migration; stop HTTP first")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--init", action="store_true")
    action.add_argument("--migrate-v1-v2", action="store_true")
    action.add_argument("--migrate-v2-v3", action="store_true")
    parser.add_argument("--backup", type=Path,
                        help="new absolute file for the verified v2 backup (required by --migrate-v2-v3 on v2)")
    args = parser.parse_args()
    if args.backup is not None and not args.migrate_v2_v3:
        parser.exit(2, "--backup is used only with --migrate-v2-v3\n")
    settings = load_settings()
    if settings.runtime_db_path is None:
        parser.exit(1, "RUNTIME_DB_PATH is required\n")
    try:
        if args.migrate_v1_v2:
            migrate_runtime_v1_v2(settings.runtime_db_path)
        elif args.migrate_v2_v3:
            migrate_runtime_v2_v3(settings.runtime_db_path, args.backup)
        else:
            initialize_runtime(settings.runtime_db_path)
    except RuntimeUnavailable:
        parser.exit(1, "Runtime operation refused. Stop all servers, verify schema/backup; retry offline."
                       + (" A v2 store needs --backup /new/absolute/file.sqlite." if args.migrate_v2_v3 else "")
                       + "\n")
    print("Runtime schema v3 verified" if args.migrate_v2_v3 else "Runtime schema verified")
