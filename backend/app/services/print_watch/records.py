"""Recording what the print watch saw (V1).

``record`` turns one finished print job into a ``watched_prints`` row:

- PrintFlow's own print: the job is named ``PrintFlow-<print attempt id>``
  (src-tauri printing), the attempt exists, was made shortly before on the
  same printer, and was not matched to another job before. Anything else is
  an outside print, even if it is named like one of PrintFlow's.
- The estimated price uses the published price list in use, with the same
  rules as an order line: the first printing service (in the catalogue's
  order) that has a standard paper stock and the job's paper size prices it.
  Colour pages found on the pages themselves (V2) are priced as some pages
  in colour (K1). A print whose colour is not known is priced as colour
  (owner's decision: nothing is under-counted).
- Whoever was last active in PrintFlow (an open session) is recorded as
  signed in at that moment.

File names are customer data: they are stored for the Owner/Admin and never
written to the logs.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee_session import EmployeeSession
from backend.app.models.print_attempt import PrintAttempt
from backend.app.models.print_watch import (
    KIND_OUTSIDE,
    KIND_PRINTFLOW,
    OUTCOME_CANCELLED,
    OUTCOME_PRINTED,
    SOURCE_WATCH,
    PrintWatchEvent,
    WatchedPrint,
)
from backend.app.models.service import COLOUR, PAPER_SIZE, PAPER_STOCK, PRINTING, Service
from backend.app.services import order_pricing, page_sets
from backend.app.services.pricing import engine
from backend.app.services.pricing.common import NotFoundError, PricingRuleError, load_service

PRINTFLOW_JOB = re.compile(r"PrintFlow-([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")
# A PrintFlow print reaches the queue seconds after its attempt is made; a
# day allows for a print held in a paused queue.
MATCH_WINDOW = timedelta(days=1)
SIZE_TOLERANCE_MM = 3
A4 = (210, 297)
# Standard paper choices are known by their key (their size is not stored).
KEY_SIZES = {
    "a2": (420, 594),
    "a3": (297, 420),
    "a4": A4,
    "a5": (148, 210),
    "a6": (105, 148),
    "letter": (216, 279),
    "legal": (216, 356),
    "b4": (250, 353),
    "b5": (182, 257),
}


@dataclass(frozen=True)
class SeenJob:
    printer_name: str
    job_id: int
    document: str | None
    user: str | None
    machine: str | None
    submitted_at: datetime | None
    pages: int | None
    copies: int | None
    sides: str | None
    paper: str | None
    width_mm: int | None
    height_mm: int | None
    colour: str  # black_white / colour / mixed / unknown
    colour_source: str  # settings / driver / pages / none
    colour_page_numbers: tuple[int, ...] | None = None  # for "mixed"
    cancelled: bool = False
    source: str = SOURCE_WATCH
    windows_log_record: int | None = None


@dataclass(frozen=True)
class Estimate:
    pesewas: int | None
    note: str | None = None
    service_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None


@dataclass
class _Candidate:
    service: Service
    size_key: str
    stock_key: str
    colour_keys: set[str] = field(default_factory=set)


def _cut(text: str | None, limit: int) -> str | None:
    return text[:limit] if text else None


def printflow_attempt(session: Session, job: SeenJob) -> uuid.UUID | None:
    """The print attempt this job is, or None: an outside print."""
    match = PRINTFLOW_JOB.fullmatch(job.document or "")
    if match is None:
        return None
    attempt = session.get(PrintAttempt, uuid.UUID(match.group(1)))
    if attempt is None:
        return None
    if attempt.printer_name is not None and attempt.printer_name != job.printer_name:
        return None
    seen = job.submitted_at or clock.utc_now()
    if not (seen - MATCH_WINDOW <= attempt.created_at <= seen + timedelta(minutes=5)):
        return None
    taken = session.scalar(select(WatchedPrint.id).where(WatchedPrint.print_attempt_id == attempt.id))
    return None if taken is not None else attempt.id


def signed_in_employee(session: Session, at: datetime) -> uuid.UUID | None:
    return session.scalar(
        select(EmployeeSession.employee_id)
        .where(
            EmployeeSession.revoked_at.is_(None),
            EmployeeSession.expires_at > at,
            EmployeeSession.created_at <= at,
        )
        .order_by(EmployeeSession.last_seen_at.desc())
        .limit(1)
    )


def _fits(choice_mm: tuple[int | None, int | None], paper_mm: tuple[int, int]) -> bool:
    width, height = choice_mm
    if width is None or height is None:
        return False
    a, b = sorted((width, height))
    c, d = sorted(paper_mm)
    return abs(a - c) <= SIZE_TOLERANCE_MM and abs(b - d) <= SIZE_TOLERANCE_MM


def _candidates(session: Session, paper_mm: tuple[int, int]) -> list[_Candidate]:
    services = session.scalars(
        select(Service)
        .where(Service.pricing_method == PRINTING, Service.archived_at.is_(None))
        .order_by(Service.sort_order, Service.name)
    )
    found = []
    for service in services:
        try:
            rows = load_service(session, service.id)
        except NotFoundError:
            continue
        options = {entry.option.key: entry for entry in rows.options if not entry.option.is_archived}
        sizes, stocks, colours = options.get(PAPER_SIZE), options.get(PAPER_STOCK), options.get(COLOUR)
        size = next(
            (
                c
                for c in (sizes.choices if sizes else [])
                if not c.is_archived
                and not c.is_custom_size
                and _fits((c.width_mm, c.height_mm) if c.width_mm else KEY_SIZES.get(c.key, (None, None)), paper_mm)
            ),
            None,
        )
        stock = next((c for c in (stocks.choices if stocks else []) if not c.is_archived and c.is_standard), None)
        if size is None or stock is None or colours is None:
            continue
        found.append(
            _Candidate(service, size.key, stock.key, {c.key for c in colours.choices if not c.is_archived})
        )
    return found


def estimate(session: Session, job: SeenJob) -> Estimate:
    if not job.pages:
        return Estimate(None, "The number of pages is not known.")
    try:
        version = order_pricing.current_version(session)
    except NotFoundError:
        return Estimate(None, "No price list is published.")
    notes = []
    if job.width_mm and job.height_mm:
        paper_mm = (job.width_mm, job.height_mm)
    else:
        paper_mm = A4
        notes.append("paper size not known: priced as A4")
    colour_pages = None
    if job.colour == "mixed" and job.colour_page_numbers:
        colour_key = engine.COLOUR_CHOICE
        colour_pages = page_sets.canonical(job.colour_page_numbers)
    elif job.colour == "black_white":
        colour_key = engine.BLACK_WHITE_CHOICE
    else:
        colour_key = engine.COLOUR_CHOICE
        if job.colour == "unknown":
            notes.append("colour not known: priced as colour")
    for candidate in _candidates(session, paper_mm):
        if colour_key not in candidate.colour_keys:
            continue
        inputs = order_pricing.LinePricingInput(
            service_id=candidate.service.id,
            selections={PAPER_SIZE: candidate.size_key, COLOUR: colour_key, PAPER_STOCK: candidate.stock_key},
            pages=job.pages,
            sides=job.sides or "single",
            colour_pages=colour_pages,
        )
        for attempt in (inputs, None):
            if attempt is None:
                if colour_pages is None:
                    break
                # The service does not offer some pages in colour: price it all in colour.
                attempt = order_pricing.LinePricingInput(
                    service_id=inputs.service_id, selections=inputs.selections, pages=inputs.pages, sides=inputs.sides
                )
            try:
                priced = order_pricing.price_line(session, attempt, job.copies or 1, version=version, correction=False)
            except (engine.NotOfferedError, engine.PricingInputError, PricingRuleError):
                continue
            return Estimate(priced.subtotal_pesewas, "; ".join(notes) or None, candidate.service.id, version.id)
    return Estimate(None, "There is no price for this paper and colour.")


# A Windows log entry is the same print as a watched job with its printer and
# job number, sent at most this long before the entry was written.
LOG_MATCH_WINDOW = timedelta(days=7)


def seen_before(session: Session, printer: str, job_id: int, printed_at: datetime) -> bool:
    """Was the print Windows logged at ``printed_at`` already recorded?"""
    return (
        session.scalar(
            select(WatchedPrint.id)
            .where(
                WatchedPrint.printer_name == printer[:200],
                WatchedPrint.job_id == job_id,
                WatchedPrint.submitted_at.is_not(None),
                WatchedPrint.submitted_at >= printed_at - LOG_MATCH_WINDOW,
                WatchedPrint.submitted_at <= printed_at + timedelta(minutes=1),
            )
            .limit(1)
        )
        is not None
    )


def record(database: Database, job: SeenJob) -> uuid.UUID | None:
    """Write one finished job. Returns the row id, or None if it was recorded
    before: the same Windows log entry, or (V3) a kept job seen again after
    PrintFlow restarted. A second job named after an attempt already matched
    is recorded as an outside print."""
    now = clock.utc_now()
    with database.transaction() as session:
        if job.windows_log_record is not None and session.scalar(
            select(WatchedPrint.id).where(WatchedPrint.windows_log_record == job.windows_log_record)
        ):
            return None
        if job.source == SOURCE_WATCH and job.submitted_at is not None and session.scalar(
            select(WatchedPrint.id).where(
                WatchedPrint.printer_name == job.printer_name[:200],
                WatchedPrint.job_id == max(job.job_id, 0),
                WatchedPrint.submitted_at == job.submitted_at,
            )
        ):
            return None
        attempt_id = printflow_attempt(session, job)
        kind = KIND_PRINTFLOW if attempt_id is not None else KIND_OUTSIDE
        priced = estimate(session, job) if kind == KIND_OUTSIDE and not job.cancelled else Estimate(None)
        pages = job.pages
        colour_pages = len(job.colour_page_numbers) if job.colour == "mixed" and job.colour_page_numbers else None
        if colour_pages is not None and pages is not None and colour_pages > pages:
            colour_pages = None
        row = WatchedPrint(
            recorded_at=now,
            source=job.source,
            kind=kind,
            print_attempt_id=attempt_id,
            outcome=OUTCOME_CANCELLED if job.cancelled else OUTCOME_PRINTED,
            printer_name=job.printer_name[:200],
            job_id=max(job.job_id, 0),
            submitted_at=job.submitted_at,
            windows_user=_cut(job.user, 200),
            machine=_cut(job.machine, 200),
            document_name=_cut(job.document, 255),
            pages=pages,
            copies=job.copies,
            sides=job.sides,
            paper=_cut(job.paper, 60),
            width_mm=job.width_mm if job.width_mm and job.height_mm else None,
            height_mm=job.height_mm if job.width_mm and job.height_mm else None,
            colour=job.colour,
            colour_pages=colour_pages,
            colour_source=job.colour_source,
            signed_in_employee_id=signed_in_employee(session, job.submitted_at or now),
            estimate_pesewas=priced.pesewas,
            estimate_note=_cut(priced.note, 200),
            service_id=priced.service_id,
            price_list_version_id=priced.version_id,
            windows_log_record=job.windows_log_record,
        )
        session.add(row)
        session.flush()
        return row.id


def event(
    session: Session,
    kind: str,
    *,
    printer_name: str | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    detail: str | None = None,
) -> None:
    session.add(
        PrintWatchEvent(
            at=clock.utc_now(),
            kind=kind,
            printer_name=_cut(printer_name, 200),
            started_at=started_at,
            ended_at=ended_at,
            detail=_cut(detail, 200),
        )
    )


def add_event(
    database: Database,
    kind: str,
    *,
    printer_name: str | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    detail: str | None = None,
) -> None:
    with database.transaction() as session:
        event(session, kind, printer_name=printer_name, started_at=started_at, ended_at=ended_at, detail=detail)
