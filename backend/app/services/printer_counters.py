"""Printer page-counter readings (T4): catch prints made outside PrintFlow.

Staff read the page counter the printer shows (on its screen or its status
page) and type it in, for example when the shop opens and closes. The owner
then sees, for each printer, how much the counter went up between two
readings next to the pages PrintFlow sent to that printer in the same time.
A counter that went up much more than PrintFlow sent means pages were
printed some other way (copies, prints straight from Windows...).

Printers count differently (some count sides, some sheets, some a copy as
a page), so the comparison is shown to the owner, never judged
automatically.

Readings are never changed or deleted (database triggers). A reading lower
than the last one of that printer (a counter reset, a new printer with the
same name) needs a note saying why.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.models.print_attempt import PrintAttempt
from backend.app.models.printer_counter import PrinterCounterReading
from backend.app.services import audit
from backend.app.services import orders as order_service

READING_MAX = 999_999_999_999
NAME_MAX = 200
NOTE_MIN = 3
NOTE_MAX = 500
# Jobs that left PrintFlow for the printer and were not called off.
NOT_PRINTED = ("cancelled", "failed")


class CounterError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class ReadingView:
    reading: PrinterCounterReading
    employee_name: str
    # Compared with this printer's reading before it (None for the first one).
    previous_reading: int | None
    counter_went_up: int | None
    pages_sent: int | None  # pages x copies PrintFlow sent in between

    @property
    def unexplained(self) -> int | None:
        if self.counter_went_up is None or self.pages_sent is None:
            return None
        return self.counter_went_up - self.pages_sent


def _clean_name(raw: object) -> str:
    text = " ".join(str(raw or "").split()) if isinstance(raw, str) else ""
    if not 1 <= len(text) <= NAME_MAX:
        raise CounterError("invalid_printer_name", f"Choose the printer (1-{NAME_MAX} characters).")
    return text


def _clean_note(raw: str | None) -> str | None:
    text = " ".join((raw or "").split())
    if not text:
        return None
    if not NOTE_MIN <= len(text) <= NOTE_MAX:
        raise CounterError("invalid_note", f"The note must be {NOTE_MIN}-{NOTE_MAX} characters.")
    return text


def _last_of(session: Session, printer_name: str, before: datetime | None = None) -> PrinterCounterReading | None:
    query = select(PrinterCounterReading).where(PrinterCounterReading.printer_name == printer_name)
    if before is not None:
        query = query.where(PrinterCounterReading.taken_at < before)
    return session.scalar(
        query.order_by(PrinterCounterReading.taken_at.desc(), PrinterCounterReading.id.desc()).limit(1)
    )


def pages_sent(session: Session, printer_name: str, after: datetime, until: datetime) -> int:
    """Pages x copies PrintFlow sent to this printer in (after, until]."""
    total = session.scalar(
        select(func.coalesce(func.sum(func.coalesce(PrintAttempt.pages, 0) * func.coalesce(PrintAttempt.copies, 1)), 0)).where(
            PrintAttempt.printer_name == printer_name,
            PrintAttempt.submitted_at.is_not(None),
            PrintAttempt.submitted_at > after,
            PrintAttempt.submitted_at <= until,
            PrintAttempt.outcome.not_in(NOT_PRINTED),
        )
    )
    return int(total or 0)


def _view(session: Session, reading: PrinterCounterReading, names: dict[uuid.UUID, str]) -> ReadingView:
    before = _last_of(session, reading.printer_name, reading.taken_at)
    if before is None:
        return ReadingView(reading, names.get(reading.employee_id, ""), None, None, None)
    return ReadingView(
        reading=reading,
        employee_name=names.get(reading.employee_id, ""),
        previous_reading=before.reading,
        counter_went_up=reading.reading - before.reading,
        pages_sent=pages_sent(session, reading.printer_name, before.taken_at, reading.taken_at),
    )


def _names(session: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return {e.id: e.full_name for e in session.scalars(select(Employee).where(Employee.id.in_(ids)))}


def record_reading(
    database: Database, actor: AuthContext, *, printer_name: object, reading: object, note: str | None = None
) -> ReadingView:
    name = _clean_name(printer_name)
    if isinstance(reading, bool) or not isinstance(reading, int) or not 0 <= reading <= READING_MAX:
        raise CounterError("invalid_reading", "Type the counter as a whole number, as the printer shows it.")
    clean_note = _clean_note(note)
    with database.transaction() as session:
        acting, _permissions = order_service._fresh_actor(session, actor, Permission.PRINTING_RUN)
        last = _last_of(session, name)
        if last is not None and reading < last.reading and clean_note is None:
            raise CounterError(
                "reading_went_down",
                f"The last reading of this printer was {last.reading}. If the counter was reset or the "
                "printer replaced, say so in the note.",
                409,
            )
        row = PrinterCounterReading(printer_name=name, reading=reading, taken_at=clock.utc_now(), employee_id=acting.id, note=clean_note)
        session.add(row)
        session.flush()
        view = _view(session, row, {acting.id: acting.full_name})
        audit.record(
            session,
            action="printer_counter.recorded",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="printer_counter_reading",
            target_id=row.id,
            details={
                "reading": reading,
                "counter_went_up": view.counter_went_up,
                "pages_sent": view.pages_sent,
                "with_note": clean_note is not None,
            },
        )
        return view


def list_readings(
    database: Database, actor: AuthContext, *, printer_name: str | None = None, limit: int = 100
) -> list[ReadingView]:
    """Owner/Admin: readings newest first, each compared with the one before it."""
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.REPORTS_VIEW)
        query = select(PrinterCounterReading)
        if printer_name:
            query = query.where(PrinterCounterReading.printer_name == " ".join(printer_name.split()))
        rows = list(
            session.scalars(
                query.order_by(PrinterCounterReading.taken_at.desc(), PrinterCounterReading.id.desc()).limit(
                    max(1, min(limit, 500))
                )
            )
        )
        names = _names(session, {row.employee_id for row in rows})
        return [_view(session, row, names) for row in rows]


def last_readings(database: Database, actor: AuthContext) -> list[ReadingView]:
    """The latest reading of every printer (for the reading form: what was it last time)."""
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.PRINTING_RUN)
        printers = session.scalars(select(PrinterCounterReading.printer_name).distinct()).all()
        latest = [row for row in (_last_of(session, name) for name in sorted(printers)) if row is not None]
        names = _names(session, {row.employee_id for row in latest})
        return [ReadingView(row, names.get(row.employee_id, ""), None, None, None) for row in latest]
