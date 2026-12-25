"""The print watch's guard (V3): nothing slips through unnoticed.

Beside the watcher, once a minute:

- **Heartbeat.** "running|TIME" is written to ``app_metadata``. At the next
  start, the time since the last heartbeat is recorded as a ``gap``: "closed"
  if PrintFlow stopped normally, "stopped without closing" if not (PC
  switched off, PrintFlow ended in Task Manager).
- **The one-time setup.** When the administrator helper (``setup``) has left
  its result file, it is checked against Windows and recorded
  (``setup_done``); the printers it set to keep printed documents are
  remembered.
- **Interference.** Recorded once each: the Windows print log turned off
  after the setup (``windows_log_off``), cleared, or entries lost before
  they were read (``windows_log_cleared``); "keep printed documents" turned
  off on a printer PrintFlow set up, or that printer removed
  (``keep_jobs_off``).
- **Catch-up from the Windows log.** Every print Windows logged (entry 307)
  that the watcher did not record is recorded from the log
  (``source = windows_log``): prints made while PrintFlow was closed, and
  jobs too short for the watcher to see. The log does not say colour or
  paper: such prints are priced as colour on A4 (never under-counted). An
  entry is read only once it is ``SETTLE`` old, after the watcher had its
  chance; a job the watcher still follows, or already recorded, is skipped.

Windows numbers log entries and starts again at 1 after the log is cleared.
PrintFlow keeps its own numbering (``windows_log_record``): Windows' number
plus a base that grows at every clear, so no entry is skipped as "seen".
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.print_watch import (
    EVENT_GAP,
    EVENT_KEEP_JOBS_OFF,
    EVENT_SETUP_DONE,
    EVENT_WATCH_STARTED,
    EVENT_WATCH_STOPPED,
    EVENT_WINDOWS_LOG_CLEARED,
    EVENT_WINDOWS_LOG_OFF,
    SOURCE_WINDOWS_LOG,
)
from backend.app.services.print_watch import eventlog, records, setup, spooler, state

if TYPE_CHECKING:
    from backend.app.services.print_watch.watcher import PrintWatcher

logger = logging.getLogger("printflow.print_watch")

INTERVAL_SECONDS = 60.0
SETTLE = timedelta(minutes=3)
SHORTEST_GAP = timedelta(seconds=60)
LOG_BATCH = 500
SAME_TIME = timedelta(seconds=1)
FIRST_ROUND_WAIT_SECONDS = 15.0
STOP_WAIT_SECONDS = 2.0

CLOSED = "PrintFlow was closed."
NOT_CLOSED = "PrintFlow stopped without closing (the PC was switched off, or PrintFlow was ended)."
LOG_OFF = "The Windows print log was turned off."
LOG_CLEARED = "The Windows print log was cleared."
LOG_LOST = "Windows print log entries were lost before PrintFlow read them (the log was cleared or full)."
KEEP_OFF = '"Keep printed documents" was turned off for this printer.'
PRINTER_GONE = "This printer was removed from Windows."


class WatchGuard:
    def __init__(
        self,
        database: Database,
        watcher: PrintWatcher | None,
        *,
        windows_log: eventlog.WindowsLog | None = None,
        list_printers: Callable[[], list[spooler.PrinterInfo]] = spooler.printers,
        include: Callable[[spooler.PrinterInfo], bool] | None = None,
        setup_result: Path | None = None,
        interval_seconds: float = INTERVAL_SECONDS,
        settle: timedelta = SETTLE,
        now: Callable[[], datetime] = clock.utc_now,
    ) -> None:
        self._database = database
        self._watcher = watcher
        self._log = windows_log if windows_log is not None else eventlog.WindowsLog()
        self._list_printers = list_printers
        self._include = include or (lambda printer: not spooler.is_virtual(printer))
        self._setup_result = setup_result
        self._interval = interval_seconds
        self._settle = settle
        self._now = now
        self._stop = threading.Event()
        self._round = threading.Lock()  # one round at a time (thread or check_now)
        self._thread: threading.Thread | None = None
        self._log_off_noted = False
        self._lost_noted_at: int | None = None
        self._keep_off_noted: set[str] = set()
        self.from_log = 0  # prints recorded from the Windows log (status, tests)

    # --- lifecycle --------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self.record_start()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="printflow-print-watch-guard", daemon=True)
        self._thread.start()

    def check_now(self) -> bool:
        """Run a round now and wait for it (V4: right after the administrator
        setup, so its result is recorded before the screen reloads)."""
        try:
            with self._round:
                self.run_once()
        except Exception:  # noqa: BLE001 - the next round tries again
            logger.exception("The print watch guard could not finish its round")
            return False
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            # A round still reading the log finishes on its own; the stop is
            # recorded now (the desktop app allows the backend 5 seconds).
            self._thread.join(timeout=STOP_WAIT_SECONDS)
            self._thread = None
            self.record_stop()

    def _run(self) -> None:
        # The watcher looks at the queues first, so a job still in a queue is
        # never taken from the log.
        if self._watcher is not None:
            self._watcher.first_round.wait(FIRST_ROUND_WAIT_SECONDS)
        while not self._stop.is_set():
            self.check_now()
            self._stop.wait(self._interval)

    def record_start(self) -> None:
        now = self._now()
        with self._database.transaction() as session:
            last = state.heartbeat(session)
            if last is not None and now - last.at >= SHORTEST_GAP:
                records.event(
                    session,
                    EVENT_GAP,
                    started_at=last.at,
                    ended_at=now,
                    detail=CLOSED if last.state == state.STOPPED else NOT_CLOSED,
                )
            records.event(session, EVENT_WATCH_STARTED)
            state.beat(session, state.RUNNING, now)

    def record_stop(self) -> None:
        with self._database.transaction() as session:
            records.event(session, EVENT_WATCH_STOPPED)
            state.beat(session, state.STOPPED, self._now())

    # --- one round --------------------------------------------------------------------

    def run_once(self) -> None:
        with self._database.transaction() as session:
            state.beat(session, state.RUNNING, self._now())
        try:
            printers: list[spooler.PrinterInfo] | None = self._list_printers()
        except spooler.SpoolerUnavailable:
            printers = None  # the watcher records that
        self.pick_up_setup(printers)
        self.check_kept_printers(printers)
        self.check_log(printers)

    def pick_up_setup(self, printers: list[spooler.PrinterInfo] | None) -> None:
        path = self._setup_result
        if path is None or not path.is_file():
            return
        result = setup.read_result(path)
        try:
            path.unlink()
        except OSError:
            logger.warning("The print watch setup result could not be removed")
        if result is None:
            logger.warning("The print watch setup result was not valid; ignored")
            return
        keeping = {p.name for p in printers or [] if p.keeps_printed_jobs}
        # Only what Windows confirms: a printer PrintFlow set and that keeps jobs now.
        confirmed = [name for name in result.changed_printers if name in keeping]
        log_state = self._log.state()
        log_on = log_state is not None and log_state.enabled
        kept = len(confirmed) + len([n for n in result.already_keeping if n in keeping])
        parts = [
            f"Windows print log {'on' if log_on else 'off'}",
            f"{kept} printer{'s' if kept != 1 else ''} keep printed documents",
        ]
        if result.failed_printers:
            parts.append(f"{len(result.failed_printers)} could not be set")
        if not result.job_names:
            parts.append("document names not turned on")
        with self._database.transaction() as session:
            for name in confirmed:
                state.add_kept_printer(session, name)
            state.put(session, state.SETUP_KEY, self._now().isoformat())
            records.event(session, EVENT_SETUP_DONE, detail="; ".join(parts) + ".")
        self._log_off_noted = False
        self._keep_off_noted.difference_update(confirmed)
        if self._watcher is not None:
            self._watcher.refresh_printers()

    def check_kept_printers(self, printers: list[spooler.PrinterInfo] | None) -> None:
        if printers is None:
            return
        found = {p.name: p for p in printers}
        with self._database.read() as session:
            kept = state.kept_printers(session)
        for name in sorted(kept):
            printer = found.get(name)
            if printer is not None and printer.keeps_printed_jobs:
                self._keep_off_noted.discard(name)
                continue
            if name in self._keep_off_noted:
                continue
            self._keep_off_noted.add(name)
            records.add_event(
                self._database, EVENT_KEEP_JOBS_OFF, printer_name=name, detail=PRINTER_GONE if printer is None else KEEP_OFF
            )

    # --- the Windows print log --------------------------------------------------------

    def check_log(self, printers: list[spooler.PrinterInfo] | None) -> None:
        log_state = self._log.state()
        if log_state is None:
            return
        with self._database.read() as session:
            set_up = state.setup_at(session) is not None
            position = state.log_position(session)
        if log_state.enabled:
            self._log_off_noted = False
        elif set_up and not self._log_off_noted:
            self._log_off_noted = True
            records.add_event(self._database, EVENT_WINDOWS_LOG_OFF, detail=LOG_OFF)
        if position is None:
            # First look: entries from before the print watch are not taken.
            newest = log_state.newest
            position = state.LogPosition(newest or 0, self._log.time_of(newest) if newest else None, 0)
            with self._database.transaction() as session:
                state.save_log_position(session, position)
            return
        position = self._continuity(log_state, position)
        self._catch_up(position, {p.name: p for p in printers or []})

    def _save(self, position: state.LogPosition, *, event: str | None = None) -> None:
        with self._database.transaction() as session:
            state.save_log_position(session, position)
            if event is not None:
                records.event(session, EVENT_WINDOWS_LOG_CLEARED, detail=event)

    def _continuity(self, log_state: eventlog.LogState, position: state.LogPosition) -> state.LogPosition:
        """Is the last entry read still there, as it was?"""
        if position.record_id == 0:
            return position
        if log_state.newest is None or log_state.newest < position.record_id:
            # Windows' numbering started again: the log was cleared.
            moved = state.LogPosition(0, None, position.ours(position.record_id))
            self._save(moved, event=LOG_CLEARED)
            return moved
        written = self._log.time_of(position.record_id)
        if written is None:
            if self._lost_noted_at != position.record_id:
                self._lost_noted_at = position.record_id
                records.add_event(self._database, EVENT_WINDOWS_LOG_CLEARED, detail=LOG_LOST)
            return position
        if position.at is not None and abs(written - position.at) > SAME_TIME:
            # Another entry has that number: cleared, then filled again.
            moved = state.LogPosition(0, None, position.ours(position.record_id))
            self._save(moved, event=LOG_CLEARED)
            return moved
        return position

    def _wanted(self, entry: eventlog.LoggedPrint, printers: dict[str, spooler.PrinterInfo]) -> bool:
        printer = printers.get(entry.printer)
        if printer is not None:
            return self._include(printer)
        return not spooler.is_virtual_port(entry.port)  # a printer since removed

    def _catch_up(self, position: state.LogPosition, printers: dict[str, spooler.PrinterInfo]) -> None:
        settled = self._now() - self._settle
        for entry in self._log.printed_after(position.record_id, LOG_BATCH):
            if entry.at > settled:
                break  # the watcher may still record it; next round
            following = self._watcher is not None and self._watcher.following(entry.printer, entry.job_id)
            if self._wanted(entry, printers) and not following:
                with self._database.read() as session:
                    seen = records.seen_before(session, entry.printer, entry.job_id, entry.at)
                if not seen and records.record(self._database, seen_job(entry, position.ours(entry.record_id))) is not None:
                    self.from_log += 1
            position = state.LogPosition(entry.record_id, entry.at, position.base)
            self._save(position)


def seen_job(entry: eventlog.LoggedPrint, our_number: int) -> records.SeenJob:
    """A print known only from the Windows log: pages (all copies), no colour or paper."""
    return records.SeenJob(
        printer_name=entry.printer,
        job_id=entry.job_id,
        document=entry.document,
        user=entry.user,
        machine=entry.machine,
        submitted_at=entry.at,
        pages=entry.pages if entry.pages and entry.pages > 0 else None,
        copies=None,
        sides=None,
        paper=None,
        width_mm=None,
        height_mm=None,
        colour="unknown",
        colour_source="none",
        source=SOURCE_WINDOWS_LOG,
        windows_log_record=our_number,
    )
