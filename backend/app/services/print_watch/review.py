"""What the Owner/Admin sees of the print watch (V4).

- **A day's outside prints**: every print made on this PC that did not come
  from PrintFlow, with its file name, pages, colour, paper, printer, Windows
  user, who was signed in to PrintFlow at that moment, and its estimated
  price; the day's totals; and when nothing was watching or the watch was
  interfered with (gaps, the Windows log cleared or off, ...).
- **Explanations**: the Owner/Admin says once what an outside print was
  (the shop's own use, a test page, an order, something else). The
  explanation can never be changed or removed (database triggers); the
  print itself never is.
- **A summary** for the dashboard and the day list: unexplained prints and
  their estimated value, and whether PrintFlow is watching right now.

A print's day is the day it was sent to the printer (the UTC day: Ghana uses
UTC all year, like the reports). Cancelled prints are listed but not
counted. Customer file names are returned to the Owner/Admin only and never
logged.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.models.order import Order
from backend.app.models.print_watch import (
    EVENT_GAP,
    EVENT_KEEP_JOBS_OFF,
    EVENT_SETUP_DONE,
    EVENT_SPOOLER_UNREACHABLE,
    EVENT_WINDOWS_LOG_CLEARED,
    EVENT_WINDOWS_LOG_OFF,
    EXPLANATIONS,
    KIND_OUTSIDE,
    KIND_PRINTFLOW,
    OUTCOME_PRINTED,
    OutsidePrintExplanation,
    PrintWatchEvent,
    WatchedPrint,
)
from backend.app.services import audit, order_numbers
from backend.app.services import orders as order_service
from backend.app.services.print_watch import eventlog, state

REASON_LABELS = {
    "shop_use": "The shop's own use",
    "test_page": "Test or cleaning page",
    "order": "Part of an order",
    "other": "Something else",
}
# Events the Owner/Admin should look at; the others are information.
PROBLEMS = (EVENT_GAP, EVENT_WINDOWS_LOG_OFF, EVENT_WINDOWS_LOG_CLEARED, EVENT_KEEP_JOBS_OFF, EVENT_SPOOLER_UNREACHABLE)
SHOWN_EVENTS = (*PROBLEMS, EVENT_SETUP_DONE)
NOTE_MIN, NOTE_MAX = 3, 500
DAYS_LISTED = 60
# The heartbeat is written every minute: older than this, nothing is watching.
WATCHING_WITHIN = timedelta(minutes=3)


class PrintWatchError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Explanation:
    reason: str
    order_id: uuid.UUID | None
    order_number: str | None
    note: str | None
    by_employee_id: uuid.UUID
    by_name: str
    at: datetime


@dataclass(frozen=True)
class PrintRow:
    row: WatchedPrint
    signed_in_name: str | None
    explanation: Explanation | None

    @property
    def printed_at(self) -> datetime:
        return self.row.submitted_at or self.row.recorded_at

    @property
    def total_pages(self) -> int | None:
        return None if self.row.pages is None else self.row.pages * (self.row.copies or 1)

    @property
    def counts(self) -> bool:
        return self.row.outcome == OUTCOME_PRINTED


@dataclass
class Totals:
    outside: int = 0  # printed (cancelled ones are not counted)
    cancelled: int = 0
    pages: int = 0
    estimate_pesewas: int = 0
    not_priced: int = 0
    explained: int = 0
    unexplained: int = 0
    unexplained_pesewas: int = 0
    printflow: int = 0  # PrintFlow's own prints the watch saw (for comparison)

    def add(self, item: PrintRow) -> None:
        if not item.counts:
            self.cancelled += 1
            return
        self.outside += 1
        self.pages += item.total_pages or 0
        if item.row.estimate_pesewas is None:
            self.not_priced += 1
        else:
            self.estimate_pesewas += item.row.estimate_pesewas
        if item.explanation is None:
            self.unexplained += 1
            self.unexplained_pesewas += item.row.estimate_pesewas or 0
        else:
            self.explained += 1


@dataclass(frozen=True)
class WatchStatus:
    watching: bool
    last_seen_at: datetime | None
    stopped_normally: bool | None  # None: never ran
    set_up_at: datetime | None
    windows_log_on: bool | None  # None: could not be read
    kept_printers: list[str]


@dataclass(frozen=True)
class DayView:
    day: date
    prints: list[PrintRow]
    totals: Totals
    events: list[PrintWatchEvent]


@dataclass(frozen=True)
class DaySummary:
    day: date
    outside: int
    unexplained: int
    unexplained_pesewas: int
    problems: int


@dataclass
class Summary:
    status: WatchStatus
    unexplained: int = 0
    unexplained_pesewas: int = 0
    problems_7_days: int = 0
    days: list[DaySummary] = field(default_factory=list)


@dataclass(frozen=True)
class Warning:
    """The dashboard's line: what needs the Owner/Admin's eye."""

    watching: bool
    set_up: bool
    unexplained: int
    unexplained_pesewas: int
    outside_today: int
    problems_today: int


# --- helpers ------------------------------------------------------------------------------


def _printed_at() -> ColumnElement[datetime]:
    return func.coalesce(WatchedPrint.submitted_at, WatchedPrint.recorded_at)


def _day_of(column: ColumnElement[datetime]) -> ColumnElement[str]:
    return func.substr(column, 1, 10)


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


def _names(session: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return {e.id: e.full_name for e in session.scalars(select(Employee).where(Employee.id.in_(ids)))}


def _rows(session: Session, prints: list[WatchedPrint]) -> list[PrintRow]:
    if not prints:
        return []
    explanations = {
        e.watched_print_id: e
        for e in session.scalars(
            select(OutsidePrintExplanation).where(OutsidePrintExplanation.watched_print_id.in_([p.id for p in prints]))
        )
    }
    order_ids = {e.order_id for e in explanations.values() if e.order_id is not None}
    numbers = (
        dict(session.execute(select(Order.id, Order.order_number).where(Order.id.in_(order_ids))).all()) if order_ids else {}
    )
    names = _names(
        session,
        {p.signed_in_employee_id for p in prints if p.signed_in_employee_id} | {e.employee_id for e in explanations.values()},
    )
    result = []
    for p in prints:
        e = explanations.get(p.id)
        result.append(
            PrintRow(
                row=p,
                signed_in_name=names.get(p.signed_in_employee_id) if p.signed_in_employee_id else None,
                explanation=None
                if e is None
                else Explanation(
                    reason=e.reason,
                    order_id=e.order_id,
                    order_number=numbers.get(e.order_id) if e.order_id else None,
                    note=e.note,
                    by_employee_id=e.employee_id,
                    by_name=names.get(e.employee_id, ""),
                    at=e.explained_at,
                ),
            )
        )
    return result


def _unexplained(session: Session) -> tuple[int, int]:
    count, value = session.execute(
        select(func.count(WatchedPrint.id), func.coalesce(func.sum(WatchedPrint.estimate_pesewas), 0))
        .outerjoin(OutsidePrintExplanation, OutsidePrintExplanation.watched_print_id == WatchedPrint.id)
        .where(
            WatchedPrint.kind == KIND_OUTSIDE,
            WatchedPrint.outcome == OUTCOME_PRINTED,
            OutsidePrintExplanation.id.is_(None),
        )
    ).one()
    return int(count), int(value)


def _problems_since(session: Session, since: datetime) -> int:
    return int(
        session.scalar(
            select(func.count(PrintWatchEvent.id)).where(PrintWatchEvent.kind.in_(PROBLEMS), PrintWatchEvent.at >= since)
        )
        or 0
    )


def _windows_log_on() -> bool | None:
    try:
        log_state = eventlog.WindowsLog().state()
    except Exception:  # noqa: BLE001 - only a status line
        return None
    return None if log_state is None else log_state.enabled


def watch_status(session: Session, now: datetime, *, windows_log_on: Callable[[], bool | None] = _windows_log_on) -> WatchStatus:
    beat = state.heartbeat(session)
    watching = beat is not None and beat.state == state.RUNNING and now - beat.at <= WATCHING_WITHIN
    return WatchStatus(
        watching=watching,
        last_seen_at=beat.at if beat is not None else None,
        stopped_normally=None if beat is None else beat.state == state.STOPPED,
        set_up_at=state.setup_at(session),
        windows_log_on=windows_log_on(),
        kept_printers=sorted(state.kept_printers(session)),
    )


# --- what the routes call -------------------------------------------------------------


def status(
    database: Database,
    actor: AuthContext,
    *,
    now: datetime | None = None,
    windows_log_on: Callable[[], bool | None] = _windows_log_on,
) -> WatchStatus:
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.PRINT_WATCH_VIEW)
        return watch_status(session, now or clock.utc_now(), windows_log_on=windows_log_on)


def summary(
    database: Database,
    actor: AuthContext,
    *,
    now: datetime | None = None,
    windows_log_on: Callable[[], bool | None] = _windows_log_on,
) -> Summary:
    current = now or clock.utc_now()
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.PRINT_WATCH_VIEW)
        result = Summary(status=watch_status(session, current, windows_log_on=windows_log_on))
        result.unexplained, result.unexplained_pesewas = _unexplained(session)
        result.problems_7_days = _problems_since(session, current - timedelta(days=7))
        first_day = current.astimezone(UTC).date() - timedelta(days=DAYS_LISTED - 1)
        start, _ = _day_bounds(first_day)
        days: dict[str, list[int]] = {}
        for day, outcome, estimate, explained in session.execute(
            select(
                _day_of(_printed_at()),
                WatchedPrint.outcome,
                WatchedPrint.estimate_pesewas,
                OutsidePrintExplanation.id.is_not(None),
            )
            .outerjoin(OutsidePrintExplanation, OutsidePrintExplanation.watched_print_id == WatchedPrint.id)
            .where(WatchedPrint.kind == KIND_OUTSIDE, _printed_at() >= start)
        ):
            if outcome != OUTCOME_PRINTED:
                continue
            counts = days.setdefault(day, [0, 0, 0, 0])
            counts[0] += 1
            if not explained:
                counts[1] += 1
                counts[2] += estimate or 0
        for day, problems in session.execute(
            select(_day_of(PrintWatchEvent.at), func.count(PrintWatchEvent.id))
            .where(PrintWatchEvent.kind.in_(PROBLEMS), PrintWatchEvent.at >= start)
            .group_by(_day_of(PrintWatchEvent.at))
        ):
            days.setdefault(day, [0, 0, 0, 0])[3] = int(problems)
        result.days = [
            DaySummary(date.fromisoformat(day), *counts) for day, counts in sorted(days.items(), reverse=True)
        ]
        return result


def day_view(database: Database, actor: AuthContext, *, day: date) -> DayView:
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.PRINT_WATCH_VIEW)
        start, end = _day_bounds(day)
        on_day = (_printed_at() >= start, _printed_at() < end)
        prints = list(
            session.scalars(
                select(WatchedPrint)
                .where(WatchedPrint.kind == KIND_OUTSIDE, *on_day)
                .order_by(_printed_at(), WatchedPrint.id)
            )
        )
        rows = _rows(session, prints)
        totals = Totals()
        for item in rows:
            totals.add(item)
        totals.printflow = int(
            session.scalar(
                select(func.count(WatchedPrint.id)).where(
                    WatchedPrint.kind == KIND_PRINTFLOW, WatchedPrint.outcome == OUTCOME_PRINTED, *on_day
                )
            )
            or 0
        )
        events = list(
            session.scalars(
                select(PrintWatchEvent)
                .where(PrintWatchEvent.kind.in_(SHOWN_EVENTS), PrintWatchEvent.at >= start, PrintWatchEvent.at < end)
                .order_by(PrintWatchEvent.at, PrintWatchEvent.id)
            )
        )
        return DayView(day=day, prints=rows, totals=totals, events=events)


def _clean_note(raw: str | None) -> str | None:
    text = " ".join((raw or "").split())
    if not text:
        return None
    if not NOTE_MIN <= len(text) <= NOTE_MAX:
        raise PrintWatchError("invalid_note", f"The note must be {NOTE_MIN}-{NOTE_MAX} characters.")
    return text


def explain(
    database: Database,
    actor: AuthContext,
    print_id: uuid.UUID,
    *,
    reason: str,
    order_number: str | None = None,
    note: str | None = None,
) -> PrintRow:
    if reason not in EXPLANATIONS:
        raise PrintWatchError("invalid_reason", "Choose what this print was.")
    clean_note = _clean_note(note)
    if reason == "other" and clean_note is None:
        raise PrintWatchError("note_required", "Say in the note what this print was.")
    number = " ".join((order_number or "").split()).upper()
    if reason != "order" and number:
        raise PrintWatchError("order_not_expected", "An order number goes only with “Part of an order”.")
    with database.transaction() as session:
        acting, _ = order_service._fresh_actor(session, actor, Permission.PRINT_WATCH_EXPLAIN)
        printed = session.get(WatchedPrint, print_id)
        if printed is None:
            raise PrintWatchError("not_found", "Print not found.", 404)
        if printed.kind != KIND_OUTSIDE:
            raise PrintWatchError("not_outside", "This print was made from PrintFlow; it needs no explanation.", 409)
        if session.scalar(select(OutsidePrintExplanation.id).where(OutsidePrintExplanation.watched_print_id == print_id)):
            raise PrintWatchError("already_explained", "This print has already been explained.", 409)
        order_id = None
        if reason == "order":
            if not order_numbers.FULL_NUMBER_PATTERN.fullmatch(number):
                raise PrintWatchError("invalid_order_number", "Type the full order number, as on the receipt.")
            order_id = session.scalar(select(Order.id).where(Order.order_number == number, Order.deleted_at.is_(None)))
            if order_id is None:
                raise PrintWatchError("order_not_found", "No order has that number.", 404)
        explanation = OutsidePrintExplanation(
            watched_print_id=print_id,
            explained_at=clock.utc_now(),
            employee_id=acting.id,
            reason=reason,
            order_id=order_id,
            note=clean_note,
        )
        session.add(explanation)
        try:
            session.flush()
        except IntegrityError:
            raise PrintWatchError("already_explained", "This print has already been explained.", 409) from None
        audit.record(
            session,
            action="print_watch.explained",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="watched_print",
            target_id=print_id,
            details={
                "reason": reason,
                "order_number": number or None,
                "with_note": clean_note is not None,
                "estimate_pesewas": printed.estimate_pesewas,
            },
        )
        (row,) = _rows(session, [printed])
        return row


# --- for the dashboard and the staff report ------------------------------------------


def warning(session: Session, now: datetime) -> Warning:
    start, end = _day_bounds(now.astimezone(UTC).date())
    unexplained, value = _unexplained(session)
    beat = state.heartbeat(session)
    return Warning(
        watching=beat is not None and beat.state == state.RUNNING and now - beat.at <= WATCHING_WITHIN,
        set_up=state.setup_at(session) is not None,
        unexplained=unexplained,
        unexplained_pesewas=value,
        outside_today=int(
            session.scalar(
                select(func.count(WatchedPrint.id)).where(
                    WatchedPrint.kind == KIND_OUTSIDE,
                    WatchedPrint.outcome == OUTCOME_PRINTED,
                    _printed_at() >= start,
                    _printed_at() < end,
                )
            )
            or 0
        ),
        problems_today=_problems_since(session, start),
    )


def outside_between(session: Session, date_from: date, date_to: date) -> list[PrintRow]:
    """Printed outside prints in the period (the staff report)."""
    start, _ = _day_bounds(date_from)
    _, end = _day_bounds(date_to)
    prints = list(
        session.scalars(
            select(WatchedPrint)
            .where(
                WatchedPrint.kind == KIND_OUTSIDE,
                WatchedPrint.outcome == OUTCOME_PRINTED,
                _printed_at() >= start,
                _printed_at() < end,
            )
            .order_by(_printed_at(), WatchedPrint.id)
        )
    )
    return _rows(session, prints)
