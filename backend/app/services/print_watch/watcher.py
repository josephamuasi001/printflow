"""The print watch thread (V1): follows every job in every real print queue.

Several times a second it lists the jobs of each printer on this PC (its
own queues and shared printers it is connected to). A job is followed from
the moment it appears until it is finished (printed, or deleted) or leaves
the queue; then it is recorded once (``records.record``). Windows counts a
job's pages while it is being spooled, so the highest count seen is kept.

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
from dataclasses import dataclass, field
from datetime import datetime

from backend.app.db.session import Database
from backend.app.services.print_watch import devmode, records, spooler

logger = logging.getLogger("printflow.print_watch")

POLL_SECONDS = 0.2
PRINTERS_REFRESH_SECONDS = 10.0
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
    extra: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PageColours:
    """What the printed pages themselves show (V2)."""

    pages: int
    colour_pages: tuple[int, ...]  # page numbers with colour, from 1


def colour_of(settings: devmode.JobSettings, pages: PageColours | None, driver_colour: str | None) -> tuple[str, str, tuple[int, ...] | None]:
    """(colour, where it came from, colour page numbers) for one job.

    A job set to black and white prints in black and white whatever its
    pages hold. Otherwise the pages themselves decide (a "colour" job of
    black text is black and white); without them, the settings, then the
    driver's own settings; else not known."""
    said = settings.colour or driver_colour
    said_source = "settings" if settings.colour else "driver" if driver_colour else "none"
    if said == "black_white":
        return "black_white", said_source, None
    if pages is not None and pages.pages > 0:
        if not pages.colour_pages:
            return "black_white", "pages", None
        if len(pages.colour_pages) == pages.pages:
            return "colour", "pages", None
        return "mixed", "pages", pages.colour_pages
    if said == "colour":
        return "colour", said_source, None
    return "unknown", "none", None


class PrintWatcher:
    def __init__(
        self,
        database: Database,
        *,
        list_printers: Callable[[], list[spooler.PrinterInfo]] = spooler.printers,
        list_jobs: Callable[[str], list[spooler.JobInfo]] = spooler.jobs,
        form_size: Callable[[str, str], tuple[int, int] | None] = spooler.form_size_mm,
        include: Callable[[spooler.PrinterInfo], bool] | None = None,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self._database = database
        self._list_printers = list_printers
        self._list_jobs = list_jobs
        self._form_size = form_size
        self._include = include or (lambda printer: not is_virtual(printer))
        self._poll = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._followed: dict[JobKey, _Followed] = {}
        self._printers: list[str] = []
        self._printers_at = 0.0
        self.recorded = 0  # for status and tests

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
        # Jobs still being followed are recorded as they were last seen.
        self._finish_all()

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
                    self.on_new_job(followed)
                followed.latest = job
                followed.most_pages = max(followed.most_pages, job.total_pages, job.pages_printed)
                if not followed.settings.colour and job.devmode and devmode.parse(job.devmode).colour:
                    followed.settings = devmode.parse(job.devmode)
                self.on_job_seen(followed)
                if job.finished and not (job.status & spooler.JOB_STATUS_SPOOLING) and not followed.recorded:
                    self._finish(key, followed)
        for key in [k for k in self._followed if k not in present]:
            followed = self._followed.pop(key)
            if not followed.recorded:
                self._finish(key, followed)

    def _finish_all(self) -> None:
        for key, followed in list(self._followed.items()):
            if not followed.recorded:
                self._finish(key, followed)
        self._followed.clear()

    # --- hooks for V2 (pages and driver colour) ------------------------------------------

    def on_new_job(self, followed: _Followed) -> None:
        """Called once when a job first appears."""

    def on_job_seen(self, followed: _Followed) -> None:
        """Called on every round the job is in the queue."""

    def pages_of(self, followed: _Followed) -> PageColours | None:
        return None

    def driver_colour(self, followed: _Followed) -> str | None:
        return None

    def after_recorded(self, followed: _Followed) -> None:
        """Called once the job is recorded (V3: a kept job is removed)."""

    # --- recording --------------------------------------------------------------------

    def seen_job(self, followed: _Followed) -> records.SeenJob:
        job, settings = followed.latest, followed.settings
        form = self._form_size(job.printer_name, settings.form_name) if settings.form_name else None
        paper, width, height = devmode.paper_of(settings, form)
        pages = self.pages_of(followed)
        colour, source, colour_pages = colour_of(settings, pages, self.driver_colour(followed))
        page_count = pages.pages if pages is not None and pages.pages > 0 else (followed.most_pages or None)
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

    def _finish(self, key: JobKey, followed: _Followed) -> None:
        followed.recorded = True
        try:
            seen = self.seen_job(followed)
            records.record(self._database, seen)
            self.recorded += 1
        except Exception:  # noqa: BLE001
            logger.exception("A print job could not be recorded")
            return
        try:
            self.after_recorded(followed)
        except Exception:  # noqa: BLE001
            logger.exception("A recorded print job could not be tidied up")

