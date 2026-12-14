"""SQLite engine: connection settings, transactions, locking, WAL checkpoint."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table, Text, exc, insert, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.app.db.engine import (
    REQUIRED_SETTINGS,
    DatabaseConfigurationError,
    configure_connection,
    read_connection_settings,
)
from backend.app.db.session import Database, ReadOnlySessionError

metadata = MetaData()
parent = Table("parent", metadata, Column("id", Integer, primary_key=True), Column("name", Text))
child = Table(
    "child",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("parent_id", Integer, ForeignKey("parent.id"), nullable=False),
)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "printflow.db"


@pytest.fixture
def database(db_path: Path) -> Iterator[Database]:
    db = Database(db_path)
    metadata.create_all(db.engine)
    yield db
    db.close()


def _settings(database: Database) -> dict[str, object]:
    with database.engine.connect() as conn:
        return read_connection_settings(conn.connection.driver_connection)


# --- connection settings ---------------------------------------------------


def test_database_file_and_folder_are_created(db_path: Path, database: Database) -> None:
    assert db_path.is_file()


def test_required_settings_on_every_connection(database: Database) -> None:
    # Hold several connections open at once so the pool must create new ones.
    connections = [database.engine.connect() for _ in range(4)]
    try:
        for conn in connections:
            settings = read_connection_settings(conn.connection.driver_connection)
            assert settings == REQUIRED_SETTINGS
    finally:
        for conn in connections:
            conn.close()


def test_settings_reapplied_after_pool_is_recycled(database: Database) -> None:
    database.engine.dispose()  # throw away every pooled connection
    assert _settings(database) == REQUIRED_SETTINGS


def test_connection_rejected_when_wal_is_impossible() -> None:
    # An in-memory database cannot use WAL; it reports "memory" instead.
    raw = sqlite3.connect(":memory:")
    try:
        with pytest.raises(DatabaseConfigurationError, match="journal_mode='memory'"):
            configure_connection(raw)
    finally:
        raw.close()


def test_relative_path_is_refused() -> None:
    with pytest.raises(ValueError, match="absolute"):
        Database(Path("relative.db"))


def test_foreign_keys_are_enforced(database: Database) -> None:
    with pytest.raises(exc.IntegrityError, match="FOREIGN KEY"):
        with database.transaction() as session:
            session.execute(insert(child).values(id=1, parent_id=999))


# --- transactions ------------------------------------------------------------


def test_transaction_commits_on_success(database: Database) -> None:
    with database.transaction() as session:
        session.execute(insert(parent).values(id=1, name="a"))
    with database.read() as session:
        assert session.execute(select(parent.c.name)).scalar_one() == "a"


def test_transaction_rolls_back_everything_on_error(database: Database) -> None:
    with pytest.raises(RuntimeError):
        with database.transaction() as session:
            session.execute(insert(parent).values(id=1, name="a"))
            session.execute(insert(child).values(id=1, parent_id=1))
            raise RuntimeError("something failed half-way")
    with database.read() as session:
        assert session.execute(select(parent)).all() == []
        assert session.execute(select(child)).all() == []


def test_schema_changes_roll_back_too(database: Database) -> None:
    """The transactional-DDL fix: CREATE TABLE is undone by a rollback."""
    with pytest.raises(RuntimeError):
        with database.transaction() as session:
            session.execute(text("CREATE TABLE half_done (id INTEGER)"))
            raise RuntimeError("migration failed")
    with database.read() as session:
        tables = session.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).scalars().all()
    assert "half_done" not in tables


class NoteBase(DeclarativeBase):
    pass


class Note(NoteBase):
    __tablename__ = "note"
    id: Mapped[int] = mapped_column(primary_key=True)


def test_read_session_refuses_to_save(database: Database) -> None:
    NoteBase.metadata.create_all(database.engine)
    with pytest.raises(ReadOnlySessionError):
        with database.read() as session:
            session.add(Note(id=1))
            session.flush()


# --- locking -----------------------------------------------------------------


def test_write_transaction_takes_the_write_lock_immediately(db_path: Path, database: Database) -> None:
    other = sqlite3.connect(db_path, timeout=0, isolation_level=None)
    try:
        with database.transaction() as session:
            session.execute(select(1))  # first statement -> BEGIN IMMEDIATE
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
        other.execute("BEGIN IMMEDIATE")  # free again after commit
        other.execute("ROLLBACK")
    finally:
        other.close()


def test_readers_are_not_blocked_by_a_writer(database: Database) -> None:
    with database.transaction() as session:
        session.execute(insert(parent).values(id=1, name="uncommitted"))
        # WAL: a reader sees the last committed state and does not wait.
        with database.read() as reader:
            assert reader.execute(select(parent)).all() == []


def test_waiting_writer_succeeds_after_first_commits(database: Database) -> None:
    """busy_timeout: a second writer waits instead of failing immediately."""
    first_has_lock = threading.Event()
    errors: list[BaseException] = []

    def second_writer() -> None:
        try:
            first_has_lock.wait()
            with database.transaction() as session:
                session.execute(insert(parent).values(id=2, name="second"))
        except BaseException as error:  # noqa: BLE001 - reported below
            errors.append(error)

    thread = threading.Thread(target=second_writer)
    thread.start()
    with database.transaction() as session:
        session.execute(insert(parent).values(id=1, name="first"))
        first_has_lock.set()
        thread.join(timeout=0.3)  # second writer is now waiting on the lock
    thread.join(timeout=10)

    assert errors == []
    with database.read() as session:
        assert session.execute(select(parent.c.id).order_by(parent.c.id)).scalars().all() == [1, 2]


def test_sessions_work_from_worker_threads(database: Database) -> None:
    """FastAPI runs sync endpoints in a thread pool."""
    results: list[object] = []
    thread = threading.Thread(target=lambda: results.append(_settings(database)))
    thread.start()
    thread.join(timeout=10)
    assert results == [REQUIRED_SETTINGS]


# --- WAL checkpoint and close -------------------------------------------------


def test_close_checkpoints_wal_and_data_persists(db_path: Path) -> None:
    db = Database(db_path)
    metadata.create_all(db.engine)
    with db.transaction() as session:
        session.execute(insert(parent), [{"id": i, "name": f"n{i}"} for i in range(200)])

    wal = Path(f"{db_path}-wal")
    assert wal.exists() and wal.stat().st_size > 0  # data is still in the WAL
    db.close()
    assert not wal.exists() or wal.stat().st_size == 0  # folded into the main file

    # The main file alone now contains everything.
    raw = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        assert raw.execute("SELECT count(*) FROM parent").fetchone()[0] == 200
    finally:
        raw.close()


def test_checkpoint_reports_result(database: Database) -> None:
    with database.transaction() as session:
        session.execute(insert(parent).values(id=1, name="x"))
    busy, _wal_pages, _done = database.checkpoint()
    assert busy == 0
