"""Order numbers PF-{year}-{CODE}-{6 digits}: format, safety, year change, limit, shop code."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from backend.app.auth.sessions import authenticate
from backend.app.db.session import Database
from backend.app.models.order import Order
from backend.app.models.order_number_sequence import OrderNumberSequence
from backend.app.services import orders as order_service
from backend.tests.auth_helpers import STAFF_PASSWORD, audit_rows, details_of, login_token
from backend.tests.conftest import FrozenClock
from backend.tests.order_helpers import ORDERS, Staff, error_code, new_order, post_order, staff  # noqa: F401

CODE_URL = "/api/v1/settings/order-number-code"
LINE = order_service.LineInput("Admission letter", 1, "black_white")


def _numbers(database: Database) -> list[str]:
    with database.read() as session:
        return list(session.scalars(select(Order.order_number).order_by(Order.number_seq)))


def test_first_orders_are_numbered_from_one(
    client: TestClient, database: Database, staff: Staff, frozen_clock: FrozenClock
) -> None:
    first = new_order(client, staff.cashier)
    second = new_order(client, staff.cashier)
    assert first["order_number"] == "PF-2026-FAYA-000001"
    assert second["order_number"] == "PF-2026-FAYA-000002"
    with database.read() as session:
        row = session.get(Order, uuid.UUID(first["id"]))
        assert row is not None
        assert (row.number_year, row.number_code, row.number_seq) == (2026, "FAYA", 1)
        assert row.id.version == 7  # the UUID stays the key


def test_new_year_restarts_at_one(
    client: TestClient, database: Database, staff: Staff, frozen_clock: FrozenClock
) -> None:
    # Jumping the clock weeks ahead would also end the session (idle limit), so
    # the orders are created through the service with an already-checked session.
    context = authenticate(database, login_token(client, "kofi", STAFF_PASSWORD))
    frozen_clock.now = datetime(2026, 12, 31, 23, 59, 0, tzinfo=UTC)

    def number() -> str:
        return order_service.create_order(database, context, lines=[LINE]).order.order_number

    assert number() == "PF-2026-FAYA-000001"
    assert number() == "PF-2026-FAYA-000002"
    frozen_clock.advance(minutes=2)
    assert number() == "PF-2027-FAYA-000001"


def test_simultaneous_orders_get_unique_consecutive_numbers(
    client: TestClient, database: Database, staff: Staff
) -> None:
    contexts = [authenticate(database, login_token(client, "kofi", STAFF_PASSWORD)) for _ in range(4)]
    created: list[str] = []
    failures: list[BaseException] = []
    lock = threading.Lock()
    start = threading.Barrier(40)

    def worker(index: int) -> None:
        try:
            start.wait()
            detail = order_service.create_order(database, contexts[index % 4], lines=[LINE])
            with lock:
                created.append(detail.order.order_number)
        except BaseException as error:  # noqa: BLE001 - reported below
            with lock:
                failures.append(error)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert len(set(created)) == 40
    sequences = sorted(int(number[-6:]) for number in created)
    assert sequences == list(range(1, 41))
    with database.read() as session:
        counter = session.scalars(select(OrderNumberSequence)).one()
        assert counter.last_value == 40


def test_failed_creation_does_not_use_up_a_number(
    client: TestClient, database: Database, staff: Staff, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_event(*args: object, **kwargs: object) -> None:
        raise RuntimeError("simulated failure after the number was taken")

    monkeypatch.setattr(order_service, "_event", broken_event)
    context = authenticate(database, login_token(client, "kofi", STAFF_PASSWORD))
    with pytest.raises(RuntimeError):
        order_service.create_order(database, context, lines=[LINE])
    monkeypatch.undo()

    assert _numbers(database) == []
    assert new_order(client, staff.cashier)["order_number"].endswith("-000001")


def test_refused_order_does_not_use_up_a_number(client: TestClient, staff: Staff) -> None:
    assert post_order(client, staff.cashier, lines=[]).status_code == 422
    assert post_order(client, staff.cashier, customer_id=str(uuid.uuid4())).status_code == 422
    assert new_order(client, staff.cashier)["order_number"].endswith("-000001")


def test_limit_of_999999_per_year(client: TestClient, database: Database, staff: Staff, frozen_clock: FrozenClock) -> None:
    new_order(client, staff.cashier)
    with database.transaction() as session:
        session.execute(update(OrderNumberSequence).values(last_value=999_998))
    assert new_order(client, staff.cashier)["order_number"] == "PF-2026-FAYA-999999"
    refused = post_order(client, staff.cashier)
    assert error_code(refused) == (409, "order_numbers_exhausted")
    assert len(_numbers(database)) == 2


def test_database_rejects_inconsistent_or_duplicate_numbers(client: TestClient, database: Database, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    with database.engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        assert raw is not None
        with pytest.raises(sqlite3.IntegrityError, match="order_number_matches_parts"):
            raw.execute("UPDATE orders SET order_number = 'PF-2026-FAYA-000099' WHERE id = ?", (uuid.UUID(order["id"]).hex,))
        with pytest.raises(sqlite3.IntegrityError, match="code_format"):
            raw.execute("INSERT INTO order_number_sequences (year, code, last_value) VALUES (2026, 'faya', 1)")
        with pytest.raises(sqlite3.IntegrityError, match="last_value_range"):
            raw.execute("UPDATE order_number_sequences SET last_value = 1000000")


# --- searching by number ----------------------------------------------------------------------------


def test_search_by_full_or_partial_number(client: TestClient, staff: Staff, frozen_clock: FrozenClock) -> None:
    for _ in range(12):
        new_order(client, staff.cashier)

    def found(q: str) -> list[str]:
        response = client.get(ORDERS, params={"q": q}, headers=staff.cashier.headers)
        assert response.status_code == 200
        return [o["order_number"] for o in response.json()["orders"]]

    assert found("PF-2026-FAYA-000012") == ["PF-2026-FAYA-000012"]
    assert found("  pf-2026-faya-000012 ") == ["PF-2026-FAYA-000012"]
    assert found("000012") == ["PF-2026-FAYA-000012"]
    assert found("12") == ["PF-2026-FAYA-000012"]
    assert found("faya-000003") == ["PF-2026-FAYA-000003"]
    assert found("PF-2026-FAYA-000013") == []


# --- the shop code setting ----------------------------------------------------------------------------


def test_default_code_is_faya(client: TestClient, staff: Staff, frozen_clock: FrozenClock) -> None:
    response = client.get(CODE_URL, headers=staff.cashier.headers)
    assert response.status_code == 200
    assert response.json() == {"code": "FAYA", "year": 2026, "locked": False, "example": "PF-2026-FAYA-000001"}


def test_owner_changes_code_before_the_first_order(
    client: TestClient, database: Database, staff: Staff, frozen_clock: FrozenClock
) -> None:
    changed = client.put(CODE_URL, json={"code": " legn "}, headers=staff.owner.headers)
    assert changed.status_code == 200
    assert changed.json()["code"] == "LEGN"
    (entry,) = audit_rows(database, "settings.order_number_code_changed")
    assert details_of(entry) == {"previous": "FAYA", "new": "LEGN"}
    assert new_order(client, staff.cashier)["order_number"] == "PF-2026-LEGN-000001"

    locked = client.put(CODE_URL, json={"code": "FAYA"}, headers=staff.owner.headers)
    assert error_code(locked) == (409, "order_number_code_locked")
    assert client.get(CODE_URL, headers=staff.owner.headers).json()["locked"] is True
    same = client.put(CODE_URL, json={"code": "LEGN"}, headers=staff.owner.headers)
    assert same.status_code == 200  # unchanged: allowed, nothing recorded
    assert len(audit_rows(database, "settings.order_number_code_changed")) == 1


@pytest.mark.parametrize("code", ["FAY", "FAYAS", "FA1A", "FAŸA", "    "])
def test_invalid_codes(client: TestClient, staff: Staff, code: str) -> None:
    assert error_code(client.put(CODE_URL, json={"code": code}, headers=staff.owner.headers)) == (
        422,
        "invalid_order_number_code",
    )


def test_code_permissions(client: TestClient, staff: Staff) -> None:
    assert client.put(CODE_URL, json={"code": "ABCD"}, headers=staff.cashier.headers).status_code == 403
    assert client.get(CODE_URL, headers=staff.operator.headers).status_code == 403
    assert client.put(CODE_URL, json={"code": "ABCD"}, headers=staff.operator.headers).status_code == 403
    assert client.get(CODE_URL, headers=staff.cashier.headers).json()["code"] == "FAYA"
