"""Who sees which orders, list filters and search, access control and database safeguards."""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import exc, text, update

from backend.app.auth.sessions import authenticate
from backend.app.db.startup import EXIT_DATABASE_UNUSABLE, DatabaseStartupError, prepare_database
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.services import orders as order_service
from backend.tests.auth_helpers import STAFF_PASSWORD, audit_rows, details_of, login_token
from backend.tests.conftest import AUTH_HEADERS, FrozenClock
from backend.tests.order_helpers import (  # noqa: F401
    CUSTOMERS,
    ORDERS,
    Person,
    Staff,
    error_code,
    events,
    get,
    moved,
    new_customer,
    new_order,
    skip_complete_rule,
    staff,
)

# These tests are about status moves, not G5's "printed and fully paid" rule.
pytestmark = pytest.mark.usefixtures("skip_complete_rule")


def _list(client: TestClient, who: Person, **params: Any) -> dict[str, Any]:
    response = client.get(ORDERS, params=params, headers=who.headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return dict(response.json())


def _numbers(listing: dict[str, Any]) -> list[str]:
    return [o["order_number"][-6:] for o in listing["orders"]]


def _cancel(client: TestClient, who: Person, order: dict[str, Any]) -> dict[str, Any]:
    response = client.post(
        f"{ORDERS}/{order['id']}/cancel", json={"version": order["version"], "reason": "Not needed"}, headers=who.headers
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _collect(client: TestClient, who: Person, order: dict[str, Any]) -> dict[str, Any]:
    for step in ("in_progress", "ready_for_pickup", "collected"):
        order = moved(client, who, order, step)
    return order


# --- operators see open orders only -------------------------------------------------------------------


def test_operator_sees_open_orders_only(client: TestClient, staff: Staff) -> None:
    open_order = new_order(client, staff.cashier)  # 000001
    cancelled = _cancel(client, staff.cashier, new_order(client, staff.cashier))  # 000002
    collected = _collect(client, staff.cashier, new_order(client, staff.cashier))  # 000003

    assert sorted(_numbers(_list(client, staff.cashier))) == ["000001", "000002", "000003"]
    listing = _list(client, staff.operator)
    assert (_numbers(listing), listing["total"]) == (["000001"], 1)
    assert _list(client, staff.operator, status="cancelled")["orders"] == []
    assert _numbers(_list(client, staff.operator, status=["received", "collected"])) == ["000001"]

    assert get(client, staff.operator, open_order).status_code == 200
    for closed in (cancelled, collected):
        assert error_code(get(client, staff.operator, closed)) == (404, "not_found")
        history = client.get(f"{ORDERS}/{closed['id']}/history", headers=staff.operator.headers)
        assert error_code(history) == (404, "not_found")
        assert get(client, staff.cashier, closed).status_code == 200


def test_operator_sees_names_but_not_phones(client: TestClient, staff: Staff) -> None:
    customer_id = new_customer(client, staff.cashier)
    order = new_order(client, staff.cashier, customer_id=customer_id)
    for view in (get(client, staff.operator, order).json(), _list(client, staff.operator)["orders"][0]):
        assert view["customer"] == {"id": customer_id, "full_name": "Ama Owusu", "phone": None, "is_active": True}
    assert get(client, staff.cashier, order).json()["customer"]["phone"] == "024 123 4567"
    assert _list(client, staff.cashier)["orders"][0]["customer"]["phone"] == "024 123 4567"


# --- filters, sorting and paging -------------------------------------------------------------------------


def test_summary_counts_active_lines_only(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    client.post(
        f"{ORDERS}/{order['id']}/lines/{order['lines'][0]['id']}/remove", json={"version": 1}, headers=staff.cashier.headers
    )
    summary = _list(client, staff.cashier)["orders"][0]
    assert (summary["line_count"], summary["total_copies"], summary["version"]) == (1, 1, 2)


def test_filters(client: TestClient, frozen_clock: FrozenClock, staff: Staff) -> None:
    ama = new_customer(client, staff.cashier)
    kojo = new_customer(client, staff.cashier, full_name="Kojo Boateng", phone="020 555 0000")
    new_order(client, staff.cashier, customer_id=ama, is_urgent=True)  # 000001
    new_order(client, staff.cashier, customer_id=kojo, due_date="2026-12-15")  # 000002
    moved(client, staff.operator, new_order(client, staff.cashier, due_date="2026-12-20"), "in_progress")  # 000003

    assert _numbers(_list(client, staff.cashier, urgent=True)) == ["000001"]
    assert sorted(_numbers(_list(client, staff.cashier, urgent=False))) == ["000002", "000003"]
    assert _numbers(_list(client, staff.cashier, status="in_progress")) == ["000003"]
    assert _numbers(_list(client, staff.cashier, due_before="2026-12-16")) == ["000002"]
    assert sorted(_numbers(_list(client, staff.cashier, due_before="2026-12-31"))) == ["000002", "000003"]
    assert _numbers(_list(client, staff.cashier, customer_id=kojo)) == ["000002"]
    for bad in ({"status": "lost"}, {"sort": "price"}, {"limit": 0}, {"limit": 101}, {"offset": -1}, {"due_before": "soon"}):
        response = client.get(ORDERS, params=bad, headers=staff.cashier.headers)
        assert error_code(response) == (422, "validation_error"), bad


def test_sorting_and_paging(client: TestClient, frozen_clock: FrozenClock, staff: Staff) -> None:
    for body in (
        {"due_date": "2026-12-20"},  # 000001
        {"is_urgent": True},  # 000002
        {"due_date": "2026-12-16"},  # 000003
        {},  # 000004
    ):
        new_order(client, staff.cashier, **body)
        frozen_clock.advance(minutes=1)

    assert _numbers(_list(client, staff.cashier)) == ["000004", "000003", "000002", "000001"]
    # Urgent first, then the nearest collection date, then orders without one.
    assert _numbers(_list(client, staff.cashier, sort="due")) == ["000002", "000003", "000001", "000004"]
    page = _list(client, staff.cashier, limit=2, offset=1)
    assert (_numbers(page), page["total"], page["limit"], page["offset"]) == (["000003", "000002"], 4, 2, 1)
    assert _list(client, staff.cashier, offset=10)["orders"] == []


# --- search -----------------------------------------------------------------------------------------------


def test_search(client: TestClient, staff: Staff) -> None:
    ama = new_customer(client, staff.cashier)
    new_order(client, staff.cashier, customer_id=ama)  # 000001
    new_order(client, staff.cashier, walk_in_name="Yaw Darko")  # 000002
    new_order(client, staff.cashier)  # 000003

    assert _numbers(_list(client, staff.cashier, q="owusu")) == ["000001"]
    assert _numbers(_list(client, staff.cashier, q="  darko ")) == ["000002"]
    assert _numbers(_list(client, staff.cashier, q="3")) == ["000003"]
    assert _numbers(_list(client, staff.cashier, q="000002")) == ["000002"]
    assert _numbers(_list(client, staff.cashier, q="pf-2026-faya-000003")) == ["000003"]
    assert _numbers(_list(client, staff.cashier, q="%")) == []
    assert _numbers(_list(client, staff.cashier, q="_")) == []

    # Phone search: cashiers yes, operators no (they cannot see phone numbers).
    assert _numbers(_list(client, staff.cashier, q="0241234567")) == ["000001"]
    assert _numbers(_list(client, staff.cashier, q="123 45")) == ["000001"]
    assert _list(client, staff.operator, q="0241234567")["orders"] == []
    assert _list(client, staff.operator, q="123 45")["orders"] == []
    assert _numbers(_list(client, staff.operator, q="Ama")) == ["000001"]

    too_long = client.get(ORDERS, params={"q": "x" * 101}, headers=staff.cashier.headers)
    assert error_code(too_long) == (422, "validation_error")


# --- a customer's order history ----------------------------------------------------------------------------


def test_customer_order_history(client: TestClient, staff: Staff) -> None:
    ama = new_customer(client, staff.cashier)
    other = new_customer(client, staff.cashier, full_name="Kojo Boateng", phone="020 555 0000")
    _cancel(client, staff.cashier, new_order(client, staff.cashier, customer_id=ama))
    new_order(client, staff.cashier, customer_id=ama)
    new_order(client, staff.cashier, customer_id=other)

    response = client.get(f"{CUSTOMERS}/{ama}/orders", headers=staff.cashier.headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    listing = response.json()
    assert (sorted(_numbers(listing)), listing["total"]) == (["000001", "000002"], 2)

    client.post(f"{CUSTOMERS}/{ama}/archive", headers=staff.cashier.headers)
    assert client.get(f"{CUSTOMERS}/{ama}/orders", headers=staff.owner.headers).json()["total"] == 2

    unknown = client.get(f"{CUSTOMERS}/{uuid.uuid4()}/orders", headers=staff.cashier.headers)
    assert error_code(unknown) == (404, "customer_not_found")
    refused = client.get(f"{CUSTOMERS}/{ama}/orders", headers=staff.operator.headers)
    assert error_code(refused) == (403, "forbidden")


# --- access control ------------------------------------------------------------------------------------------


def _every_route(order: dict[str, Any]) -> list[tuple[str, str, dict[str, Any] | None]]:
    base, line = f"{ORDERS}/{order['id']}", order["lines"][0]["id"]
    return [
        ("GET", ORDERS, None),
        ("POST", ORDERS, {"lines": [{"description": "X", "copies": 1, "colour_mode": "colour"}]}),
        ("GET", base, None),
        ("PATCH", base, {"version": 1, "is_urgent": True}),
        ("POST", f"{base}/lines", {"version": 1, "description": "X", "copies": 1, "colour_mode": "colour"}),
        ("PATCH", f"{base}/lines/{line}", {"version": 1, "copies": 3}),
        ("POST", f"{base}/lines/{line}/remove", {"version": 1}),
        ("POST", f"{base}/status", {"version": 1, "to_status": "in_progress"}),
        ("POST", f"{base}/cancel", {"version": 1, "reason": "Not needed"}),
        ("GET", f"{base}/history", None),
        ("GET", "/api/v1/settings/order-number-code", None),
        ("PUT", "/api/v1/settings/order-number-code", {"code": "ABCD"}),
    ]


def test_signed_out_requests_are_refused(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    for method, url, body in _every_route(order):
        no_session = client.request(method, url, json=body, headers=AUTH_HEADERS)
        assert error_code(no_session) == (401, "session_invalid"), url
        assert client.request(method, url, json=body).status_code == 401, url
    assert get(client, staff.cashier, order).json()["version"] == 1


def test_refusals_are_audited_and_change_nothing(client: TestClient, database: Database, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    refused = [
        (method, url, body)
        for method, url, body in _every_route(order)
        if (method, url.rsplit("/", 1)[-1]) not in {("GET", "orders"), ("GET", str(order["id"])), ("GET", "history"), ("POST", "status"), ("GET", "order-number-code")}
    ]
    assert len(refused) == 7
    for method, url, body in refused:
        assert error_code(client.request(method, url, json=body, headers=staff.operator.headers)) == (403, "forbidden"), url
    denied = audit_rows(database, "auth.permission_denied")
    assert len(denied) == 7
    assert {details_of(r)["permission"] for r in denied} == {"orders.manage", "orders.cancel", "settings.manage"}
    assert [e.event_type for e in events(database)] == ["created"]
    assert get(client, staff.cashier, order).json()["version"] == 1


def test_demoted_employee_is_refused_inside_the_transaction(client: TestClient, database: Database, staff: Staff) -> None:
    """The route checked the permission; the role changed before the write."""
    order = new_order(client, staff.cashier)
    context = authenticate(database, login_token(client, "kofi", STAFF_PASSWORD))
    with database.transaction() as session:
        session.execute(update(Employee).where(Employee.id == staff.cashier.id).values(role="operator"))
    order_id = uuid.UUID(order["id"])
    with pytest.raises(order_service.NotPermittedError):
        order_service.create_order(database, context, lines=[order_service.LineInput("X", 1, "colour")])
    with pytest.raises(order_service.NotPermittedError):
        order_service.cancel_order(database, context, order_id, version=1, reason="Not needed")
    with pytest.raises(order_service.NotPermittedError):
        order_service.update_order(database, context, order_id, version=1, is_urgent=True)
    assert [e.event_type for e in events(database)] == ["created"]


def test_archived_employee_is_refused_inside_the_transaction(client: TestClient, database: Database, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    context = authenticate(database, login_token(client, "esi", STAFF_PASSWORD))
    with database.transaction() as session:
        employee = session.get(Employee, staff.operator.id)
        assert employee is not None
        employee.archived_at = employee.created_at
    with pytest.raises(order_service.NotPermittedError):
        order_service.change_status(database, context, uuid.UUID(order["id"]), to_status="in_progress", version=1)
    assert get(client, staff.cashier, order).json()["status"] == "received"


# --- database safeguards ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE order_events SET reason = 'rewritten'",
        "UPDATE order_events SET event_type = 'edited'",
        "DELETE FROM order_events",
    ],
)
def test_order_history_is_append_only(client: TestClient, database: Database, staff: Staff, statement: str) -> None:
    order = new_order(client, staff.cashier)
    with pytest.raises(exc.DBAPIError, match="append-only"), database.transaction() as session:
        session.execute(text(statement))
    (event,) = events(database, order["id"])
    assert (event.event_type, event.reason) == ("created", None)


def test_orders_with_history_cannot_be_deleted(client: TestClient, database: Database, staff: Staff) -> None:
    customer_id = new_customer(client, staff.cashier)
    order = new_order(client, staff.cashier, customer_id=customer_id)
    with database.engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        assert raw is not None
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("DELETE FROM customers WHERE id = ?", (uuid.UUID(customer_id).hex,))
        # Lines and history rows point at the order, so the order cannot be deleted.
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("DELETE FROM orders WHERE id = ?", (uuid.UUID(order["id"]).hex,))
    assert get(client, staff.cashier, order).json()["customer"]["id"] == customer_id


def test_database_rejects_bad_order_values(client: TestClient, database: Database, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    order_hex, line_hex = uuid.UUID(order["id"]).hex, uuid.UUID(order["lines"][0]["id"]).hex
    statements = [
        ("UPDATE orders SET status = 'lost' WHERE id = ?", order_hex),
        ("UPDATE orders SET status = 'cancelled' WHERE id = ?", order_hex),  # no reason
        ("UPDATE orders SET status = 'collected' WHERE id = ?", order_hex),  # no collected_at
        ("UPDATE orders SET version = 0 WHERE id = ?", order_hex),
        ("UPDATE order_lines SET copies = 0 WHERE id = ?", line_hex),
        ("UPDATE order_lines SET colour_mode = 'sepia' WHERE id = ?", line_hex),
        ("UPDATE order_lines SET description = '  ' WHERE id = ?", line_hex),
        ("UPDATE order_lines SET line_no = 2 WHERE id = ?", line_hex),  # taken by line 2
    ]
    with database.engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        assert raw is not None
        for statement, key in statements:
            with pytest.raises(sqlite3.IntegrityError):
                raw.execute(statement, (key,))
    view = get(client, staff.cashier, order).json()
    assert (view["status"], view["version"], view["lines"][0]["copies"]) == ("received", 1, 2)


def test_startup_refuses_a_database_without_order_history_triggers(tmp_path: Path) -> None:
    db_path, backups = tmp_path / "data" / "printflow.db", tmp_path / "backups"
    prepare_database(db_path, backups, app_version="test").database.close()

    connection = sqlite3.connect(db_path)
    connection.execute("DROP TRIGGER trg_order_events_no_update")
    connection.commit()
    connection.close()

    with pytest.raises(DatabaseStartupError, match="order_events protection triggers") as raised:
        prepare_database(db_path, backups, app_version="test")
    assert raised.value.exit_code == EXIT_DATABASE_UNUSABLE
