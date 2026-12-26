"""A1: the admin money check.

Owner's decisions: staff money stays "awaiting admin check" until the
Owner/Admin has counted the cash and found each Mobile Money / bank payment.
The cashier hands over without counting; after a hand-over they take no more
cash until the check (MoMo / bank still allowed). An Owner/Admin's own
payments are checked when recorded. Payments from before the check began
count as checked. Differences are recorded with a note.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError

from backend.app.db.session import Database
from backend.app.models.cash_shift import CashShift
from backend.app.models.money_check import MoneyCheck, MoneyHandover, MoneySelfCheck
from backend.app.models.payment import Payment
from backend.app.services import money_check
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import (  # noqa: F401
    CASH_SHIFTS,
    MONEY,
    Staff,
    check_handover,
    error_code,
    hand_over,
    open_shift,
    staff,
)
from backend.tests.pricing_helpers import ok
from backend.tests.test_cash_shifts import current, take
from backend.tests.test_payments import printing, priced_order  # noqa: F401

TODAY_PATH = f"{MONEY}/days/"


def mine(client: TestClient, who: Any) -> dict[str, Any]:
    return ok(client.get(f"{MONEY}/mine", headers=who.headers))


def _state(database: Database, payment_id: str) -> str:
    with database.read() as session:
        payment = session.get(Payment, uuid.UUID(payment_id))
        assert payment is not None
        return money_check.states_of(session, [payment])[payment.id]


def _order_state(database: Database, order_id: str) -> str | None:
    with database.read() as session:
        return money_check.order_money_state(session, uuid.UUID(order_id))


def test_hand_over_then_the_admin_counts_and_accepts(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order_id = priced_order["id"]  # GH₵70.00, made by the cashier
    assert error_code(client.post(f"{MONEY}/handovers", json={}, headers=staff.cashier.headers)) == (
        409,
        "nothing_to_hand_over",
    )

    open_shift(client, staff.cashier, "10.00")
    cash = ok(take(client, staff.cashier, order_id, "cash", "20.00"), 201)["payments"][0]
    momo = ok(take(client, staff.cashier, order_id, "mobile_money", "10.00", transaction_id="MP100200"), 201)["payments"][1]
    assert _state(database, cash["id"]) == "not_handed_over"
    assert _order_state(database, order_id) == "awaiting_check"  # paid, but not confirmed

    # Blind: the cashier sees their MoMo, not the cash the drawer should hold.
    before = mine(client, staff.cashier)
    pending = before["pending"]
    assert (pending["has_cash_shift"], pending["cash_payments"], pending["expected_cash_pesewas"]) == (True, 1, None)
    assert [(p["id"], p["method"], p["transaction_id"]) for p in pending["payments"]] == [
        (momo["id"], "mobile_money", "MP100200")
    ]
    assert (before["waiting"], before["can_take_cash"]) == ([], True)

    handed = hand_over(client, staff.cashier)
    assert (handed["expected_cash_pesewas"], handed["has_cash_shift"], handed["cash_payments"]) == (None, True, 1)
    assert handed["momo_pesewas"] == 1000 and handed["check"] is None
    assert _state(database, cash["id"]) == "awaiting_check"
    assert details_of(audit_rows(database, "money.handed_over")[0])["expected_cash_pesewas"] == 3000

    # No more cash until the admin has checked; MoMo still goes through (into the next hand-over).
    assert error_code(take(client, staff.cashier, order_id, "cash", "5.00")) == (409, "money_handed_over")
    assert error_code(client.post(CASH_SHIFTS, json={"opening_float": "0.00"}, headers=staff.cashier.headers)) == (
        409,
        "money_handed_over",
    )
    later = ok(take(client, staff.cashier, order_id, "mobile_money", "5.00", transaction_id="MP100201"), 201)["payments"][2]
    waiting = mine(client, staff.cashier)
    assert waiting["can_take_cash"] is False
    assert [h["id"] for h in waiting["waiting"]] == [handed["id"]]
    assert [p["id"] for p in waiting["pending"]["payments"]] == [later["id"]]
    assert waiting["pending"]["has_cash_shift"] is False  # the handed-over shift is not handed over twice

    # The owner sees both: the hand-over waiting, and the MoMo still with the cashier.
    seen = ok(client.get(f"{MONEY}/overview", headers=staff.owner.headers))
    assert [h["id"] for h in seen["awaiting_check"]] == [handed["id"]]
    assert seen["awaiting_check"][0]["expected_cash_pesewas"] == 3000  # float 10 + cash 20
    assert seen["awaiting_pesewas"] == 3000  # cash 20 + MoMo 10 (the float is not takings)
    assert [(p["employee"]["id"], p["pending"]["momo_pesewas"]) for p in seen["not_handed_over"]] == [
        (str(staff.cashier.id), 500)
    ]

    # The check: every MoMo / bank payment ticked, cash counted, a note for any difference.
    url = f"{MONEY}/handovers/{handed['id']}/check"
    assert error_code(client.post(url, json={"counted_cash": "30.00", "items": []}, headers=staff.owner.headers)) == (
        422,
        "tick_every_payment",
    )
    items = [{"payment_id": momo["id"], "found": True}]
    assert error_code(client.post(url, json={"items": items}, headers=staff.owner.headers)) == (422, "count_required")
    short = {"counted_cash": "28.50", "items": items}
    assert error_code(client.post(url, json=short, headers=staff.owner.headers)) == (422, "note_required")
    assert error_code(client.post(url, json=short, headers=staff.cashier.headers)) == (403, "forbidden")
    doubled = {"counted_cash": "30.00", "items": items * 2}
    assert error_code(client.post(url, json=doubled, headers=staff.owner.headers)) == (422, "duplicate_payment")

    checked = ok(client.post(url, json={**short, "note": "GH₵1.50 short, cashier says change given"}, headers=staff.owner.headers))
    result = checked["check"]
    assert (result["counted_cash"], result["cash_difference"], result["missing"], result["shortfall"]) == (
        "28.50",
        "-1.50",
        "0.00",
        "1.50",
    )
    assert checked["payments"][1]["found"] is True
    assert _state(database, cash["id"]) == "checked" and _state(database, momo["id"]) == "checked"
    assert error_code(client.post(url, json={**short, "note": "again"}, headers=staff.owner.headers)) == (
        409,
        "already_checked",
    )

    # The count closed the cashier's shift, as counted by the owner.
    with database.read() as session:
        shift = session.scalar(select(CashShift).where(CashShift.employee_id == staff.cashier.id))
        assert shift is not None and shift.closed_at is not None
        assert (shift.counted_pesewas, shift.expected_pesewas, shift.difference_pesewas) == (2850, 3000, -150)
        assert shift.closed_by_employee_id == staff.owner.id
    audit = details_of(audit_rows(database, "money.checked")[0])
    assert (audit["cash_difference_pesewas"], audit["missing_pesewas"], audit["with_note"]) == (-150, 0, True)
    assert "note" not in audit  # the note stays in the check, not the log

    # The day is not accepted yet: the later MoMo is still with the cashier.
    day = ok(client.get(f"{TODAY_PATH}{checked['handed_at'][:10]}", headers=staff.owner.headers))
    assert (day["accepted"], day["payments"]) == (False, 3)
    person = day["people"][0]
    assert (person["checked_pesewas"], person["not_handed_over_pesewas"], person["cash_difference_pesewas"]) == (
        3000,
        500,
        -150,
    )

    # The cashier hands over the MoMo alone (no shift, no cash to count); the owner did not find it.
    second = hand_over(client, staff.cashier)
    assert (second["has_cash_shift"], second["expected_cash_pesewas"], second["momo_pesewas"]) == (False, None, 500)
    assert error_code(check_handover(client, staff.owner, second["id"], "1.00")) == (422, "no_cash")
    assert error_code(check_handover(client, staff.owner, second["id"], None, not_found=(later["id"],))) == (
        422,
        "note_required",
    )
    missing = ok(check_handover(client, staff.owner, second["id"], None, not_found=(later["id"],), note="Not in the MoMo statement"))
    assert (missing["check"]["missing_pesewas"], missing["check"]["shortfall_pesewas"]) == (500, 500)
    assert _state(database, later["id"]) == "not_found"
    assert _order_state(database, order_id) == "not_found"

    day = ok(client.get(f"{TODAY_PATH}{checked['handed_at'][:10]}", headers=staff.owner.headers))
    assert day["accepted"] is True and day["accepted_at"] is not None
    assert (day["people"][0]["not_found_pesewas"], day["people"][0]["missing_pesewas"]) == (500, 500)
    assert ok(client.get(f"{MONEY}/overview", headers=staff.owner.headers)) == {
        "not_handed_over": [],
        "not_handed_over_pesewas": 0,
        "awaiting_check": [],
        "awaiting_pesewas": 0,
    }

    # After the check the cashier starts a fresh shift and takes cash again.
    open_shift(client, staff.cashier, "5.00")
    assert mine(client, staff.cashier)["can_take_cash"] is True
    ok(take(client, staff.cashier, order_id, "cash", "1.00"), 201)


def test_the_admins_own_money_is_checked_when_recorded(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order_id = priced_order["id"]
    open_shift(client, staff.owner, "0.00")
    cash = ok(take(client, staff.owner, order_id, "cash", "70.00"), 201)["payments"][0]
    assert _state(database, cash["id"]) == "checked"
    assert _order_state(database, order_id) == "checked"
    assert error_code(client.post(f"{MONEY}/handovers", json={}, headers=staff.owner.headers)) == (409, "not_needed")
    assert ok(client.get(f"{MONEY}/overview", headers=staff.owner.headers))["not_handed_over"] == []
    # The owner closes their own shift the old way.
    shift = current(client, staff.owner)
    assert shift is not None
    ok(client.post(f"{CASH_SHIFTS}/{shift['id']}/close", json={"counted": "70.00"}, headers=staff.owner.headers))


def test_who_may_do_what(client: TestClient, staff: Staff, priced_order: dict[str, Any]) -> None:  # noqa: F811
    open_shift(client, staff.cashier, "10.00")
    for path in ("/overview", "/days/2026-01-01", f"/handovers/{uuid.uuid4()}"):
        assert error_code(client.get(f"{MONEY}{path}", headers=staff.cashier.headers)) == (403, "forbidden")
    # Operators take no money.
    assert error_code(client.get(f"{MONEY}/mine", headers=staff.operator.headers)) == (403, "forbidden")
    # A cashier hands over only their own money.
    for_owner = client.post(f"{MONEY}/handovers", json={"employee_id": str(staff.owner.id)}, headers=staff.cashier.headers)
    assert error_code(for_owner) == (403, "forbidden")
    # The owner can hand over for a cashier who left; unknown people are refused.
    unknown = client.post(f"{MONEY}/handovers", json={"employee_id": str(uuid.uuid4())}, headers=staff.owner.headers)
    assert error_code(unknown) == (404, "not_found")
    handed = hand_over(client, staff.owner, str(staff.cashier.id))
    assert handed["handed_by"]["id"] == str(staff.owner.id) and handed["expected_cash_pesewas"] == 1000
    assert error_code(client.get(f"{MONEY}/handovers/{uuid.uuid4()}", headers=staff.owner.headers)) == (404, "not_found")
    # Bad input.
    url = f"{MONEY}/handovers/{handed['id']}/check"
    for body in ({"counted_cash": "-1"}, {"counted_cash": "1.234"}, {"counted_cash": 10}, {"extra": 1}):
        assert client.post(url, json=body, headers=staff.owner.headers).status_code == 422, body


def test_payments_from_before_the_check_count_as_checked(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    momo = ok(take(client, staff.cashier, priced_order["id"], "mobile_money", "5.00", transaction_id="MP900"), 201)
    payment_id = momo["payments"][0]["id"]
    with database.transaction() as session:
        start = money_check.started_at(session)
    # Make an old payment (before the check began) straight in the database.
    old = uuid.uuid4()
    with database.transaction() as session:
        session.execute(
            text(
                "INSERT INTO payments (id, order_id, employee_id, method, received_pesewas, change_pesewas,"
                " applied_pesewas, balance_after_pesewas, receipt_number, idempotency_key, created_at,"
                " transaction_id, cash_shift_id)"
                " SELECT :id, order_id, employee_id, method, received_pesewas, change_pesewas, applied_pesewas,"
                " balance_after_pesewas, receipt_number || '-OLD', :key, :at, 'MP-OLD', NULL FROM payments WHERE id = :src"
            ),
            {"id": old.hex, "key": uuid.uuid4().hex, "at": "2000-01-01 00:00:00.000000", "src": uuid.UUID(payment_id).hex},
        )
    assert start.year >= 2026
    assert _state(database, str(old)) == "checked"
    assert [p["id"] for p in mine(client, staff.cashier)["pending"]["payments"]] == [payment_id]


def test_the_database_keeps_the_check_honest(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order_id = priced_order["id"]
    open_shift(client, staff.cashier, "5.00")
    cash = ok(take(client, staff.cashier, order_id, "cash", "1.00"), 201)["payments"][0]
    momo = ok(take(client, staff.cashier, order_id, "mobile_money", "1.00", transaction_id="MM7001"), 201)["payments"][1]
    shift = current(client, staff.cashier)
    assert shift is not None
    open_shift(client, staff.owner, "0.00")
    owner_cash = ok(take(client, staff.owner, order_id, "cash", "1.00"), 201)["payments"][2]
    owner_shift = current(client, staff.owner)
    assert owner_shift is not None

    def refused(sql: str, **values: Any) -> None:
        with pytest.raises(IntegrityError):
            with database.transaction() as session:
                session.execute(text(sql), values)

    hx = lambda value: uuid.UUID(value).hex  # noqa: E731
    now = "2030-01-01 00:00:00.000000"
    insert_handover = (
        "INSERT INTO money_handovers (id, employee_id, handed_at, handed_by_employee_id, cash_shift_id,"
        " opening_float_pesewas, cash_pesewas, expected_cash_pesewas, momo_pesewas, bank_pesewas, payments)"
        " VALUES (:id, :emp, :at, :emp, :shift, :float, 0, :float, 0, 0, 0)"
    )
    # Someone else's shift, a wrong float, and the expected sum not adding up.
    refused(insert_handover, id=uuid.uuid4().hex, emp=staff.cashier.id.hex, at=now, shift=hx(owner_shift["id"]), float=0)
    refused(insert_handover, id=uuid.uuid4().hex, emp=staff.cashier.id.hex, at=now, shift=hx(shift["id"]), float=1)
    refused(insert_handover.replace(":float, 0, 0, 0)", "999, 0, 0, 0)"), id=uuid.uuid4().hex, emp=staff.cashier.id.hex, at=now, shift=hx(shift["id"]), float=500)

    handed = hand_over(client, staff.cashier)
    handover_hex = hx(handed["id"])
    link = "INSERT INTO money_handover_payments (id, handover_id, payment_id) VALUES (:id, :h, :p)"
    # The owner's (self-checked) payment cannot be put in the cashier's hand-over.
    refused(link, id=uuid.uuid4().hex, h=handover_hex, p=hx(owner_cash["id"]))
    # A handed-over payment cannot be self-checked.
    refused(
        "INSERT INTO money_self_checks (id, payment_id, checked_at) VALUES (:id, :p, :at)",
        id=uuid.uuid4().hex,
        p=hx(cash["id"]),
        at=now,
    )
    # Cash cannot go into the handed-over shift, even straight into the database.
    refused(
        "INSERT INTO payments (id, order_id, employee_id, method, received_pesewas, change_pesewas, applied_pesewas,"
        " balance_after_pesewas, receipt_number, idempotency_key, created_at, transaction_id, cash_shift_id)"
        " SELECT :id, order_id, employee_id, method, received_pesewas, change_pesewas, applied_pesewas,"
        " balance_after_pesewas, receipt_number || '-X', :key, created_at, NULL, cash_shift_id FROM payments WHERE id = :src",
        id=uuid.uuid4().hex,
        key=uuid.uuid4().hex,
        src=hx(cash["id"]),
    )
    check_sql = (
        "INSERT INTO money_checks (id, handover_id, checked_at, checked_by_employee_id, counted_cash_pesewas,"
        " cash_difference_pesewas, missing_pesewas, note) VALUES (:id, :h, :at, :by, :counted, :diff, 0, :note)"
    )
    # The cashier cannot check their own money; the difference must be counted - expected; no count without... a count.
    refused(check_sql, id=uuid.uuid4().hex, h=handover_hex, at=now, by=staff.cashier.id.hex, counted=600, diff=0, note=None)
    refused(check_sql, id=uuid.uuid4().hex, h=handover_hex, at=now, by=staff.owner.id.hex, counted=500, diff=0, note="wrong sum")
    refused(check_sql, id=uuid.uuid4().hex, h=handover_hex, at=now, by=staff.owner.id.hex, counted=None, diff=None, note=None)
    # A difference without a note.
    refused(check_sql, id=uuid.uuid4().hex, h=handover_hex, at=now, by=staff.owner.id.hex, counted=500, diff=-100, note=None)

    checked = ok(check_handover(client, staff.owner, handed["id"], "6.00"))
    with database.read() as session:
        check_hex = session.scalar(select(MoneyCheck.id).where(MoneyCheck.handover_id == uuid.UUID(handed["id"])))
    assert check_hex is not None and checked["check"]["cash_difference"] == "0.00"
    # A check item is a MoMo / bank payment of that hand-over (not cash).
    refused(
        "INSERT INTO money_check_items (id, check_id, payment_id, found) VALUES (:id, :c, :p, 1)",
        id=uuid.uuid4().hex,
        c=check_hex.hex,
        p=hx(cash["id"]),
    )
    assert momo["id"] in [p["id"] for p in checked["payments"]]

    # Nothing in the money check ever changes or goes away.
    for statement in (
        update(MoneyHandover).values(cash_pesewas=0),
        delete(MoneyHandover),
        update(MoneyCheck).values(note="changed later"),
        delete(MoneyCheck),
        delete(MoneySelfCheck),
        text("UPDATE money_check_start SET started_at = '2000-01-01 00:00:00.000000'"),
        text("DELETE FROM money_handover_payments"),
        text("UPDATE money_check_items SET found = 0"),
    ):
        with pytest.raises(IntegrityError):
            with database.transaction() as session:
                session.execute(statement)


def test_orders_and_payments_show_the_money_state(
    client: TestClient, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    """A2: the order and its payments say whether the admin has checked the money."""
    order_id = priced_order["id"]
    order_url = f"/api/v1/orders/{order_id}"
    history_url = f"/api/v1/payments/orders/{order_id}"
    assert ok(client.get(history_url, headers=staff.cashier.headers))["money_state"] is None
    assert ok(client.get(order_url, headers=staff.cashier.headers))["progress"]["money_state"] is None

    ok(take(client, staff.cashier, order_id, "mobile_money", "70.00", transaction_id="MP555"), 201)
    history = ok(client.get(history_url, headers=staff.cashier.headers))
    assert (history["money_state"], history["payments"][0]["money_state"]) == ("awaiting_check", "not_handed_over")
    progress = ok(client.get(order_url, headers=staff.cashier.headers))["progress"]
    assert (progress["fully_paid"], progress["money_state"]) == (True, "awaiting_check")
    # Operators see that it is paid, not the money (as with the amounts).
    operator_view = ok(client.get(order_url, headers=staff.operator.headers))["progress"]
    assert operator_view["fully_paid"] is True and "money_state" not in operator_view

    handed = hand_over(client, staff.cashier)
    assert ok(client.get(history_url, headers=staff.cashier.headers))["payments"][0]["money_state"] == "awaiting_check"
    ok(check_handover(client, staff.owner, handed["id"], None))
    history = ok(client.get(history_url, headers=staff.cashier.headers))
    assert (history["money_state"], history["payments"][0]["money_state"]) == ("checked", "checked")
    assert ok(client.get(order_url, headers=staff.cashier.headers))["progress"]["money_state"] == "checked"

    assert (mine(client, staff.cashier)["checks_own_money"], mine(client, staff.owner)["checks_own_money"]) == (False, True)


def test_the_dashboard_and_reports_show_the_money_check(
    client: TestClient, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    """A3: the owner's dashboard line, the staff report's columns and the period's money by state."""
    from datetime import UTC, datetime

    today = datetime.now(UTC).date().isoformat()
    order_id = priced_order["id"]
    dashboard = "/api/v1/dashboard/today"
    assert ok(client.get(dashboard, headers=staff.cashier.headers))["money_check"] is None
    empty = ok(client.get(dashboard, headers=staff.owner.headers))["money_check"]
    assert (empty["awaiting_handovers"], empty["people_holding"], empty["oldest_at"]) == (0, 0, None)

    open_shift(client, staff.cashier, "10.00")
    ok(take(client, staff.cashier, order_id, "cash", "20.00"), 201)
    momo = ok(take(client, staff.cashier, order_id, "mobile_money", "10.00", transaction_id="MP777"), 201)["payments"][1]
    holding = ok(client.get(dashboard, headers=staff.owner.headers))["money_check"]
    assert (holding["people_holding"], holding["held_pesewas"], holding["awaiting_handovers"]) == (1, 3000, 0)
    assert holding["oldest_at"] is not None

    handed = hand_over(client, staff.cashier)
    waiting = ok(client.get(dashboard, headers=staff.owner.headers))["money_check"]
    assert (waiting["awaiting_handovers"], waiting["awaiting_pesewas"], waiting["people_holding"]) == (1, 3000, 0)

    summary = ok(client.get(f"/api/v1/reports/summary?date_from={today}&date_to={today}", headers=staff.owner.headers))
    assert summary["money_states"] == {"checked": 0, "not_found": 0, "awaiting_check": 3000, "not_handed_over": 0}

    # GH₵2.00 short in the drawer and the MoMo not found: GH₵12.00 short in all.
    ok(check_handover(client, staff.owner, handed["id"], "28.00", not_found=(momo["id"],), note="Short and MoMo missing"))
    report = ok(client.get(f"/api/v1/reports/staff?date_from={today}&date_to={today}", headers=staff.owner.headers))
    cashier = next(p for p in report["people"] if p["employee"]["id"] == str(staff.cashier.id))
    assert (cashier["checked_pesewas"], cashier["not_found_pesewas"], cashier["awaiting_pesewas"]) == (2000, 1000, 0)
    assert (cashier["handovers"], cashier["shortfall_pesewas"], cashier["momo_not_found_pesewas"]) == (1, 1200, 1000)
    assert [(m["transaction_id"], m["money_state"]) for m in report["momo"]] == [("MP777", "not_found")]
    summary = ok(client.get(f"/api/v1/reports/summary?date_from={today}&date_to={today}", headers=staff.owner.headers))
    assert (summary["money_states"]["checked"], summary["money_states"]["not_found"]) == (2000, 1000)
    assert ok(client.get(dashboard, headers=staff.owner.headers))["money_check"]["awaiting_handovers"] == 0
