"""V1: the print watch records every print on this PC's queues.

Most tests feed the watcher a pretend print queue (exact control over what
Windows "shows"); one prints a real job through Windows to "Microsoft Print
to PDF" and checks what the watch recorded from the real queue.
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError

from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.print_watch import OutsidePrintExplanation, PrintWatchEvent, WatchedPrint
from backend.app.services.print_watch import devmode, records, spooler
from backend.app.services.print_watch.common import PageColours
from backend.app.services.print_watch.watcher import PrintWatcher, colour_of, is_virtual
from backend.tests.order_helpers import Staff, staff  # noqa: F401
from backend.tests.portal_helpers import portal_printing
from backend.tests.print_watch_helpers import DM_COPIES, PDF_PRINTER, devmode as make_devmode, gdi_print
from backend.tests.pricing_helpers import ok
from backend.tests.test_print_jobs import JOBS, attempt_body, order, prepared_pdf  # noqa: F401

PRINTER = "Office Laser"
SUBMITTED = datetime(2026, 12, 25, 9, 30, tzinfo=UTC)


def info(name: str = PRINTER, port: str = "USB001", driver: str = "HP LaserJet") -> spooler.PrinterInfo:
    return spooler.PrinterInfo(name=name, port=port, driver=driver, datatype="RAW", attributes=0, shared=False)


def job(
    job_id: int = 7,
    *,
    document: str | None = "Ama CV.docx",
    status: int = spooler.JOB_STATUS_PRINTING,
    pages: int = 3,
    printed: int = 0,
    settings: bytes | None = None,
    printer: str = PRINTER,
    submitted: datetime | None = SUBMITTED,
) -> spooler.JobInfo:
    return spooler.JobInfo(
        printer_name=printer,
        job_id=job_id,
        document=document,
        user="shop",
        machine=r"\\SHOP-PC",
        datatype="RAW",
        status=status,
        total_pages=pages,
        pages_printed=printed,
        size_bytes=1000,
        submitted_at=submitted,
        devmode=make_devmode() if settings is None else settings,
    )


class Queue:
    """A pretend Windows print queue: tests set what is in it."""

    def __init__(self, printers: list[spooler.PrinterInfo] | None = None) -> None:
        self.printers = printers if printers is not None else [info()]
        self.jobs: dict[str, list[spooler.JobInfo]] = {}

    def watcher(self, database: Database, seen: PageColours | None = None, driver: str | None = None) -> PrintWatcher:
        return PrintWatcher(
            database,
            list_printers=lambda: self.printers,
            list_jobs=lambda name: list(self.jobs.get(name, [])),
            form_size=lambda printer, form: {"A4": (210, 297), "A3": (297, 420)}.get(form),
            read_pages=lambda printer, job_id: seen,
            ask_driver=lambda printer, settings: driver,
        )


def check(watcher: PrintWatcher) -> None:
    """One round, then wait for the helper thread (pages, driver) to answer."""
    watcher.check_once()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(
        f.finished_at is not None and not f.recorded for f in watcher._followed.values()
    ):
        time.sleep(0.01)
        watcher.check_once()


def rows(database: Database) -> list[WatchedPrint]:
    with database.read() as session:
        return list(session.scalars(select(WatchedPrint).order_by(WatchedPrint.recorded_at)))


# --- reading a job's print settings -------------------------------------------------------


def test_print_settings_are_read_only_when_the_job_says_them() -> None:
    settings = devmode.parse(make_devmode(copies=3, colour=2, duplex=2, form="A3", paper=8, driver_extra=b"driver"))
    assert (settings.copies, settings.colour, settings.sides, settings.form_name, settings.paper_code) == (3, "colour", "double", "A3", 8)
    assert settings.driver_data == b"driver"
    assert devmode.paper_of(settings) == ("A3", 297, 420)
    assert devmode.paper_of(settings, (297, 420)) == ("A3", 297, 420)

    silent = devmode.parse(make_devmode(fields=DM_COPIES, colour=2, duplex=2, copies=2))
    assert (silent.copies, silent.colour, silent.sides, silent.form_name, silent.paper_code) == (2, None, None, None, None)
    assert devmode.parse(make_devmode(colour=1)).colour == "black_white"
    assert devmode.parse(None) == devmode.parse(b"short") == devmode.JobSettings()


def test_colour_comes_from_the_settings_the_driver_or_the_pages() -> None:
    colour = devmode.parse(make_devmode(colour=2))
    black = devmode.parse(make_devmode(colour=1))
    unsaid = devmode.parse(make_devmode(fields=DM_COPIES))
    # Set to black and white: black and white, whatever the pages hold.
    assert colour_of(black, PageColours(3, (2,)), None) == ("black_white", "settings", None)
    # Set to colour: the pages decide.
    assert colour_of(colour, PageColours(3, ()), None) == ("black_white", "pages", None)
    assert colour_of(colour, PageColours(3, (1, 2, 3)), None) == ("colour", "pages", None)
    assert colour_of(colour, PageColours(3, (2,)), None) == ("mixed", "pages", (2,))
    assert colour_of(colour, None, None) == ("colour", "settings", None)
    # Not in the settings: the driver's own settings, else not known.
    assert colour_of(unsaid, None, "black_white") == ("black_white", "driver", None)
    assert colour_of(unsaid, None, None) == ("unknown", "none", None)


def test_virtual_printers_are_not_watched() -> None:
    assert is_virtual(info("Microsoft Print to PDF", "PORTPROMPT:", "Microsoft Print To PDF"))
    assert is_virtual(info("OneNote (Desktop)", "nul:", "Send to Microsoft OneNote 16 Driver"))
    assert is_virtual(info("Fax", "SHRFAX:", "Microsoft Shared Fax Driver"))
    assert is_virtual(info("Laser to file", "FILE:", "HP LaserJet"))
    assert not is_virtual(info())
    assert not is_virtual(info("Office Laser", "IP_192.168.1.30", "HP LaserJet"))


# --- recording outside prints -------------------------------------------------------------


def test_an_outside_print_is_recorded_with_its_details_and_price(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    portal_printing(client, staff.owner)  # A4: GHS 0.50 a side black and white, GHS 2.00 colour
    # Sent now: after the staff signed in (a fixed time would fall before it).
    sent = clock.utc_now().replace(microsecond=0)
    queue = Queue([info(), info("Microsoft Print to PDF", "PORTPROMPT:", "Microsoft Print To PDF")])
    watcher = queue.watcher(database)
    # Windows counts the pages while the job is spooled; the most seen is kept.
    queue.jobs[PRINTER] = [job(pages=1, status=spooler.JOB_STATUS_SPOOLING, settings=make_devmode(copies=2, colour=1), submitted=sent)]
    queue.jobs["Microsoft Print to PDF"] = [job(9, printer="Microsoft Print to PDF")]
    check(watcher)
    queue.jobs[PRINTER] = [job(pages=3, settings=make_devmode(copies=2, colour=1), submitted=sent)]
    check(watcher)
    assert rows(database) == []  # still printing
    queue.jobs[PRINTER] = []
    check(watcher)

    [row] = rows(database)  # the PDF printer is left out
    assert (row.kind, row.source, row.outcome, row.print_attempt_id) == ("outside", "watch", "printed", None)
    assert (row.printer_name, row.job_id, row.document_name, row.windows_user, row.machine) == (
        PRINTER,
        7,
        "Ama CV.docx",
        "shop",
        r"\\SHOP-PC",
    )
    assert row.submitted_at == sent
    assert (row.pages, row.copies, row.sides, row.paper, row.width_mm, row.height_mm) == (3, 2, "single", "A4", 210, 297)
    assert (row.colour, row.colour_source, row.colour_pages) == ("black_white", "settings", None)
    assert (row.estimate_pesewas, row.estimate_note) == (300, None)  # 3 pages x 2 copies x GHS 0.50
    assert row.service_id is not None and row.price_list_version_id is not None
    assert row.signed_in_employee_id is not None  # staff are signed in during the test


@pytest.mark.parametrize(
    ("job_settings", "colour", "estimate", "note"),
    [
        (make_devmode(colour=2), "colour", 600, None),  # 3 colour sides x GHS 2.00
        (make_devmode(fields=DM_COPIES), "unknown", 600, "paper size not known: priced as A4; colour not known: priced as colour"),
        (make_devmode(form="A3", paper=8, colour=1), "black_white", None, "There is no price for this paper and colour."),
    ],
)
def test_prices_follow_the_colour_and_paper_and_unknowns_are_priced_as_colour(
    client: TestClient, database: Database, staff: Staff, job_settings: bytes, colour: str, estimate: int | None, note: str | None  # noqa: F811
) -> None:
    portal_printing(client, staff.owner)  # A4 only
    queue = Queue()
    watcher = queue.watcher(database)
    queue.jobs[PRINTER] = [job(settings=job_settings, status=spooler.JOB_STATUS_PRINTED)]
    check(watcher)
    [row] = rows(database)
    assert (row.colour, row.estimate_pesewas, row.estimate_note) == (colour, estimate, note)


def test_some_pages_in_colour_are_priced_as_such(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    portal_printing(client, staff.owner)

    queue = Queue()
    watcher = queue.watcher(database, seen=PageColours(3, (2,)))
    queue.jobs[PRINTER] = [job(settings=make_devmode(colour=2), status=spooler.JOB_STATUS_PRINTED)]
    check(watcher)
    [row] = rows(database)
    assert (row.colour, row.colour_pages, row.colour_source, row.pages) == ("mixed", 1, "pages", 3)
    assert row.estimate_pesewas == 300  # 1 colour side x GHS 2.00 + 2 black and white x GHS 0.50


def test_a_job_deleted_before_printing_is_recorded_as_cancelled_without_a_price(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    portal_printing(client, staff.owner)
    queue = Queue()
    watcher = queue.watcher(database)
    queue.jobs[PRINTER] = [job(status=spooler.JOB_STATUS_DELETING)]
    check(watcher)
    queue.jobs[PRINTER] = []
    check(watcher)
    [row] = rows(database)
    assert (row.outcome, row.estimate_pesewas) == ("cancelled", None)


def test_a_kept_job_is_recorded_once_and_jobs_still_printing_are_recorded_at_stop(database: Database) -> None:
    queue = Queue()
    watcher = queue.watcher(database)
    queue.jobs[PRINTER] = [job(1, status=spooler.JOB_STATUS_PRINTED), job(2)]
    for _ in range(3):
        check(watcher)
    assert [row.job_id for row in rows(database)] == [1]
    watcher.stop()  # PrintFlow closing: job 2 is recorded as last seen
    assert sorted(row.job_id for row in rows(database)) == [1, 2]
    no_price = [row for row in rows(database) if row.job_id == 1][0]
    assert (no_price.estimate_pesewas, no_price.estimate_note) == (None, "No price list is published.")


# --- PrintFlow's own prints ---------------------------------------------------------------


def _attempt(client: TestClient, staff: Staff, document: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    return ok(client.post(JOBS, json=attempt_body(client, staff.operator, document["id"]), headers=staff.operator.headers), 201)


def test_printflow_prints_are_matched_once_and_imitations_are_outside(
    client: TestClient, database: Database, staff: Staff, prepared_pdf: tuple[dict[str, Any], bytes]  # noqa: F811
) -> None:
    attempt = _attempt(client, staff, prepared_pdf[0])
    ok(client.post(f"{JOBS}/{attempt['id']}/submitted", json={"printer_name": PRINTER}, headers=staff.operator.headers))
    name = f"PrintFlow-{attempt['id']}"
    sent = clock.utc_now()  # Windows takes the job just after the attempt is made
    queue = Queue([info(), info("Second Laser")])
    watcher = queue.watcher(database)
    # On another printer than PrintFlow sent it to: outside.
    queue.jobs["Second Laser"] = [job(1, document=name, printer="Second Laser", status=spooler.JOB_STATUS_PRINTED, submitted=sent)]
    check(watcher)
    queue.jobs[PRINTER] = [job(2, document=name, status=spooler.JOB_STATUS_PRINTED, submitted=sent)]  # PrintFlow's job
    check(watcher)
    # The same name again (a copy of the job, or someone reusing the name), or a made-up print: outside.
    queue.jobs[PRINTER] += [
        job(3, document=name, status=spooler.JOB_STATUS_PRINTED, submitted=sent),
        job(4, document=f"PrintFlow-{uuid.uuid4()}", status=spooler.JOB_STATUS_PRINTED, submitted=sent),
    ]
    check(watcher)

    found = {row.job_id: row for row in rows(database)}
    assert (found[2].kind, str(found[2].print_attempt_id), found[2].estimate_pesewas) == ("printflow", attempt["id"], None)
    assert [found[n].kind for n in (1, 3, 4)] == ["outside", "outside", "outside"]
    assert all(found[n].print_attempt_id is None for n in (1, 3, 4))


# --- the records cannot be changed --------------------------------------------------------


def test_records_explanations_and_events_never_change(database: Database, staff: Staff) -> None:  # noqa: F811
    queue = Queue()
    watcher = queue.watcher(database)
    queue.jobs[PRINTER] = [job(status=spooler.JOB_STATUS_PRINTED)]
    check(watcher)
    [row] = rows(database)
    records.add_event(database, "watch_started")

    for statement in (
        update(WatchedPrint).values(pages=1),
        update(WatchedPrint).values(document_name="other.pdf"),
        delete(WatchedPrint),
        update(PrintWatchEvent).values(detail="x"),
        delete(PrintWatchEvent),
    ):
        with pytest.raises(IntegrityError, match="permanent history"):
            with database.transaction() as session:
                session.execute(statement)

    with database.transaction() as session:
        session.add(
            OutsidePrintExplanation(watched_print_id=row.id, explained_at=SUBMITTED, employee_id=staff.owner.id, reason="test_page")
        )
    for statement in (update(OutsidePrintExplanation).values(reason="shop_use"), delete(OutsidePrintExplanation)):
        with pytest.raises(IntegrityError, match="permanent history"):
            with database.transaction() as session:
                session.execute(statement)
    with pytest.raises(IntegrityError):  # once per print
        with database.transaction() as session:
            session.add(
                OutsidePrintExplanation(watched_print_id=row.id, explained_at=SUBMITTED, employee_id=staff.owner.id, reason="shop_use")
            )
    with database.read() as session:
        triggers = set(session.scalars(text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE '%print%'")))
    assert "trg_outside_print_explanations_outside_only" in triggers


# --- a real Windows print job -------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="needs the Windows print spooler")
def test_a_real_windows_print_job_is_recorded(client: TestClient, database: Database, staff: Staff, tmp_path: Path) -> None:  # noqa: F811
    if PDF_PRINTER not in {printer.name for printer in spooler.printers()}:
        pytest.skip("Microsoft Print to PDF is not installed")
    portal_printing(client, staff.owner)
    watcher = PrintWatcher(database, include=lambda printer: printer.name == PDF_PRINTER, poll_seconds=0.02)
    watcher.start()
    try:
        name = f"watch test {uuid.uuid4().hex[:8]}.docx"
        printing = threading.Thread(target=gdi_print, args=(name, tmp_path / "out.pdf"), kwargs={"colour_pages": (False, True, False)})
        printing.start()
        printing.join(30)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not [r for r in rows(database) if r.document_name == name]:
            time.sleep(0.1)
    finally:
        watcher.stop()
    [row] = [r for r in rows(database) if r.document_name == name]
    assert (row.kind, row.printer_name, row.outcome) == ("outside", PDF_PRINTER, "printed")
    assert row.windows_user and row.machine
    assert (row.pages, row.copies) == (3, 1)
    # The PDF printer's default paper follows Windows' region (A4 or Letter).
    assert (row.paper, row.width_mm, row.height_mm) in {("A4", 210, 297), ("Letter", 216, 279)}
    assert row.colour_source in {"settings", "driver", "pages"}
    if row.paper == "A4":
        assert row.estimate_pesewas is not None
    else:  # the test price list has A4 only
        assert row.estimate_note == "There is no price for this paper and colour."
