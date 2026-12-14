"""Sessions and transactions.

``Database`` is the one object the rest of the backend uses to reach SQLite::

    with database.transaction() as session:   # all-or-nothing write
        session.add(customer)
        session.add(order)
    # committed here; if anything above raised, nothing was saved

    with database.read() as session:          # read-only
        rows = session.scalars(select(Customer)).all()

Why explicit blocks inside route handlers, rather than a dependency that
commits after the handler returns: with FastAPI, cleanup code in a ``yield``
dependency can run after the response has been sent. A failed commit there
would tell the user "saved" when nothing was saved. Committing inside the
handler means the response is only built after the commit has succeeded.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import BEGIN_MODE_OPTION, create_db_engine

logger = logging.getLogger(__name__)


class ReadOnlySessionError(RuntimeError):
    """A change was made inside ``Database.read()``."""


def _refuse_flush(session: Session, _flush_context: Any, _instances: Any) -> None:
    raise ReadOnlySessionError(
        "Database.read() sessions cannot save changes; use Database.transaction()"
    )


class Database:
    def __init__(self, database_path: Path) -> None:
        self.path = database_path
        self.engine = create_db_engine(database_path)

        # expire_on_commit=False: objects stay readable after the transaction
        # ends, so a handler can build its response from them.
        self._read_sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        event.listen(self._read_sessions, "before_flush", _refuse_flush)

        # Write transactions use BEGIN IMMEDIATE: they take SQLite's write lock
        # at the start. With the default (DEFERRED), two requests that each
        # read and then write could collide, and the second would fail with
        # "database is locked" instead of waiting its turn.
        writer_engine = self.engine.execution_options(**{BEGIN_MODE_OPTION: "IMMEDIATE"})
        self._write_sessions = sessionmaker(bind=writer_engine, expire_on_commit=False)

    @contextmanager
    def read(self) -> Iterator[Session]:
        """A session for reading. Trying to save changes raises an error."""
        with self._read_sessions() as session:
            yield session

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """A session whose changes are committed together, or not at all."""
        with self._write_sessions() as session, session.begin():
            yield session

    def checkpoint(self) -> tuple[int, int, int]:
        """Copy everything in the -wal file into the main database file.

        Returns SQLite's (busy, wal_pages, checkpointed_pages). ``busy == 1``
        means another connection was still reading and the WAL could not be
        fully emptied; that is safe, just incomplete.
        """
        raw = self.engine.raw_connection()
        try:
            # The raw connection has no transaction open (isolation_level is
            # None), which TRUNCATE needs in order to empty the WAL file.
            row = raw.driver_connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        finally:
            raw.close()
        return (int(row[0]), int(row[1]), int(row[2]))

    def close(self) -> None:
        """Checkpoint the WAL and close every connection (graceful shutdown)."""
        try:
            busy, wal_pages, done = self.checkpoint()
            if busy:
                logger.warning("WAL checkpoint incomplete at shutdown (%d of %d pages)", done, wal_pages)
        except Exception:
            # Never block shutdown on this: committed data in the WAL is safe
            # and SQLite recovers it on the next open.
            logger.exception("WAL checkpoint failed at shutdown")
        finally:
            self.engine.dispose()
