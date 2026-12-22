"""C1: walk-in and phone orders add the customer automatically, never twice.

A counter walk-in typed with a name and phone, or a phone (portal) order when
staff accept it, becomes a customer record. The next order from the same
person (same phone AND same name, spaces and capitals ignored) uses that
customer as it is. Phones may be shared (owner's Phase 5 rule), so the same
phone with another name is another customer.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.app.db.session import Database
from backend.app.models.customer import Customer
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import CUSTOMERS, ORDERS, Staff, error_code, events, new_customer, post_order, staff  # noqa: F401
from backend.tests.portal_helpers import NAME, PHONE, key, portal, submitted  # noqa: F401
from backend.tests.portal_helpers import printing as portal_prices  # noqa: F401
from backend.tests.pricing_helpers import ok


def _customers(database: Database) -> list[tuple[str, str]]:
    with database.read() as session:
        return [(c.full_name, c.phone) for c in session.scalars(select(Customer).order_by(Customer.created_at))]


def _count(database: Database) -> int:
    with database.read() as session:
        return int(session.scalar(select(func.count()).select_from(Customer)) or 0)


def test_a_walk_in_with_a_phone_becomes_a_customer(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    order = ok(post_order(client, staff.cashier, walk_in_name="  Kwame   Boateng ", walk_in_phone="020 444 5566"), 201)
    assert order["customer"]["full_name"] == "Kwame Boateng"
    assert order.get("walk_in_name") is None
    assert _customers(database) == [("Kwame Boateng", "020 444 5566")]
    (row,) = audit_rows(database, "customer.created")
    assert details_of(row) == {"from_order": True}
    created = [e for e in events(database, order["id"]) if e.event_type == "created"][0]
    assert '"customer_added":true' in (created.details or "").replace(" ", "")


def test_the_same_person_again_is_not_added_twice(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    first = ok(post_order(client, staff.cashier, walk_in_name="Kwame Boateng", walk_in_phone="020 444 5566"), 201)
    again = ok(post_order(client, staff.cashier, walk_in_name="kwame  BOATENG", walk_in_phone="+233 20 444 5566"), 201)
    assert again["customer"]["id"] == first["customer"]["id"]
    assert _count(database) == 1
    # Used as it is: the record keeps the name and phone as first typed.
    assert _customers(database) == [("Kwame Boateng", "020 444 5566")]

    # The same (shared) phone with another name is another person.
    sister = ok(post_order(client, staff.cashier, walk_in_name="Akosua Boateng", walk_in_phone="020 444 5566"), 201)
    assert sister["customer"]["id"] != first["customer"]["id"]
    assert _count(database) == 2

    # A customer added by hand is found too.
    existing = new_customer(client, staff.cashier, "Efua Mensah", "027 111 2222")
    found = ok(post_order(client, staff.cashier, walk_in_name="Efua Mensah", walk_in_phone="027 111 2222"), 201)
    assert found["customer"]["id"] == existing
    assert _count(database) == 3


def test_walk_ins_without_a_phone_stay_walk_ins(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    order = ok(post_order(client, staff.cashier, walk_in_name="Yaw"), 201)
    assert order.get("customer") is None and order["walk_in_name"] == "Yaw"
    assert ok(post_order(client, staff.cashier), 201).get("customer") is None
    assert _count(database) == 0


def test_bad_walk_in_phones_are_refused(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    assert error_code(post_order(client, staff.cashier, walk_in_phone="020 444 5566")) == (422, "walk_in_name_required")
    assert error_code(post_order(client, staff.cashier, walk_in_name="Kwame", walk_in_phone="12")) == (422, "invalid_walk_in_phone")
    someone = new_customer(client, staff.cashier)
    assert error_code(post_order(client, staff.cashier, customer_id=someone, walk_in_phone="020 444 5566")) == (
        422,
        "walk_in_phone_with_customer",
    )
    assert _count(database) == 1


def _accept_newest(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    summaries = ok(client.get(ORDERS, params={"source": "portal", "awaiting_acceptance": "true"}, headers=staff.cashier.headers))
    [waiting] = summaries["orders"]
    order = ok(client.get(f"{ORDERS}/{waiting['id']}", headers=staff.cashier.headers))
    assert order.get("customer") is None and order["walk_in_name"] == NAME
    return ok(client.post(f"{ORDERS}/{order['id']}/accept", json={"version": order["version"]}, headers=staff.cashier.headers))


def test_phone_orders_become_customers_when_accepted(
    client: TestClient, staff: Staff, database: Database, portal: Any, key: str, portal_prices: Any  # noqa: F811
) -> None:
    submitted(portal, key, h.pdf_bytes(1))
    assert _count(database) == 0, "sending from a phone alone never adds a customer"
    first = _accept_newest(client, staff)
    assert first["customer"]["full_name"] == NAME
    assert _customers(database) == [(NAME, PHONE)]

    # The same person orders again from their phone: matched, not added.
    submitted(portal, key, h.pdf_bytes(1))
    second = _accept_newest(client, staff)
    assert second["customer"]["id"] == first["customer"]["id"]
    assert _count(database) == 1
    assert len(audit_rows(database, "customer.created")) == 1
