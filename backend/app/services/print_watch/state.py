"""What the print watch remembers between runs (V3), in ``app_metadata``.

- ``print_watch.heartbeat``    "running|TIME" while watching (written every
  minute), "stopped|TIME" after a normal stop. At the next start it tells
  how long nothing was watching, and whether PrintFlow was closed or
  stopped without closing (PC switched off, PrintFlow ended).
- ``print_watch.log``          "RECORD|TIME|BASE": the last Windows log entry
  read, when it was written, and PrintFlow's own numbering base (see guard).
- ``print_watch.setup_at``     when the one-time setup was recorded.
- ``print_watch.kept.<hash>``  a printer PrintFlow set to keep printed
  documents (the value is its name): only there does PrintFlow remove kept
  jobs after recording them.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.db import clock
from backend.app.models.app_metadata import AppMetadata

HEARTBEAT_KEY = "print_watch.heartbeat"
LOG_KEY = "print_watch.log"
SETUP_KEY = "print_watch.setup_at"
KEPT_PREFIX = "print_watch.kept."
RUNNING, STOPPED = "running", "stopped"


@dataclass(frozen=True)
class Heartbeat:
    state: str  # running / stopped
    at: datetime


@dataclass(frozen=True)
class LogPosition:
    record_id: int  # Windows' number of the last entry read (0: none yet)
    at: datetime | None  # when Windows wrote it
    base: int  # added to Windows' numbers: they start again at 1 after the log is cleared

    def ours(self, record_id: int) -> int:
        return self.base + record_id


def get(session: Session, key: str) -> str | None:
    row = session.get(AppMetadata, key)
    return row.value if row is not None else None


def put(session: Session, key: str, value: str) -> None:
    now = clock.utc_now()
    session.execute(
        sqlite_insert(AppMetadata)
        .values(key=key, value=value[:255], created_at=now, updated_at=now)
        .on_conflict_do_update(index_elements=["key"], set_={"value": value[:255], "updated_at": now})
    )


def _time(text: str) -> datetime | None:
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    return at if at.tzinfo is not None else None


def heartbeat(session: Session) -> Heartbeat | None:
    state, _, at = (get(session, HEARTBEAT_KEY) or "").partition("|")
    when = _time(at)
    if state not in (RUNNING, STOPPED) or when is None:
        return None
    return Heartbeat(state, when)


def beat(session: Session, state: str, at: datetime) -> None:
    put(session, HEARTBEAT_KEY, f"{state}|{at.isoformat()}")


def log_position(session: Session) -> LogPosition | None:
    parts = (get(session, LOG_KEY) or "").split("|")
    if len(parts) != 3:
        return None
    try:
        record_id, base = int(parts[0]), int(parts[2])
    except ValueError:
        return None
    if record_id < 0 or base < 0:
        return None
    return LogPosition(record_id, _time(parts[1]) if parts[1] else None, base)


def save_log_position(session: Session, position: LogPosition) -> None:
    put(session, LOG_KEY, f"{position.record_id}|{position.at.isoformat() if position.at else ''}|{position.base}")


def setup_at(session: Session) -> datetime | None:
    return _time(get(session, SETUP_KEY) or "")


def _kept_key(printer: str) -> str:
    return KEPT_PREFIX + hashlib.sha256(printer.encode("utf-8")).hexdigest()[:40]


def kept_printers(session: Session) -> set[str]:
    rows = session.scalars(select(AppMetadata.value).where(AppMetadata.key.startswith(KEPT_PREFIX, autoescape=True)))
    return set(rows)


def add_kept_printer(session: Session, printer: str) -> None:
    put(session, _kept_key(printer), printer)
