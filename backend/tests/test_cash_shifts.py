"""T4: cash shifts (count the drawer in and out) and MoMo transaction IDs.

A1 (admin money check): staff no longer close their own shift; they hand
over and the admin's count closes it (test_money_check.py). Only an
Owner/Admin closes a shift here, and only their own."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, text, update
from sqlalchemy.exc import IntegrityError

from backend.app.db.session import Database
from backend.app.models.cash_shift import CashShift
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import (  # noqa: F401
    CASH_SHIFTS,
    Staff,
    check_handover,
    error_code,
    hand_over,
    momo_id,
    open_shift,
    staff,
)
from backend.tests.pricing_helpers import ok
from backend.tests.test_payments import PAYMENTS, printing, priced_order  # noqa: F401


def take(client: TestClient, who: Any, order_id: str, method: str, amount: str, **extra: Any):
    body = {"method": method, "amount": amount, "idempotency_key": str(uuid.uuid4()), **extra}
    return client.post(f"{PAYMENTS}/orders/{order_id}", json=body, headers=who.headers)


def current(client: TestClient, who: Any) -> dict[str, Any] | None:
    return ok(client.get(f"{CASH_SHIFTS}/current", headers=who.headers))["shift"]


def close(client: TestClient, who: Any, shift_id: str, counted: str, note: str | None = None):
    body: dict[str, Any] = {"counted": counted}
    if note is not None:
        body["note"] = note
    return client.post(f"{CASH_SHIFTS}/{shift_id}/close", json=body, headers=who.headers)


def test_cash_needs_a_shift_and_the_close_out_shows_the_difference(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order_id = priced_order["id"]  # GH₵70.00
    assert error_code(take(client, staff.cashier, order_id, "cash", "10.00")) == (409, "shift_required")
    assert current(client, staff.cashier) is None

    started = client.post(CASH_SHIFTS, json={"opening_float": "50.00"}, headers=staff.cashier.headers)
    assert started.status_code == 201, started.text
    shift = started.json()
    # Blind count: the cashier does not see what the drawer should hold until they have counted it.
    assert (shift["opening_float"], shift["expected"], shift["cash_taken"], shift["closed_at"]) == ("50.00", None, None, None)
    again = client.post(CASH_SHIFTS, json={"opening_float": "1.00"}, headers=staff.cashier.headers)
    assert error_code(again) == (409, "shift_open")

    # GH₵20 handed over, GH₵20 kept; then GH₵60 for the GH₵50 left, GH₵10 change: GH₵70 kept.
    assert take(client, staff.cashier, order_id, "cash", "20.00").status_code == 201
    paid = ok(take(client, staff.cashier, order_id, "cash", "60.00"), 201)
    assert all(payment["transaction_id"] is None for payment in paid["payments"])
    now = current(client, staff.cashier)
    assert now is not None
    assert (now["cash_taken"], now["cash_payments"], now["expected"]) == (None, 2, None)
    # The owner sees it while the shift is open.
    seen = ok(client.get(CASH_SHIFTS, headers=staff.owner.headers))["shifts"][0]
    assert (seen["cash_taken"], seen["cash_payments"], seen["expected"]) == ("70.00", 2, "120.00")

    # A1: the cashier does not close (or count): they hand over, and the admin's count closes it.
    assert error_code(close(client, staff.cashier, shift["id"], "117.50")) == (403, "hand_over_instead")
    assert current(client, staff.cashier) is not None

    # The owner counts their own drawer and closes it. Their drawer is GH₵2.50 short.
    open_shift(client, staff.owner, "50.00")
    owner_shift = current(client, staff.owner)
    assert owner_shift is not None
    # The owner sees their own expected cash (they are the one who counts).
    assert (owner_shift["cash_taken"], owner_shift["expected"]) == ("0.00", "50.00")
    closed = ok(close(client, staff.owner, owner_shift["id"], "47.50"))
    assert (closed["expected"], closed["counted"], closed["difference"]) == ("50.00", "47.50", "-2.50")
    assert closed["difference_pesewas"] == -250
    assert closed["closed_by"]["id"] == closed["employee"]["id"]
    assert current(client, staff.owner) is None
    assert error_code(close(client, staff.owner, owner_shift["id"], "47.50")) == (409, "shift_closed")

    assert [row.action for row in audit_rows(database) if row.action.startswith("cash_shift.")] == [
        "cash_shift.started",
        "cash_shift.started",
        "cash_shift.closed",
    ]
    closed_details = details_of(audit_rows(database, "cash_shift.closed")[0])
    assert closed_details["difference_pesewas"] == -250
    assert closed_details["closed_for_someone_else"] is False

    # A new shift starts from zero.
    open_shift(client, staff.owner, "10.00")
    fresh = current(client, staff.owner)
    assert fresh is not None and (fresh["opening_float"], fresh["cash_payments"], fresh["expected"]) == ("10.00", 0, "10.00")


def test_only_the_money_check_closes_someone_elses_shift(
    client: TestClient, staff: Staff  # noqa: F811
) -> None:
    open_shift(client, staff.cashier, "20.00")
    shift = current(client, staff.cashier)
    assert shift is not None

    # Operators take no money; cashiers cannot list everyone's shifts.
    assert error_code(close(client, staff.operator, shift["id"], "20.00")) == (403, "forbidden")
    assert error_code(client.get(CASH_SHIFTS, headers=staff.cashier.headers)) == (403, "forbidden")

    listed = ok(client.get(f"{CASH_SHIFTS}?open_only=true", headers=staff.owner.headers))["shifts"]
    assert [row["id"] for row in listed] == [shift["id"]]

    # The owner no longer closes it here, even with a note: they hand over for the cashier and check.
    refused = close(client, staff.owner, shift["id"], "20.00", note="Cashier left without closing")
    assert error_code(refused) == (409, "check_instead")
    handover = hand_over(client, staff.owner, shift["employee"]["id"])
    assert handover["handed_by"]["id"] != handover["employee"]["id"]
    ok(check_handover(client, staff.owner, handover["id"], "20.00"))
    closed = ok(client.get(f"{CASH_SHIFTS}?open_only=false", headers=staff.owner.headers))["shifts"][0]
    assert (closed["id"], closed["difference"], closed["counted"]) == (shift["id"], "0.00", "20.00")
    assert closed["closed_by"]["id"] != closed["employee"]["id"]


def test_bad_amounts_are_refused(client: TestClient, staff: Staff) -> None:  # noqa: F811
    for bad in ("-1", "1.234", "abc", "1e3"):
        response = client.post(CASH_SHIFTS, json={"opening_float": bad}, headers=staff.cashier.headers)
        assert response.status_code == 422, (bad, response.text)
    assert error_code(client.post(CASH_SHIFTS, json={"opening_float": 5}, headers=staff.cashier.headers))[0] == 422


def test_mobile_money_needs_a_unique_transaction_id(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order_id = priced_order["id"]
    assert error_code(take(client, staff.cashier, order_id, "mobile_money", "5.00")) == (422, "transaction_id_required")
    assert error_code(take(client, staff.cashier, order_id, "mobile_money", "5.00", transaction_id="ab")) == (
        422,
        "invalid_transaction_id",
    )
    assert error_code(take(client, staff.cashier, order_id, "mobile_money", "5.00", transaction_id="12/34/56")) == (
        422,
        "invalid_transaction_id",
    )

    # Typed with spaces and small letters: kept without spaces, in capitals. No shift needed.
    paid = ok(take(client, staff.cashier, order_id, "mobile_money", "5.00", transaction_id=" mp2412 24.1234 "), 201)
    assert paid["payments"][0]["transaction_id"] == "MP241224.1234"
    assert details_of(audit_rows(database, "payment.recorded")[0])["transaction_id"] == "MP241224.1234"
    receipt = ok(client.post(f"{PAYMENTS}/{paid['payments'][0]['id']}/receipt", headers=staff.cashier.headers))
    assert receipt["transaction_id"] == "MP241224.1234"  # printed on the customer's receipt

    # The same ID again, even typed differently and by someone else, is refused.
    reused = take(client, staff.owner, order_id, "mobile_money", "5.00", transaction_id="mp241224.1234")
    assert error_code(reused) == (409, "transaction_id_used")

    # Cash has no ID; a bank transfer may carry its reference.
    open_shift(client, staff.cashier)
    assert error_code(take(client, staff.cashier, order_id, "cash", "1.00", transaction_id=momo_id())) == (
        422,
        "invalid_transaction_id",
    )
    bank = ok(take(client, staff.cashier, order_id, "bank_transfer", "1.00", transaction_id="ref-778"), 201)
    assert bank["payments"][-1]["transaction_id"] == "REF-778"
    assert ok(take(client, staff.cashier, order_id, "bank_transfer", "1.00"), 201)["payments"][-1]["transaction_id"] is None


def _copy_payment(session: Any, source_id: str, **changes: Any) -> None:
    """Insert a copy of a payment row straight into the database, with changes."""
    values = {"method": None, "transaction_id": None, "cash_shift_id": None, **changes}
    session.execute(
        text(
            "INSERT INTO payments (id, order_id, employee_id, method, received_pesewas, change_pesewas,"
            " applied_pesewas, balance_after_pesewas, receipt_number, idempotency_key, created_at,"
            " transaction_id, cash_shift_id)"
            " SELECT :id, order_id, employee_id, COALESCE(:method, method), received_pesewas, change_pesewas,"
            " applied_pesewas, balance_after_pesewas, receipt_number || '-X', :key, created_at,"
            " :transaction_id, :cash_shift_id FROM payments WHERE id = :source"
        ),
        {"id": uuid.uuid4().hex, "key": uuid.uuid4().hex, "source": source_id, **values},
    )


def test_the_database_enforces_shifts_and_ids_and_keeps_closed_shifts(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order_id = priced_order["id"]
    open_shift(client, staff.cashier, "5.00")
    cash = ok(take(client, staff.cashier, order_id, "cash", "1.00"), 201)["payments"][0]
    momo = ok(take(client, staff.cashier, order_id, "mobile_money", "1.00", transaction_id="MM0001"), 201)["payments"][1]
    shift = current(client, staff.cashier)
    assert shift is not None
    cash_id, momo_id_ = uuid.UUID(cash["id"]).hex, uuid.UUID(momo["id"]).hex
    shift_hex = uuid.UUID(shift["id"]).hex

    refusals = [
        {"source_id": momo_id_},  # MoMo without an ID
        {"source_id": cash_id},  # cash without a shift
        {"source_id": momo_id_, "transaction_id": "MM0002", "cash_shift_id": shift_hex},  # MoMo in a shift
        {"source_id": momo_id_, "transaction_id": "MM0001"},  # the same ID twice
    ]
    # The copy itself is accepted when it breaks none of the rules (so the refusals below are these rules).
    with database.transaction() as session:
        _copy_payment(session, momo_id_, transaction_id="MM0003")
    for case in refusals:
        with pytest.raises(IntegrityError):
            with database.transaction() as session:
                _copy_payment(session, **case)

    # Cash on someone else's shift is refused too.
    open_shift(client, staff.owner)
    owner_shift = current(client, staff.owner)
    assert owner_shift is not None
    with pytest.raises(IntegrityError):
        with database.transaction() as session:
            _copy_payment(session, cash_id, cash_shift_id=uuid.UUID(owner_shift["id"]).hex)

    # A1: the cashier hands over; the admin counts GH₵6.00 (float 5 + cash 1), which closes the shift.
    ok(check_handover(client, staff.owner, hand_over(client, staff.cashier)["id"], "6.00"))
    shift_id = uuid.UUID(shift["id"])
    for statement in (
        update(CashShift).where(CashShift.id == shift_id).values(counted_pesewas=99999),
        update(CashShift).where(CashShift.id == shift_id).values(closed_at=None),
        delete(CashShift).where(CashShift.id == shift_id),
    ):
        with pytest.raises(IntegrityError):
            with database.transaction() as session:
                session.execute(statement)
    # A closed shift no longer takes cash, even straight into the database.
    with pytest.raises(IntegrityError):
        with database.transaction() as session:
            _copy_payment(session, cash_id, cash_shift_id=shift_hex)
