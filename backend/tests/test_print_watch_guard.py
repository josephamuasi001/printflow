"""V3: the print watch's guard, the Windows print log and the one-time setup.

The guard is fed a pretend Windows log and pretend printers (exact control
over what Windows "says"); the log reader is also run against this PC's real
Windows logs, and the setup helper is run for real without administrator
rights (it must refuse and change nothing).
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.db.session import Database
from backend.app.models.print_watch import PrintWatchEvent, WatchedPrint
from backend.app.services.print_watch import eventlog, guard, setup, spooler, state
from backend.app.services.print_watch.watcher import PrintWatcher
from backend.tests.order_helpers import Staff, staff  # noqa: F401
from backend.tests.portal_helpers import portal_printing
from backend.tests.test_print_watch import PRINTER, SUBMITTED, Queue, check, job

NOW = SUBMITTED + timedelta(hours=2)
PROJECT = Path(__file__).resolve().parents[2]
KEEP = spooler.PRINTER_ATTRIBUTE_KEEPPRINTEDJOBS


def printer(name: str = PRINTER, *, attributes: int = 0, port: str = "USB001", driver: str = "HP LaserJet") -> spooler.PrinterInfo:
    return spooler.PrinterInfo(name=name, port=port, driver=driver, datatype="RAW", attributes=attributes, shared=False)


class PretendLog:
    """Windows' print log as the guard sees it: tests add and remove entries."""

    def __init__(self) -> None:
        self.enabled = True
        self.entries: list[eventlog.LoggedPrint] = []

    def add(
        self, record_id: int, at: datetime, *, job_id: int = 40, printer_name: str = PRINTER, port: str = "USB001", pages: int = 3
    ) -> None:
        self.entries.append(
            eventlog.LoggedPrint(
                record_id=record_id,
                at=at,
                job_id=job_id,
                document="Kofi exam.pdf",
                user="shop",
                machine=r"\\SHOP-PC",
                printer=printer_name,
                port=port,
                size_bytes=5000,
                pages=pages,
            )
        )

    def state(self) -> eventlog.LogState:
        ids = [entry.record_id for entry in self.entries]
        return eventlog.LogState(self.enabled, setup.LOG_MAX_BYTES, min(ids) if ids else None, max(ids) if ids else None)

    def printed_after(self, record_id: int, limit: int) -> list[eventlog.LoggedPrint]:
        return sorted((e for e in self.entries if e.record_id > record_id), key=lambda e: e.record_id)[:limit]

    def time_of(self, record_id: int) -> datetime | None:
        return next((e.at for e in self.entries if e.record_id == record_id), None)


class Clock:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def make_guard(
    database: Database,
    log: PretendLog,
    printers: list[spooler.PrinterInfo] | None = None,
    *,
    watcher: PrintWatcher | None = None,
    setup_result: Path | None = None,
    clock: Clock | None = None,
) -> guard.WatchGuard:
    found = printers if printers is not None else [printer()]
    return guard.WatchGuard(
        database,
        watcher,
        windows_log=log,  # type: ignore[arg-type]
        list_printers=lambda: found,
        setup_result=setup_result,
        now=clock or Clock(),
    )


def events(database: Database) -> list[PrintWatchEvent]:
    with database.read() as session:
        return list(session.scalars(select(PrintWatchEvent).order_by(PrintWatchEvent.at, PrintWatchEvent.id)))


def kinds(database: Database) -> list[str]:
    return [event.kind for event in events(database)]


def rows(database: Database) -> list[WatchedPrint]:
    with database.read() as session:
        return list(session.scalars(select(WatchedPrint).order_by(WatchedPrint.windows_log_record, WatchedPrint.job_id)))


def put(database: Database, key: str, value: str) -> None:
    with database.transaction() as session:
        state.put(session, key, value)


# --- heartbeat and gaps -------------------------------------------------------------------


