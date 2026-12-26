"""T4: the owner's staff report and the dashboard's printed-but-unpaid warning."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.models.print_attempt import PrintAttempt
from backend.tests.order_helpers import (  # noqa: F401
    ORDERS,
    Staff,
    check_handover,
    error_code,
    hand_over,
    new_order,
    open_shift,
    staff,
)
from backend.tests.pricing_helpers import ok
from backend.tests.test_cash_shifts import current, take
from backend.tests.test_payments import printing, priced_order  # noqa: F401
from backend.tests.test_print_records import _file, _sent, _start

REPORT = "/api/v1/reports/staff"
TODAY = date.today().isoformat()


def _print(client: TestClient, who: Any, document_id: str, reason: str | None = None) -> None:
    attempt = ok(_start(client, who, document_id, reason), 201)
    _sent(client, who, attempt["id"])
    ok(client.post(f"/api/v1/print-jobs/{attempt['id']}/confirm", json={"outcome": "printed"}, headers=who.headers))


def test_the_staff_report_shows_each_persons_day(
    client: TestClient,
    database: Database,
    settings: Settings,
    staff: Staff,  # noqa: F811
    priced_order: dict[str, Any],  # noqa: F811
) -> None:
    order = priced_order  # GH₵70.00, made by the cashier
    document_id = _file(client, staff, database, settings, order)
    _print(client, staff.operator, document_id)
    _print(client, staff.operator, document_id, "Paper jammed halfway")
    with database.read() as session:
        first = session.scalars(select(PrintAttempt).order_by(PrintAttempt.submitted_at)).first()
        assert first is not None and first.line_value_pesewas is not None
        value, pages = first.line_value_pesewas, (first.pages or 0) * (first.copies or 1)

    # Before any money: printed and unpaid, on the cashier's dashboard (not the operator's).
    dash = ok(client.get("/api/v1/dashboard/today", headers=staff.cashier.headers))
    assert [(row["order_number"], row["balance_pesewas"]) for row in dash["printed_unpaid"]] == [(order["order_number"], 7000)]
    assert ok(client.get("/api/v1/dashboard/today", headers=staff.operator.headers))["printed_unpaid"] is None

    open_shift(client, staff.cashier, "10.00")
    ok(take(client, staff.cashier, order["id"], "cash", "20.00"), 201)
    ok(take(client, staff.cashier, order["id"], "mobile_money", "10.00", transaction_id="MP100200"), 201)
    shift = current(client, staff.cashier)
    assert shift is not None
    # A1: the cashier hands over; the owner counts GH₵29.00: GH₵1.00 short.
    handover = hand_over(client, staff.cashier)
    ok(check_handover(client, staff.owner, handover["id"], "29.00", note="One cedi short"))

    other = new_order(client, staff.cashier)
    ok(client.post(f"{ORDERS}/{other['id']}/cancel", json={"version": other["version"], "reason": "Customer left"}, headers=staff.owner.headers))

    report = ok(client.get(f"{REPORT}?date_from={TODAY}&date_to={TODAY}", headers=staff.owner.headers))
    people = {row["employee"]["id"]: row for row in report["people"]}
    operator, cashier, owner = (people[str(who.id)] for who in (staff.operator, staff.cashier, staff.owner))
    assert (operator["print_jobs"], operator["reprints"], operator["printed_value_pesewas"]) == (2, 1, value)
    assert (operator["pages_sent"], operator["reprint_pages"]) == (2 * pages, pages)
    assert (cashier["payments"], cashier["cash_pesewas"], cashier["momo_pesewas"], cashier["taken_pesewas"]) == (2, 2000, 1000, 3000)
    assert (cashier["shifts_closed"], cashier["shift_difference_pesewas"]) == (1, -100)
    assert (owner["orders_cancelled"], owner["orders_rejected"], owner["orders_deleted"]) == (1, 0, 0)

    assert [(r["order_number"], r["reason"], r["pages"]) for r in report["reprints"]] == [
        (order["order_number"], "Paper jammed halfway", pages)
    ]
    assert [(m["transaction_id"], m["applied_pesewas"]) for m in report["momo"]] == [("MP100200", 1000)]
    assert [(c["order_number"], c["what"], c["reason"]) for c in report["called_off"]] == [
        (other["order_number"], "cancelled", "Customer left")
    ]
    assert [(s["difference_pesewas"], s["employee"]["id"]) for s in report["shifts"]] == [(-100, str(staff.cashier.id))]
    assert [(u["order_number"], u["balance_pesewas"], u["printed_by"]["id"]) for u in report["printed_unpaid"]] == [
        (order["order_number"], 4000, str(staff.operator.id))
    ]

    # Another day shows nothing for the day, but still what is printed and unpaid now.
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    earlier = ok(client.get(f"{REPORT}?date_from={yesterday}&date_to={yesterday}", headers=staff.owner.headers))
    assert earlier["people"] == [] and earlier["reprints"] == [] and len(earlier["printed_unpaid"]) == 1


def test_only_the_owner_sees_the_staff_report(client: TestClient, staff: Staff) -> None:  # noqa: F811
    for who in (staff.cashier, staff.operator):
        assert error_code(client.get(f"{REPORT}?date_from={TODAY}&date_to={TODAY}", headers=who.headers)) == (403, "forbidden")
    backwards = client.get(f"{REPORT}?date_from={TODAY}&date_to=2020-01-01", headers=staff.owner.headers)
    assert error_code(backwards) == (422, "invalid_date_range")
    too_long = client.get(f"{REPORT}?date_from=2020-01-01&date_to={TODAY}", headers=staff.owner.headers)
    assert error_code(too_long) == (422, "invalid_date_range")
