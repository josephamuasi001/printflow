"""The print watch thread: follows every job in every real print queue.

Several times a second it lists the jobs of each printer on this PC (its
own queues and shared printers it is connected to). A job is followed from
the moment it appears until it is finished (printed, or deleted) or leaves
the queue; then it is recorded once (``records.record``). Windows counts a
job's pages while it is being spooled, so the highest count seen is kept.

V2, the real colour: as soon as a job is fully spooled, a helper thread
reads its pages from the queue (``pages``) and, when the job's settings do
not say colour or black and white, asks the printer driver (``ticket``).
Recording waits for that (at most ``LOOK_SECONDS``), so the watcher itself
never stops to read a big job. The pages are read into memory only, never
saved.

Virtual printers (Microsoft Print to PDF, XPS Document Writer, OneNote, Fax,
"print to file") use no paper and are left out.

Nothing about a job (file name, user) is written to the log; failures are
logged by kind only.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

from backend.app.db.session import Database
from backend.app.services.print_watch import devmode, pages, records, spooler, ticket
from backend.app.services.print_watch.common import PageColours

logger = logging.getLogger("printflow.print_watch")

POLL_SECONDS = 0.2
PRINTERS_REFRESH_SECONDS = 10.0
LOOK_SECONDS = 120.0  # the longest a recording waits for the pages to be read
MAX_SPOOL_BYTES = 300 * 1024 * 1024
VIRTUAL_PORTS = frozenset({"nul:", "portprompt:", "shrfax:", "xpsport:", "file:"})
VIRTUAL_DRIVERS = ("microsoft print to pdf", "microsoft xps document writer", "onenote", "fax")

JobKey = tuple[str, int, datetime | None]


def is_virtual(printer: spooler.PrinterInfo) -> bool:
    port = printer.port.strip().lower()
    driver = printer.driver.lower()
    return port in VIRTUAL_PORTS or any(name in driver for name in VIRTUAL_DRIVERS)


@dataclass
class _Followed:
    latest: spooler.JobInfo
    settings: devmode.JobSettings
    most_pages: int = 0
    recorded: bool = False
    pages: Future[PageColours | None] | None = None
    driver: Future[str | None] | None = None
    finished_at: float | None = None  # when it was ready to record (monotonic)
    extra: dict[str, object] = field(default_factory=dict)


def colour_of(
    settings: devmode.JobSettings, seen: PageColours | None, driver_colour: str | None
) -> tuple[str, str, tuple[int, ...] | None]:
    """(colour, where it came from, colour page numbers) for one job.

    A job set to black and white prints in black and white whatever its
    pages hold. Otherwise the pages themselves decide (a "colour" job of
    black text is black and white); without them, the settings, then the
    driver's own settings; else not known."""
    said = settings.colour or driver_colour
    said_source = "settings" if settings.colour else "driver" if driver_colour else "none"
    if said == "black_white":
        return "black_white", said_source, None
    if seen is not None and seen.pages > 0:
        if not seen.colour_pages:
            return "black_white", "pages", None
        if len(seen.colour_pages) == seen.pages:
            return "colour", "pages", None
        return "mixed", "pages", seen.colour_pages
    if said == "colour":
        return "colour", said_source, None
    return "unknown", "none", None


def _result(future: Future[object] | None) -> object | None:
    if future is None or not future.done() or future.cancelled():
        return None
    try:
        return future.result()
    except Exception:  # noqa: BLE001 - not readable: the settings decide
        return None