def test_time_with_nothing_watching_is_recorded_as_a_gap(database: Database) -> None:
    clock = Clock()
    watch = make_guard(database, PretendLog(), clock=clock)
    watch.record_start()  # the very first start: nothing to compare with
    assert kinds(database) == ["watch_started"]
    watch.record_stop()
    with database.read() as session:
        assert state.heartbeat(session) == state.Heartbeat("stopped", NOW)

    clock.at = NOW + timedelta(hours=3)  # PrintFlow was closed for three hours
    watch.record_start()
    gap = [e for e in events(database) if e.kind == "gap"]
    assert [(g.started_at, g.ended_at, g.detail) for g in gap] == [(NOW, NOW + timedelta(hours=3), guard.CLOSED)]

    # A round keeps the heartbeat fresh; then the PC is switched off.
    clock.at = NOW + timedelta(hours=4)
    watch.run_once()
    clock.at = NOW + timedelta(hours=9)
    watch.record_start()
    last = [e for e in events(database) if e.kind == "gap"][-1]
    assert (last.started_at, last.ended_at, last.detail) == (NOW + timedelta(hours=4), NOW + timedelta(hours=9), guard.NOT_CLOSED)

    # Closing and opening again within a minute is not a gap.
    watch.record_stop()
    clock.at += timedelta(seconds=30)
    watch.record_start()
    assert kinds(database).count("gap") == 2


def test_the_guard_runs_with_the_backend_and_records_its_stop(database: Database) -> None:
    watch = guard.WatchGuard(
        database, None, windows_log=PretendLog(), list_printers=lambda: [printer()], interval_seconds=0.05  # type: ignore[arg-type]
    )
    watch.start()
    watch.stop()
    assert kinds(database) == ["watch_started", "watch_stopped"]
    with database.read() as session:
        beat = state.heartbeat(session)
    assert beat is not None and beat.state == "stopped"


# --- the Windows print log ----------------------------------------------------------------


