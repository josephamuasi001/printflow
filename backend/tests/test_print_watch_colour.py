"""V2: the print watch finds the real colour of a print.

In order: the job's own settings (set to black and white is final); the
printed pages themselves (read from the queue: a "colour" job of black text
is black and white, some pages in colour are priced as such); the printer
driver's own settings (PrintTicket) when the job's settings do not say.
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.app.services.print_watch import pages, spooler, ticket
from backend.app.services.print_watch.common import PageColours
from backend.app.services.print_watch.watcher import PrintWatcher
from backend.tests.order_helpers import Staff, staff  # noqa: F401
from backend.tests.portal_helpers import portal_printing
from backend.tests.print_watch_helpers import DM_COPIES, PDF_PRINTER, devmode, emf_page, emf_spool, gdi_print
from backend.tests.test_print_watch import PRINTER, Queue, check, job, rows

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


# --- reading the pages ------------------------------------------------------------------------


def pdf_with(*colours: tuple[float, float, float] | None) -> bytes:
    document = pymupdf.open()
    for colour in colours:
        page = document.new_page()
        page.insert_text((72, 72), "Black text", color=(0, 0, 0))
        if colour is not None:
            page.draw_rect(pymupdf.Rect(72, 120, 300, 300), color=colour, fill=colour)
    return document.tobytes()


def test_pages_with_colour_are_found_in_a_pdf() -> None:
    found = pages.analyse(pdf_with(None, (1, 0, 0), None, (0, 0.4, 1)))
    assert found == PageColours(4, (2, 4))
    # Grey is not colour, nor is a light tint of grey.
    assert pages.analyse(pdf_with((0.5, 0.5, 0.5), (0.52, 0.5, 0.5))) == PageColours(2, ())


@windows_only
def test_pages_with_colour_are_found_in_an_emf_spool_and_black_and_white_pages_are_trusted() -> None:
    spooled = emf_spool(
        (emf_page(colour=False), pages.EMRI_METAFILE_DATA),
        (emf_page(colour=True), pages.EMRI_METAFILE_DATA),
        (emf_page(colour=True), pages.EMRI_BW_METAFILE),  # the driver prints this page in black and white
    )
    assert pages.analyse(spooled) == PageColours(3, (2,))


def test_unreadable_pages_are_not_guessed() -> None:
    assert pages.analyse(None) is None
    assert pages.analyse(b"\x1b%-12345X@PJL JOB\r\n") is None  # the printer's own language (PCL)
    assert pages.analyse(b"%!PS-Adobe-3.0\n") is None
    assert pages.analyse(b"PK\x03\x04 not really a zip") is None
    assert pages.analyse(b"\x00\x00\x01\x00\x10\x00\x00\x00" + b"\0" * 8) is None  # an EMF spool with no pages


def test_the_driver_colour_is_read_from_its_print_ticket() -> None:
    def ticket_xml(option: str) -> bytes:
        return (
            b'<psf:PrintTicket><psf:Feature name="psk:PageOutputColor">'
            b'<psf:Option name="psk:' + option.encode() + b'"></psf:Option></psf:Feature></psf:PrintTicket>'
        )

    assert ticket.colour_from_ticket(ticket_xml("Color")) == "colour"
    assert ticket.colour_from_ticket(ticket_xml("Grayscale")) == "black_white"
    assert ticket.colour_from_ticket(ticket_xml("Monochrome")) == "black_white"
    assert ticket.colour_from_ticket(b'<psf:Feature name="psk:PageMediaSize"><psf:Option name="psk:ISOA4">') is None


# --- the colour used for the record and the price ------------------------------------------------


@pytest.mark.parametrize(
    ("job_settings", "seen", "driver", "expected"),
    [
        # A "colour" job whose pages are all black text: black and white, priced so.
        (devmode(colour=2), PageColours(3, ()), None, ("black_white", "pages", 150)),
        # Set to black and white: black and white even if the pages hold colour.
        (devmode(colour=1), PageColours(3, (1,)), None, ("black_white", "settings", 150)),
        # Settings silent, the driver says greyscale, pages not readable.
        (devmode(fields=DM_COPIES), None, "black_white", ("black_white", "driver", 150)),
        # Settings silent, the driver says colour, the pages show one colour page.
        (devmode(fields=DM_COPIES), PageColours(3, (3,)), "colour", ("mixed", "pages", 300)),
        # Nothing known: priced as colour.
        (devmode(fields=DM_COPIES), None, None, ("unknown", "none", 600)),
    ],
)
def test_the_real_colour_decides_the_record_and_the_price(
    client: TestClient,
    database: Database,
    staff: Staff,  # noqa: F811
    job_settings: bytes,
    seen: PageColours | None,
    driver: str | None,
    expected: tuple[str, str, int],
) -> None:
    portal_printing(client, staff.owner)  # A4 sides: GHS 0.50 black and white, GHS 2.00 colour
    queue = Queue()
    watcher = queue.watcher(database, seen=seen, driver=driver)
    queue.jobs[PRINTER] = [job(settings=job_settings, status=spooler.JOB_STATUS_PRINTED)]
    check(watcher)
    [row] = rows(database)
    assert (row.colour, row.colour_source, row.estimate_pesewas) == expected
    assert row.pages == 3


def test_recording_waits_for_the_pages_but_not_for_ever(database: Database) -> None:
    release = threading.Event()

    def slow_pages(printer: str, job_id: int) -> PageColours:
        release.wait(5)
        return PageColours(3, ())

    queue = Queue()
    watcher = PrintWatcher(
        database,
        list_printers=lambda: queue.printers,
        list_jobs=lambda name: queue.jobs.get(name, []),
        form_size=lambda printer, form: None,
        read_pages=slow_pages,
        ask_driver=None,
        look_seconds=0.3,
    )
    queue.jobs[PRINTER] = [job(settings=devmode(colour=2), status=spooler.JOB_STATUS_PRINTED)]
    watcher.check_once()
    assert rows(database) == []  # waiting for the pages
    time.sleep(0.4)
    watcher.check_once()
    [row] = rows(database)  # recorded from its settings after the wait
    assert (row.colour, row.colour_source) == ("colour", "settings")
    release.set()
    watcher.stop()


# --- a real Windows print job -------------------------------------------------------------------


@windows_only
def test_a_real_print_job_shows_which_pages_are_in_colour(
    client: TestClient, database: Database, staff: Staff, tmp_path: Path  # noqa: F811
) -> None:
    if PDF_PRINTER not in {printer.name for printer in spooler.printers()}:
        pytest.skip("Microsoft Print to PDF is not installed")
    portal_printing(client, staff.owner)
    watcher = PrintWatcher(database, include=lambda printer: printer.name == PDF_PRINTER, poll_seconds=0.02)
    watcher.start()
    try:
        name = f"colour test {uuid.uuid4().hex[:8]}.pdf"
        gdi_print(name, tmp_path / "out.pdf", colour_pages=(False, True, False))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not [r for r in rows(database) if r.document_name == name]:
            time.sleep(0.1)
    finally:
        watcher.stop()
    [row] = [r for r in rows(database) if r.document_name == name]
    # Printed with the driver's colour setting; only page 2 has colour on it.
    assert (row.pages, row.colour, row.colour_pages, row.colour_source) == (3, "mixed", 1, "pages")


@windows_only
def test_the_pdf_printers_driver_answers_with_its_colour(tmp_path: Path) -> None:
    if PDF_PRINTER not in {printer.name for printer in spooler.printers()}:
        pytest.skip("Microsoft Print to PDF is not installed")
    settings: list[bytes | None] = []
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set() and not settings:
            settings.extend(j.devmode for j in spooler.jobs(PDF_PRINTER))
            time.sleep(0.005)

    looking = threading.Thread(target=watch)
    looking.start()
    gdi_print("driver colour.pdf", tmp_path / "out.pdf")
    stop.set()
    looking.join()
    assert settings and ticket.driver_colour(PDF_PRINTER, settings[0]) in {"colour", "black_white"}