class PrintWatcher:
    def __init__(
        self,
        database: Database,
        *,
        list_printers: Callable[[], list[spooler.PrinterInfo]] = spooler.printers,
        list_jobs: Callable[[str], list[spooler.JobInfo]] = spooler.jobs,
        form_size: Callable[[str, str], tuple[int, int] | None] = spooler.form_size_mm,
        read_pages: Callable[[str, int], PageColours | None] | None = None,
        ask_driver: Callable[[str, bytes | None], str | None] | None = ticket.driver_colour,
        include: Callable[[spooler.PrinterInfo], bool] | None = None,
        poll_seconds: float = POLL_SECONDS,
        look_seconds: float = LOOK_SECONDS,
    ) -> None:
        self._database = database
        self._list_printers = list_printers
        self._list_jobs = list_jobs
        self._form_size = form_size
        self._read_pages = read_pages if read_pages is not None else self._read_spooled_pages
        self._ask_driver = ask_driver
        self._include = include or (lambda printer: not is_virtual(printer))
        self._poll = poll_seconds
        self._look = look_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._helper: ThreadPoolExecutor | None = None
        self._followed: dict[JobKey, _Followed] = {}
        self._printers: list[str] = []
        self._printers_at = 0.0
        self.recorded = 0  # for status and tests

    @staticmethod
    def _read_spooled_pages(printer: str, job_id: int) -> PageColours | None:
        return pages.analyse(spooler.read_job_data(printer, job_id, MAX_SPOOL_BYTES))

    # --- lifecycle --------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        if self._list_printers is spooler.printers and not spooler.available():
            return  # not Windows: there are no print queues to watch
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="printflow-print-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None
        # Jobs still being followed are recorded as they were last seen, with
        # whatever was read of their pages by now.
        self._finish_all()
        if self._helper is not None:
            self._helper.shutdown(wait=False, cancel_futures=True)
            self._helper = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception:  # noqa: BLE001 - the watch must keep running
                logger.exception("The print watch could not read the print queues")
            self._stop.wait(self._poll)

    def _submit(self, work: Callable[[], object]) -> Future[object]:
        if self._helper is None:
            self._helper = ThreadPoolExecutor(max_workers=1, thread_name_prefix="printflow-print-pages")
        return self._helper.submit(work)

    # --- one round --------------------------------------------------------------------

    def _current_printers(self) -> list[str]:
        now = time.monotonic()
        if not self._printers or now - self._printers_at >= PRINTERS_REFRESH_SECONDS:
            self._printers = [p.name for p in self._list_printers() if self._include(p)]
            self._printers_at = now
        return self._printers

    def check_once(self) -> None:
        present: set[JobKey] = set()
        for printer in self._current_printers():
            for job in self._list_jobs(printer):
                key = (printer, job.job_id, job.submitted_at)
                present.add(key)
                followed = self._followed.get(key)
                if followed is None:
                    followed = _Followed(latest=job, settings=devmode.parse(job.devmode))
                    self._followed[key] = followed
                    if followed.settings.colour is None and self._ask_driver is not None:
                        ask = self._ask_driver
                        followed.driver = self._submit(lambda p=printer, d=job.devmode: ask(p, d))  # type: ignore[misc]
                followed.latest = job
                followed.most_pages = max(followed.most_pages, job.total_pages, job.pages_printed)
                if followed.pages is None and not job.status & spooler.JOB_STATUS_SPOOLING and not job.cancelled:
                    read = self._read_pages
                    followed.pages = self._submit(lambda p=printer, j=job.job_id: read(p, j))  # type: ignore[misc]
                if job.finished and not job.status & spooler.JOB_STATUS_SPOOLING and followed.finished_at is None:
                    followed.finished_at = time.monotonic()
        for key, followed in self._followed.items():
            if key not in present and followed.finished_at is None:
                followed.finished_at = time.monotonic()
        for key, followed in list(self._followed.items()):
            if followed.finished_at is not None and not followed.recorded and self._looked(followed):
                self._finish(followed)
            if followed.recorded and key not in present:
                del self._followed[key]

    def _looked(self, followed: _Followed) -> bool:
        """The pages and the driver have answered, or waiting is over."""
        waiting = [f for f in (followed.pages, followed.driver) if f is not None and not f.done()]
        return not waiting or time.monotonic() - (followed.finished_at or 0) >= self._look

    def _finish_all(self) -> None:
        for followed in list(self._followed.values()):
            if not followed.recorded:
                self._finish(followed)
        self._followed.clear()

    # --- recording --------------------------------------------------------------------

    def seen_job(self, followed: _Followed) -> records.SeenJob:
        job, settings = followed.latest, followed.settings
        form = self._form_size(job.printer_name, settings.form_name) if settings.form_name else None
        paper, width, height = devmode.paper_of(settings, form)
        seen = _result(followed.pages)  # type: ignore[arg-type]
        seen = seen if isinstance(seen, PageColours) else None
        driver = _result(followed.driver)  # type: ignore[arg-type]
        colour, source, colour_pages = colour_of(settings, seen, driver if isinstance(driver, str) else None)
        page_count = seen.pages if seen is not None and seen.pages > 0 else (followed.most_pages or None)
        return records.SeenJob(
            printer_name=job.printer_name,
            job_id=job.job_id,
            document=job.document,
            user=job.user,
            machine=job.machine,
            submitted_at=job.submitted_at,
            pages=page_count,
            copies=settings.copies,
            sides=settings.sides,
            paper=paper,
            width_mm=width,
            height_mm=height,
            colour=colour,
            colour_source=source,
            colour_page_numbers=colour_pages,
            cancelled=job.cancelled,
        )

    def after_recorded(self, followed: _Followed) -> None:
        """Called once the job is recorded (V3: a kept job is removed)."""

    def _finish(self, followed: _Followed) -> None:
        followed.recorded = True
        try:
            records.record(self._database, self.seen_job(followed))
            self.recorded += 1
        except Exception:  # noqa: BLE001
            logger.exception("A print job could not be recorded")
            return
        try:
            self.after_recorded(followed)
        except Exception:  # noqa: BLE001
            logger.exception("A recorded print job could not be tidied up")