def test_prints_only_windows_logged_are_recorded_from_the_log_and_priced_as_colour(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    portal_printing(client, staff.owner)  # A4: GHS 0.50 black and white, GHS 2.00 colour
    log = PretendLog()
    log.add(5, NOW - timedelta(days=30), job_id=1)  # before the print watch: never taken
    clock = Clock()
    pdf = printer("Microsoft Print to PDF", port="PORTPROMPT:", driver="Microsoft Print To PDF")
    watch = make_guard(database, log, [printer(), pdf], clock=clock)
    watch.check_log([printer(), pdf])
    assert rows(database) == []

    log.add(6, NOW - timedelta(hours=1), job_id=41)
    log.add(7, NOW - timedelta(hours=1), job_id=42, printer_name="Microsoft Print to PDF", port="PORTPROMPT:")  # no paper
    log.add(8, NOW - timedelta(hours=1), job_id=43, printer_name="Old Laser", port="PORTPROMPT:")  # removed since
    log.add(9, NOW - timedelta(minutes=1), job_id=44)  # too new: the watcher may still record it
    watch.check_log([printer(), pdf])
    [row] = rows(database)
    assert (row.source, row.kind, row.job_id, row.windows_log_record, row.document_name) == ("windows_log", "outside", 41, 6, "Kofi exam.pdf")
    assert (row.pages, row.copies, row.paper, row.colour, row.colour_source) == (3, None, None, "unknown", "none")
    assert row.submitted_at == NOW - timedelta(hours=1)
    assert (row.estimate_pesewas, row.estimate_note) == (600, "paper size not known: priced as A4; colour not known: priced as colour")

    clock.at = NOW + timedelta(minutes=5)
    watch.check_log([printer(), pdf])
    watch.check_log([printer(), pdf])  # read once only
    assert [(r.job_id, r.windows_log_record) for r in rows(database)] == [(41, 6), (44, 9)]
    with database.read() as session:
        assert state.log_position(session) == state.LogPosition(9, NOW - timedelta(minutes=1), 0)


def test_a_print_the_watcher_saw_or_still_follows_is_not_taken_from_the_log(database: Database) -> None:
    queue = Queue()
    watcher = queue.watcher(database)
    queue.jobs[PRINTER] = [job(7, status=spooler.JOB_STATUS_PRINTED), job(8)]  # 8 is still printing
    check(watcher)
    assert [r.job_id for r in rows(database)] == [7]

    log = PretendLog()
    watch = make_guard(database, log, watcher=watcher)
    watch.check_log([printer()])  # first look
    log.add(1, SUBMITTED + timedelta(minutes=1), job_id=7)
    log.add(2, SUBMITTED + timedelta(minutes=1), job_id=8)
    log.add(3, SUBMITTED + timedelta(minutes=2), job_id=9)  # too short for the watcher to see
    watch.check_log([printer()])
    assert sorted((r.job_id, r.source) for r in rows(database)) == [(7, "watch"), (9, "windows_log")]
    assert watch.from_log == 1


def test_a_cleared_log_is_recorded_and_its_new_entries_are_still_read(database: Database) -> None:
    log, clock = PretendLog(), Clock()
    watch = make_guard(database, log, clock=clock)
    watch.check_log([printer()])
    log.add(1, NOW - timedelta(hours=3), job_id=11)
    log.add(2, NOW - timedelta(hours=3), job_id=12)
    watch.check_log([printer()])
    assert [r.windows_log_record for r in rows(database)] == [1, 2]

    # Cleared (Windows numbers from 1 again), then one print: numbered after ours.
    log.entries = []
    log.add(1, NOW - timedelta(hours=1), job_id=13)
    watch.check_log([printer()])
    # Its first entry (1) is there, but holds another print: cleared again.
    log.entries = []
    log.add(1, NOW - timedelta(minutes=50), job_id=14)
    log.add(2, NOW - timedelta(minutes=40), job_id=15)
    watch.check_log([printer()])
    assert [(r.job_id, r.windows_log_record) for r in rows(database)] == [(11, 1), (12, 2), (13, 3), (14, 4), (15, 5)]
    assert [e.detail for e in events(database)] == [guard.LOG_CLEARED, guard.LOG_CLEARED]

    # Entries overwritten before they were read (log full, or cleared and refilled).
    log.entries = []
    log.add(9, NOW - timedelta(minutes=20), job_id=16)
    watch.check_log([printer()])
    watch.check_log([printer()])
    assert [e.detail for e in events(database)] == [guard.LOG_CLEARED, guard.LOG_CLEARED, guard.LOG_LOST]
    assert rows(database)[-1].job_id == 16


def test_the_log_turned_off_after_the_setup_is_recorded_once(database: Database) -> None:
    log = PretendLog()
    log.enabled = False
    watch = make_guard(database, log)
    watch.check_log([printer()])
    assert kinds(database) == []  # not set up yet: nothing was turned off
    put(database, state.SETUP_KEY, NOW.isoformat())
    for _ in range(2):
        watch.check_log([printer()])
    log.enabled = True
    watch.check_log([printer()])
    log.enabled = False
    watch.check_log([printer()])
    assert kinds(database) == ["windows_log_off", "windows_log_off"]


# --- the one-time setup -------------------------------------------------------------------


def write_result(path: Path, **values: object) -> None:
    result = {"version": 1, "log_on": True, "job_names": True, "changed_printers": [], "already_keeping": [], "failed_printers": [], "problems": []}
    result.update(values)
    path.write_text(json.dumps(result), encoding="utf-8")


def test_the_setup_result_is_checked_against_windows_and_recorded(database: Database, tmp_path: Path) -> None:
    path = tmp_path / "print-watch-setup.json"
    write_result(path, changed_printers=[PRINTER, "Ghost"], already_keeping=["Front Desk"], failed_printers=["Back Room"])
    printers = [printer(attributes=KEEP), printer("Front Desk", attributes=KEEP), printer("Back Room")]
    watch = make_guard(database, PretendLog(), printers, setup_result=path)
    watch.run_once()
    assert not path.exists()
    [done] = events(database)
    assert (done.kind, done.detail) == ("setup_done", "Windows print log on; 2 printers keep printed documents; 1 could not be set.")
    with database.read() as session:
        # Only the printer PrintFlow set (and Windows confirms): never "Front Desk".
        assert state.kept_printers(session) == {PRINTER}
        assert state.setup_at(session) == NOW

    path.write_text("{not json", encoding="utf-8")
    watch.run_once()
    assert not path.exists() and len(events(database)) == 1


def test_keep_printed_documents_turned_off_or_the_printer_removed_is_recorded_once(database: Database) -> None:
    with database.transaction() as session:
        state.add_kept_printer(session, PRINTER)
        state.add_kept_printer(session, "Back Room")
    watch = make_guard(database, PretendLog())
    watch.check_kept_printers([printer(attributes=KEEP), printer("Back Room", attributes=KEEP)])
    assert events(database) == []
    for _ in range(2):
        watch.check_kept_printers([printer()])  # turned off on one, the other removed
    assert sorted((e.printer_name, e.detail) for e in events(database)) == [
        ("Back Room", guard.PRINTER_GONE),
        (PRINTER, guard.KEEP_OFF),
    ]
    watch.check_kept_printers([printer(attributes=KEEP)])
    watch.check_kept_printers([printer()])  # off again: noted again
    assert kinds(database) == ["keep_jobs_off"] * 3


def test_kept_jobs_are_removed_after_recording_only_on_printers_printflow_set_up(database: Database) -> None:
    with database.transaction() as session:
        state.add_kept_printer(session, PRINTER)
    removed: list[tuple[str, int]] = []
    queue = Queue([printer(attributes=KEEP), printer("Front Desk", attributes=KEEP)])

    def watcher() -> PrintWatcher:
        return PrintWatcher(
            database,
            list_printers=lambda: queue.printers,
            list_jobs=lambda name: list(queue.jobs.get(name, [])),
            form_size=lambda p, f: None,
            read_pages=lambda p, j: None,
            ask_driver=None,
            delete_job=lambda p, j: removed.append((p, j)) is None and False,  # Windows refuses: the job stays
        )

    printed = spooler.JOB_STATUS_PRINTED | spooler.JOB_STATUS_RETAINED
    queue.jobs[PRINTER] = [job(1, status=printed), job(2, status=spooler.JOB_STATUS_PAUSED | spooler.JOB_STATUS_ERROR)]
    queue.jobs["Front Desk"] = [job(3, status=printed, printer="Front Desk")]
    first = watcher()
    check(first)
    assert removed == [(PRINTER, 1)]  # not job 2 (not printed), not Front Desk (set by someone else)

    # PrintFlow restarts with job 1 still kept: recorded once only.
    removed.clear()
    second = watcher()
    check(second)
    assert sorted((r.printer_name, r.job_id) for r in rows(database)) == [("Front Desk", 3), (PRINTER, 1)]
    assert removed == [(PRINTER, 1)]


def test_the_print_service_not_answering_is_recorded_once(database: Database) -> None:
    answering = {"yes": False}

    def printers() -> list[spooler.PrinterInfo]:
        if not answering["yes"]:
            raise spooler.SpoolerUnavailable(1722, "down")
        return [printer()]

    watcher = PrintWatcher(database, list_printers=printers, list_jobs=lambda name: [], ask_driver=None)
    for _ in range(3):
        watcher.check_once()
    answering["yes"] = True
    watcher.refresh_printers()
    watcher.check_once()
    answering["yes"] = False
    watcher.refresh_printers()
    watcher.check_once()
    assert kinds(database) == ["spooler_unreachable", "spooler_unreachable"]


def test_the_setup_changes_only_this_pcs_real_printers() -> None:
    printers = [
        printer(),
        printer("Front Desk", attributes=KEEP),
        printer("Back Room"),
        printer("\\\\OFFICE\\Shared Laser", attributes=spooler.PRINTER_ATTRIBUTE_NETWORK),
        printer("Microsoft Print to PDF", port="PORTPROMPT:", driver="Microsoft Print To PDF"),
    ]
    changed: list[str] = []

    def keep(name: str, on: bool) -> bool:
        changed.append(name)
        return on and name != "Back Room"

    result = setup.run(list_printers=lambda: printers, log_on=lambda: True, job_names=lambda: False, keep=keep)
    assert changed == [PRINTER, "Back Room"]
    assert (result.changed_printers, result.already_keeping, result.failed_printers) == ([PRINTER], ["Front Desk"], ["Back Room"])
    assert result.problems == [
        "Windows could not be set to write document names in its print log.",
        "Some printers could not be set to keep printed documents.",
    ]


def test_a_setup_result_file_is_only_trusted_when_it_is_well_formed(tmp_path: Path) -> None:
    path = tmp_path / "print-watch-setup.json"
    write_result(path, changed_printers=["A", 5, "", "x" * 221])
    result = setup.read_result(path)
    assert result is not None and result.changed_printers == ["A"]
    for bad in ('{"version": 2}', "[1]", "", "{"):
        path.write_text(bad, encoding="utf-8")
        assert setup.read_result(path) is None
    path.write_bytes(b" " * (setup.RESULT_MAX_BYTES + 1))
    assert setup.read_result(path) is None
    assert setup.read_result(tmp_path / "missing.json") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_the_setup_without_administrator_rights_changes_nothing_and_says_so(tmp_path: Path) -> None:
    if setup.is_elevated():
        pytest.skip("running as administrator: this test must not change Windows")
    before = eventlog.channel_state()
    target = tmp_path / "print-watch-setup.json"
    python = Path(sys.executable)
    completed = subprocess.run(  # noqa: S603
        [str(python), "-m", "backend.app", setup.FLAG, str(target)], cwd=PROJECT, capture_output=True, timeout=120, check=False
    )
    assert completed.returncode == 1
    result = setup.read_result(target)
    assert result is not None and result.problems == ["The setup needs administrator rights."]
    assert eventlog.channel_state() == before
    bad = subprocess.run(  # noqa: S603
        [str(python), "-m", "backend.app", setup.FLAG, str(tmp_path / "other.json")], cwd=PROJECT, capture_output=True, timeout=120, check=False
    )
    assert bad.returncode == 2 and not (tmp_path / "other.json").exists()


# --- reading the Windows log --------------------------------------------------------------

ENTRY_307 = """<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'>
<System><Provider Name='Microsoft-Windows-PrintService'/><EventID>307</EventID>
<TimeCreated SystemTime='2026-12-25T09:31:02.1234567Z'/><EventRecordID>1234</EventRecordID>
<Channel>Microsoft-Windows-PrintService/Operational</Channel></System>
<UserData><DocumentPrinted xmlns='http://manifests.microsoft.com/win/2005/08/windows/printing/spooler/core/events'>
<Param1>12</Param1><Param2>Ama CV.docx</Param2><Param3>shop</Param3><Param4>\\\\SHOP-PC</Param4>
<Param5>Office Laser</Param5><Param6>USB001</Param6><Param7>48211</Param7><Param8>4</Param8>
</DocumentPrinted></UserData></Event>"""


def test_a_windows_document_printed_entry_is_read_in_windows_own_order() -> None:
    entry = eventlog.parse_printed(ENTRY_307)
    assert entry == eventlog.LoggedPrint(
        record_id=1234,
        at=datetime(2026, 12, 25, 9, 31, 2, 123456, tzinfo=UTC),
        job_id=12,
        document="Ama CV.docx",
        user="shop",
        machine="\\\\SHOP-PC",
        printer="Office Laser",
        port="USB001",
        size_bytes=48211,
        pages=4,
    )
    assert eventlog.parse_printed(ENTRY_307.replace("<EventID>307", "<EventID>800")) is None
    assert eventlog.parse_printed(ENTRY_307.replace("<Param5>Office Laser</Param5>", "")) is None
    assert eventlog.parse_printed("<not xml") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_this_pcs_real_windows_logs_can_be_read() -> None:
    printing = eventlog.channel_state()
    assert printing is not None and printing.max_bytes is not None and printing.max_bytes > 0
    application = eventlog.WindowsLog("Application")
    found = application.state()
    assert found is not None and found.newest is not None
    entries = eventlog.query("Application", f"*[System[(EventRecordID>{found.newest - 3})]]", 10)
    numbers = [head[0] for head in map(eventlog.parse_entry, entries) if head is not None]
    assert numbers and numbers == sorted(numbers) and numbers[-1] <= found.newest + 50
    assert application.time_of(numbers[0]) is not None
    assert application.time_of(0) is None
    assert eventlog.WindowsLog().printed_after(0, 5) == [] or printing.enabled
