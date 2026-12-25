"""V4: the Owner/Admin's outside-prints screen, explanations, the dashboard
warning and the staff report.

Prints are recorded through the real ``records.record`` (as the watch and the
Windows-log catch-up do), priced from a real published price list.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.audit_log import AuditLog
from backend.app.models.print_watch import EVENT_GAP, EVENT_WATCH_STARTED, EVENT_WINDOWS_LOG_CLEARED, WatchedPrint
from backend.app.services.print_watch import records, review, state
from backend.app.services.print_watch.guard import WatchGuard
from backend.tests.order_helpers import Staff, error_code, new_order, staff  # noqa: F401
from backend.tests.portal_helpers import portal_printing
from backend.tests.pricing_helpers import ok

WATCH = "/api/v1/print-watch"
PRINTER = "Office Laser"


def seen(
    job_id: int,
    *,
    at: datetime,
    document: str = "Ama CV.docx",
    pages: int | None = 3,
    copies: int | None = 1,
    colour: str = "black_white",
    cancelled: bool = False,
    source: str = "watch",
    log_record: int | None = None,
) -> records.SeenJob:
    return records.SeenJob(
        printer_name=PRINTER,
        job_id=job_id,
        document=document,
        user="shop",
        machine=r"\\SHOP-PC",
        submitted_at=at,
        pages=pages,
        copies=copies,
        sides="single" if source == "watch" else None,
        paper="A4" if source == "watch" else None,
        width_mm=210 if source == "watch" else None,
        height_mm=297 if source == "watch" else None,
        colour=colour,
        colour_source="settings" if colour != "unknown" else "none",
        cancelled=cancelled,
        source=source,
        windows_log_record=log_record,
    )


def record(database: Database, job: records.SeenJob) -> str:
    row_id = records.record(database, job)
    assert row_id is not None
    return str(row_id)


def today() -> str:
    return clock.utc_now().date().isoformat()


def day(client: TestClient, who: Any, on: str | None = None) -> dict[str, Any]:
    return ok(client.get(f"{WATCH}/days/{on or today()}", headers=who.headers))


def explain(client: TestClient, who: Any, print_id: str, **body: Any) -> Any:
    return client.post(f"{WATCH}/prints/{print_id}/explanation", json=body, headers=who.headers)


def a_day_of_prints(client: TestClient, database: Database, staff: Staff) -> dict[str, str]:  # noqa: F811
    """Today: two printed outside prints and a cancelled one; yesterday's print
    read from the Windows log today; a gap and a cleared log."""
    portal_printing(client, staff.owner)  # A4: GHS 0.50 a side black and white, GHS 2.00 colour
    # After the staff signed in (whoever is signed in at a print's time is recorded).
    now = clock.utc_now()
    ids = {
        "bw": record(database, seen(1, at=now + timedelta(milliseconds=1), copies=2)),  # 6 sides x 0.50 = 300
        "cancelled": record(database, seen(2, at=now + timedelta(milliseconds=2), cancelled=True)),
        "log": record(
            database, seen(3, at=now + timedelta(milliseconds=3), pages=2, copies=None, colour="unknown", source="windows_log", log_record=1)
        ),  # 2 pages priced as colour = 400
        "yesterday": record(
            database, seen(4, at=now - timedelta(days=1), source="windows_log", colour="unknown", log_record=2)
        ),
    }
    records.add_event(database, EVENT_WATCH_STARTED)
    records.add_event(database, EVENT_GAP, started_at=now - timedelta(hours=2), ended_at=now - timedelta(hours=1), detail="PrintFlow was closed.")
    records.add_event(database, EVENT_WINDOWS_LOG_CLEARED, detail="The Windows print log was cleared.")
    return ids


def test_a_days_outside_prints_with_totals_gaps_and_the_summary(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    ids = a_day_of_prints(client, database, staff)

    view = day(client, staff.owner)
    assert [p["id"] for p in view["prints"]] == [ids["bw"], ids["cancelled"], ids["log"]]  # yesterday's is not here
    bw, cancelled, log = view["prints"]
    assert (bw["document_name"], bw["printer_name"], bw["windows_user"], bw["total_pages"], bw["estimate_pesewas"]) == (
        "Ama CV.docx",
        PRINTER,
        "shop",
        6,
        300,
    )
    assert bw["signed_in"] is not None and bw["explanation"] is None
    assert (cancelled["outcome"], cancelled["estimate_pesewas"]) == ("cancelled", None)
    assert (log["source"], log["colour"], log["total_pages"], log["estimate_pesewas"]) == ("windows_log", "unknown", 2, 400)
    assert view["totals"] == {
        "outside": 2,
        "cancelled": 1,
        "pages": 8,
        "estimate_pesewas": 700,
        "not_priced": 0,
        "explained": 0,
        "unexplained": 2,
        "unexplained_pesewas": 700,
        "printflow": 0,
    }
    # Gaps and interference are shown; started/stopped are not.
    assert [(e["kind"], e["problem"]) for e in view["events"]] == [("gap", True), ("windows_log_cleared", True)]

    # The print read from the log today belongs to the day it was printed.
    yesterday = (clock.utc_now() - timedelta(days=1)).date().isoformat()
    assert [p["id"] for p in day(client, staff.owner, yesterday)["prints"]] == [ids["yesterday"]]

    summary = ok(client.get(f"{WATCH}/summary", headers=staff.owner.headers))
    assert (summary["unexplained"], summary["unexplained_pesewas"], summary["problems_7_days"]) == (3, 1300, 2)
    assert [(d["day"], d["outside"], d["unexplained"], d["unexplained_pesewas"], d["problems"]) for d in summary["days"]] == [
        (today(), 2, 2, 700, 2),
        (yesterday, 1, 1, 600, 0),  # 3 pages, colour unknown: priced as colour
    ]
    assert summary["status"]["watching"] is False  # no watch runs in the tests

    # The dashboard warns the Owner/Admin only, without file names.
    warning = ok(client.get("/api/v1/dashboard/today", headers=staff.owner.headers))["print_watch"]
    assert warning == {
        "watching": False,
        "set_up": False,
        "unexplained": 3,
        "unexplained_pesewas": 1300,
        "outside_today": 2,
        "problems_today": 2,
    }
    for who in (staff.cashier, staff.operator):
        assert ok(client.get("/api/v1/dashboard/today", headers=who.headers))["print_watch"] is None


def test_only_the_owner_admin_sees_or_explains_outside_prints(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    ids = a_day_of_prints(client, database, staff)
    for who in (staff.cashier, staff.operator):
        assert client.get(f"{WATCH}/summary", headers=who.headers).status_code == 403
        assert client.get(f"{WATCH}/days/{today()}", headers=who.headers).status_code == 403
        assert explain(client, who, ids["bw"], reason="shop_use").status_code == 403
        assert client.post(f"{WATCH}/check-now", headers=who.headers).status_code == 403


def test_an_outside_print_is_explained_once(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    ids = a_day_of_prints(client, database, staff)

    assert error_code(explain(client, staff.owner, ids["bw"], reason="other")) == (422, "note_required")
    assert error_code(explain(client, staff.owner, ids["bw"], reason="other", note="  ")) == (422, "note_required")
    assert error_code(explain(client, staff.owner, ids["bw"], reason="shop_use", note="ab")) == (422, "invalid_note")
    assert error_code(explain(client, staff.owner, ids["bw"], reason="order")) == (422, "invalid_order_number")
    assert error_code(explain(client, staff.owner, ids["bw"], reason="order", order_number="PF-2026-ABCD-999999")) == (
        404,
        "order_not_found",
    )
    assert error_code(explain(client, staff.owner, ids["bw"], reason="test_page", order_number="PF-2026-ABCD-000001")) == (
        422,
        "order_not_expected",
    )
    assert explain(client, staff.owner, ids["bw"], reason="stolen").status_code == 422
    assert error_code(explain(client, staff.owner, str(uuid.uuid4()), reason="shop_use")) == (404, "not_found")

    order = new_order(client, staff.cashier)
    explained = ok(explain(client, staff.owner, ids["bw"], reason="order", order_number=order["order_number"].lower(), note="Second copy  for the customer"))
    assert explained["explanation"]["reason"] == "order"
    assert explained["explanation"]["order_number"] == order["order_number"]
    assert explained["explanation"]["order_id"] == order["id"]
    assert explained["explanation"]["note"] == "Second copy for the customer"
    assert explained["explanation"]["explained_by"]["id"] == str(staff.owner.id)

    # Once only: never changed afterwards.
    assert error_code(explain(client, staff.owner, ids["bw"], reason="shop_use")) == (409, "already_explained")
    ok(explain(client, staff.owner, ids["log"], reason="test_page"))
    totals = day(client, staff.owner)["totals"]
    assert (totals["explained"], totals["unexplained"], totals["unexplained_pesewas"]) == (2, 0, 0)
    assert ok(client.get(f"{WATCH}/summary", headers=staff.owner.headers))["unexplained"] == 1  # yesterday's

    # Audited without the file name or the note.
    with database.read() as session:
        entries = session.scalars(select(AuditLog).where(AuditLog.action == "print_watch.explained")).all()
    assert len(entries) == 2
    assert all("Ama CV" not in (entry.details or "") and "Second copy" not in (entry.details or "") for entry in entries)


def test_the_staff_report_shows_outside_prints_by_who_was_signed_in(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    ids = a_day_of_prints(client, database, staff)
    ok(explain(client, staff.owner, ids["log"], reason="shop_use"))
    with database.read() as session:
        signed_in = session.get(WatchedPrint, uuid.UUID(ids["bw"])).signed_in_employee_id  # type: ignore[union-attr]
    report = ok(client.get(f"/api/v1/reports/staff?date_from={today()}&date_to={today()}", headers=staff.owner.headers))
    assert [(o["print_id"], o["total_pages"], o["estimate_pesewas"], o["explanation"]) for o in report["outside_prints"]] == [
        (ids["bw"], 6, 300, None),
        (ids["log"], 2, 400, "shop_use"),
    ]
    person = next(p for p in report["people"] if p["employee"]["id"] == str(signed_in))
    assert (person["outside_prints"], person["outside_value_pesewas"]) == (2, 700)


def test_watching_follows_the_heartbeat(database: Database) -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    with database.transaction() as session:
        assert review.watch_status(session, now, windows_log_on=lambda: None).stopped_normally is None
        state.beat(session, state.RUNNING, now - timedelta(minutes=1))
    with database.read() as session:
        status = review.watch_status(session, now, windows_log_on=lambda: True)
        assert (status.watching, status.stopped_normally, status.windows_log_on) == (True, False, True)
        assert review.watch_status(session, now + timedelta(minutes=5), windows_log_on=lambda: True).watching is False
    with database.transaction() as session:
        state.beat(session, state.STOPPED, now)
    with database.read() as session:
        status = review.watch_status(session, now, windows_log_on=lambda: None)
        assert (status.watching, status.stopped_normally) == (False, True)


class PretendGuard:
    def __init__(self) -> None:
        self.rounds = 0

    def check_now(self) -> bool:
        self.rounds += 1
        return True


def test_check_now_runs_the_guard_when_the_watch_runs(client: TestClient, staff: Staff) -> None:  # noqa: F811
    assert ok(client.post(f"{WATCH}/check-now", headers=staff.owner.headers))["checked"] is False
    guard = PretendGuard()
    client.app.state.print_watch_guard = guard  # type: ignore[attr-defined]
    try:
        answer = ok(client.post(f"{WATCH}/check-now", headers=staff.owner.headers))
    finally:
        client.app.state.print_watch_guard = None  # type: ignore[attr-defined]
    assert answer["checked"] is True and guard.rounds == 1
    assert set(answer["status"]) == {"watching", "last_seen_at", "stopped_normally", "set_up_at", "windows_log_on", "kept_printers"}


class BrokenLog:
    def state(self) -> None:
        raise OSError("the log could not be read")


def test_a_failed_round_is_reported_not_raised(database: Database) -> None:
    guard = WatchGuard(database, None, windows_log=BrokenLog(), list_printers=lambda: [])  # type: ignore[arg-type]
    assert guard.check_now() is False
    with database.read() as session:
        assert state.heartbeat(session) is not None  # the round got as far as the heartbeat
