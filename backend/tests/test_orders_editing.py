"""Creating orders with bad input, correcting orders and their lines, and privacy."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.core.logging_config import setup_logging
from backend.app.db.session import Database
from backend.tests.conftest import TEST_TOKEN, FrozenClock
from backend.tests.order_helpers import (  # noqa: F401
    CUSTOMERS,
    ORDERS,
    Person,
    Staff,
    details,
    error_code,
    events,
    get,
    moved,
    new_customer,
    new_order,
    post_order,
    skip_complete_rule,
    staff,
)

# These tests are about status moves, not G5's "printed and fully paid" rule.
pytestmark = pytest.mark.usefixtures("skip_complete_rule")

LINE = {"description": "Admission letter", "copies": 1, "colour_mode": "black_white"}


def _line(**changes: Any) -> dict[str, Any]:
    return {**LINE, **changes}


def _patch(client: TestClient, who: Person, order: dict[str, Any], **body: Any) -> Any:
    return client.patch(f"{ORDERS}/{order['id']}", json={"version": order["version"], **body}, headers=who.headers)


def _add(client: TestClient, who: Person, order: dict[str, Any], **body: Any) -> Any:
    payload = {**LINE, "version": order["version"], **body}
    return client.post(f"{ORDERS}/{order['id']}/lines", json=payload, headers=who.headers)


def _patch_line(client: TestClient, who: Person, order: dict[str, Any], line_id: str, **body: Any) -> Any:
    return client.patch(
        f"{ORDERS}/{order['id']}/lines/{line_id}", json={"version": order["version"], **body}, headers=who.headers
    )


def _remove(client: TestClient, who: Person, order: dict[str, Any], line_id: str, **body: Any) -> Any:
    return client.post(
        f"{ORDERS}/{order['id']}/lines/{line_id}/remove", json={"version": order["version"], **body}, headers=who.headers
    )


def _ok(response: Any) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return dict(response.json())


# --- creating with bad input ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "lines, code",
    [
        ([], "no_lines"),
        ([LINE] * 101, "too_many_lines"),
        ([_line(copies=0)], "invalid_copies"),
        ([_line(copies=10_001)], "invalid_copies"),
        ([_line(description="   ")], "invalid_description"),
        ([_line(description="x" * 301)], "invalid_description"),
        ([_line(notes="n" * 1001)], "invalid_notes"),
    ],
)
def test_create_rejects_bad_lines(client: TestClient, staff: Staff, lines: list[dict[str, Any]], code: str) -> None:
    assert error_code(post_order(client, staff.cashier, lines=lines)) == (422, code)


@pytest.mark.parametrize(
    "line",
    [
        _line(copies="2"),
        _line(copies=1.5),
        _line(copies=True),
        _line(colour_mode="sepia"),
        _line(colour_mode="Colour"),
        _line(pages=3),
        {"description": "No copies", "colour_mode": "colour"},
    ],
)
def test_create_rejects_malformed_lines(client: TestClient, staff: Staff, line: dict[str, Any]) -> None:
    assert error_code(post_order(client, staff.cashier, lines=[line])) == (422, "validation_error")


def test_create_limits(client: TestClient, staff: Staff) -> None:
    assert len(new_order(client, staff.cashier, lines=[LINE] * 100)["lines"]) == 100
    assert new_order(client, staff.cashier, lines=[_line(copies=10_000)])["lines"][0]["copies"] == 10_000
    assert error_code(post_order(client, staff.cashier, customer_notes="n" * 2001)) == (422, "invalid_customer_notes")
    assert error_code(post_order(client, staff.cashier, walk_in_name="w" * 101)) == (422, "invalid_walk_in_name")
    assert error_code(post_order(client, staff.cashier, price=10)) == (422, "validation_error")
    assert error_code(post_order(client, staff.cashier, status="collected")) == (422, "validation_error")
    assert error_code(post_order(client, staff.cashier, is_urgent="yes")) == (422, "validation_error")
    # Empty optional text is stored as "nothing".
    blank = new_order(client, staff.cashier, walk_in_name="  ", customer_notes=" \n ", lines=[_line(notes="  ")])
    assert (blank["walk_in_name"], blank["customer_notes"], blank["lines"][0]["notes"]) == (None, None, None)


def test_line_notes_keep_their_line_breaks(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier, lines=[_line(notes="  Page 1: colour\nPage 2: B/W  ")])
    assert order["lines"][0]["notes"] == "Page 1: colour\nPage 2: B/W"


def test_collection_date(client: TestClient, frozen_clock: FrozenClock, staff: Staff) -> None:
    # frozen "today" is 2026-12-14
    assert new_order(client, staff.cashier, due_date="2026-12-14")["due_date"] == "2026-12-14"
    assert new_order(client, staff.cashier, due_date="2027-01-05")["due_date"] == "2027-01-05"
    assert error_code(post_order(client, staff.cashier, due_date="2026-12-13")) == (422, "invalid_due_date")
    for bad in ("14/12/2026", "2026-12-14T10:00:00", "tomorrow", 20261214):
        assert error_code(post_order(client, staff.cashier, due_date=bad)) == (422, "validation_error"), bad


def test_customer_rules_on_create(client: TestClient, staff: Staff) -> None:
    customer_id = new_customer(client, staff.cashier)
    assert error_code(post_order(client, staff.cashier, customer_id=customer_id, walk_in_name="Yaw")) == (
        422,
        "walk_in_name_with_customer",
    )
    assert error_code(post_order(client, staff.cashier, customer_id=str(uuid.uuid4()))) == (422, "customer_not_found")
    assert client.post(f"{CUSTOMERS}/{customer_id}/archive", headers=staff.cashier.headers).status_code == 200
    assert error_code(post_order(client, staff.cashier, customer_id=customer_id)) == (409, "customer_archived")


def test_refused_create_leaves_nothing_behind(client: TestClient, database: Database, staff: Staff) -> None:
    post_order(client, staff.cashier, customer_id=str(uuid.uuid4()))
    post_order(client, staff.cashier, lines=[])
    assert events(database) == []
    assert client.get(ORDERS, headers=staff.owner.headers).json()["total"] == 0


# --- correcting the order -------------------------------------------------------------------------------


def test_edit_while_received_needs_no_reason(client: TestClient, database: Database, frozen_clock: FrozenClock, staff: Staff) -> None:
    order = new_order(client, staff.cashier, walk_in_name="Yaw")
    edited = _ok(_patch(client, staff.cashier, order, due_date="2026-12-20", is_urgent=True, customer_notes="Spiral bind"))
    assert (edited["due_date"], edited["is_urgent"], edited["customer_notes"], edited["version"]) == (
        "2026-12-20",
        True,
        "Spiral bind",
        2,
    )
    assert edited["walk_in_name"] == "Yaw"  # fields not sent stay as they were
    last = events(database, order["id"])[-1]
    assert (last.event_type, last.reason) == ("edited", None)
    assert details(last) == {
        "due_date": {"from": None, "to": "2026-12-20"},
        "is_urgent": {"from": False, "to": True},
        "customer_notes_changed": True,
    }

    cleared = _ok(_patch(client, staff.cashier, edited, due_date=None, customer_notes=None))
    assert (cleared["due_date"], cleared["customer_notes"], cleared["version"]) == (None, None, 3)
    assert error_code(_patch(client, staff.cashier, cleared, due_date="2026-12-01")) == (422, "invalid_due_date")
    assert error_code(_patch(client, staff.cashier, cleared, is_urgent=None)) == (422, "invalid_is_urgent")


def test_edit_that_changes_nothing_keeps_the_version(client: TestClient, database: Database, staff: Staff) -> None:
    order = new_order(client, staff.cashier, walk_in_name="Yaw")
    same = _ok(_patch(client, staff.cashier, order, walk_in_name=" Yaw ", is_urgent=False))
    assert same["version"] == 1
    assert [e.event_type for e in events(database, order["id"])] == ["created"]


def test_edits_after_work_started_need_a_reason(client: TestClient, database: Database, staff: Staff) -> None:
    order = moved(client, staff.operator, new_order(client, staff.cashier), "in_progress")
    assert order["allowed"]["edit_requires_reason"] is True
    line_id = order["lines"][0]["id"]
    assert error_code(_patch(client, staff.cashier, order, is_urgent=True)) == (422, "reason_required")
    assert error_code(_add(client, staff.cashier, order)) == (422, "reason_required")
    assert error_code(_patch_line(client, staff.cashier, order, line_id, copies=3)) == (422, "reason_required")
    assert error_code(_remove(client, staff.cashier, order, line_id)) == (422, "reason_required")

    order = _ok(_patch(client, staff.cashier, order, is_urgent=True, reason="Customer now needs it today"))
    order = _ok(_patch_line(client, staff.cashier, order, line_id, copies=3, reason="Customer asked for 3 copies"))
    order = moved(client, staff.operator, order, "ready_for_pickup")
    order = _ok(_add(client, staff.owner, order, reason="Forgot the transcript"))
    reasons = [(e.event_type, e.reason) for e in events(database, order["id"]) if e.reason]
    assert reasons == [
        ("edited", "Customer now needs it today"),
        ("line_changed", "Customer asked for 3 copies"),
        ("line_added", "Forgot the transcript"),
    ]


def test_closed_orders_cannot_be_edited(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    line_id = order["lines"][0]["id"]
    cancelled = _ok(client.post(f"{ORDERS}/{order['id']}/cancel", json={"version": 1, "reason": "Not needed"}, headers=staff.owner.headers))
    for response in (
        _patch(client, staff.owner, cancelled, is_urgent=True, reason="Late change"),
        _add(client, staff.owner, cancelled, reason="Late change"),
        _patch_line(client, staff.owner, cancelled, line_id, copies=5, reason="Late change"),
        _remove(client, staff.owner, cancelled, line_id, reason="Late change"),
    ):
        assert error_code(response) == (409, "order_closed")
    assert get(client, staff.owner, order).json()["version"] == cancelled["version"]


def test_stale_version_on_edits(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    _ok(_patch(client, staff.owner, order, is_urgent=True))  # someone else saved first
    line_id = order["lines"][0]["id"]
    for response in (
        _patch(client, staff.cashier, order, customer_notes="Mine"),
        _add(client, staff.cashier, order),
        _patch_line(client, staff.cashier, order, line_id, copies=9),
        _remove(client, staff.cashier, order, line_id),
    ):
        assert error_code(response) == (409, "order_changed")
    current = get(client, staff.cashier, order).json()
    assert (current["customer_notes"], current["lines"][0]["copies"], len(current["lines"])) == (None, 2, 2)


def test_switching_between_walk_in_and_customer(client: TestClient, database: Database, staff: Staff) -> None:
    customer_id = new_customer(client, staff.cashier)
    order = new_order(client, staff.cashier, walk_in_name="Ama")
    assert error_code(_patch(client, staff.cashier, order, customer_id=customer_id, walk_in_name="Ama")) == (
        422,
        "walk_in_name_with_customer",
    )
    linked = _ok(_patch(client, staff.cashier, order, customer_id=customer_id))
    assert (linked["customer"]["id"], linked["walk_in_name"]) == (customer_id, None)
    assert error_code(_patch(client, staff.cashier, linked, walk_in_name="Ama")) == (422, "walk_in_name_with_customer")

    back = _ok(_patch(client, staff.cashier, linked, customer_id=None, walk_in_name="Ama O."))
    assert (back["customer"], back["walk_in_name"]) == (None, "Ama O.")
    first, second = (details(e) for e in events(database, order["id"])[1:])
    assert first == {"customer": {"from": None, "to": customer_id}, "walk_in_name_changed": True}
    assert second == {"customer": {"from": customer_id, "to": None}, "walk_in_name_changed": True}

    assert error_code(_patch(client, staff.cashier, back, customer_id=str(uuid.uuid4()))) == (422, "customer_not_found")
    client.post(f"{CUSTOMERS}/{customer_id}/archive", headers=staff.cashier.headers)
    assert error_code(_patch(client, staff.cashier, back, customer_id=customer_id)) == (409, "customer_archived")


def test_orders_of_an_archived_customer_stay_readable(client: TestClient, staff: Staff) -> None:
    customer_id = new_customer(client, staff.cashier)
    order = new_order(client, staff.cashier, customer_id=customer_id)
    client.post(f"{CUSTOMERS}/{customer_id}/archive", headers=staff.cashier.headers)
    view = get(client, staff.cashier, order).json()
    assert (view["customer"]["full_name"], view["customer"]["is_active"]) == ("Ama Owusu", False)
    assert _ok(_patch(client, staff.cashier, view, is_urgent=True))["customer"]["id"] == customer_id


def test_update_rejects_unknown_or_forbidden_fields(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    for body in ({"status": "collected"}, {"order_number": "PF-2026-FAYA-000999"}, {"version": "1"}):
        response = client.patch(f"{ORDERS}/{order['id']}", json={"version": 1, **body}, headers=staff.cashier.headers)
        assert error_code(response) == (422, "validation_error"), body
    assert error_code(client.patch(f"{ORDERS}/{order['id']}", json={}, headers=staff.cashier.headers)) == (
        422,
        "validation_error",
    )


# --- lines -----------------------------------------------------------------------------------------------


def test_line_numbers_are_never_reused(client: TestClient, database: Database, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    line_two = order["lines"][1]["id"]
    order = _ok(_remove(client, staff.cashier, order, line_two))
    order = _ok(_add(client, staff.cashier, order, description="Transcript", copies=4, colour_mode="colour"))
    shown = [(l["line_no"], l["description"], l["removed_at"] is not None) for l in order["lines"]]
    assert shown == [(1, "Document A", False), (3, "Transcript", False), (2, "Document B", True)]
    removed, added = events(database, order["id"])[1:]
    assert (removed.event_type, details(removed)) == ("line_removed", {"line_no": 2})
    assert (added.event_type, details(added)) == ("line_added", {"line_no": 3, "copies": 4, "colour_mode": "colour", "priced": False})


def test_line_changes(client: TestClient, database: Database, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    line_id = order["lines"][0]["id"]
    order = _ok(
        _patch_line(client, staff.cashier, order, line_id, description="Document A (signed)", copies=5, colour_mode="colour", notes="Both sides")
    )
    line = order["lines"][0]
    assert (line["description"], line["copies"], line["colour_mode"], line["notes"]) == ("Document A (signed)", 5, "colour", "Both sides")
    assert details(events(database, order["id"])[-1]) == {
        "line_no": 1,
        "description_changed": True,
        "copies": {"from": 2, "to": 5},
        "colour_mode": {"from": "black_white", "to": "colour"},
        "notes_changed": True,
    }
    order = _ok(_patch_line(client, staff.cashier, order, line_id, notes=None))
    assert order["lines"][0]["notes"] is None
    unchanged = _ok(_patch_line(client, staff.cashier, order, line_id, copies=5))
    assert unchanged["version"] == order["version"]

    for body, code in (
        ({"copies": None}, "invalid_copies"),
        ({"description": None}, "invalid_description"),
        ({"colour_mode": None}, "invalid_colour_mode"),
        ({"copies": 0}, "invalid_copies"),
        ({"description": " "}, "invalid_description"),
    ):
        assert error_code(_patch_line(client, staff.cashier, order, line_id, **body)) == (422, code), body
    assert error_code(_patch_line(client, staff.cashier, order, line_id, colour_mode="red")) == (422, "validation_error")


def test_line_limits(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier, lines=[LINE])
    assert error_code(_remove(client, staff.cashier, order, order["lines"][0]["id"])) == (409, "last_line")
    full = new_order(client, staff.cashier, lines=[LINE] * 100)
    assert error_code(_add(client, staff.cashier, full)) == (422, "too_many_lines")
    # A removed line frees a place.
    full = _ok(_remove(client, staff.cashier, full, full["lines"][0]["id"]))
    assert _ok(_add(client, staff.cashier, full))["lines"][99]["line_no"] == 101


def test_removed_and_foreign_lines(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    other = new_order(client, staff.cashier)
    removed_id = order["lines"][1]["id"]
    order = _ok(_remove(client, staff.cashier, order, removed_id))
    assert error_code(_patch_line(client, staff.cashier, order, removed_id, copies=3)) == (409, "line_removed")
    assert error_code(_remove(client, staff.cashier, order, removed_id)) == (409, "line_removed")
    foreign = other["lines"][0]["id"]
    assert error_code(_patch_line(client, staff.cashier, order, foreign, copies=3)) == (404, "not_found")
    assert error_code(_remove(client, staff.cashier, order, foreign)) == (404, "not_found")
    assert error_code(_patch_line(client, staff.cashier, order, str(uuid.uuid4()), copies=3)) == (404, "not_found")
    assert get(client, staff.cashier, other).json()["version"] == 1


def test_operator_cannot_edit(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    line_id = order["lines"][0]["id"]
    for response in (
        _patch(client, staff.operator, order, is_urgent=True),
        _add(client, staff.operator, order),
        _patch_line(client, staff.operator, order, line_id, copies=3),
        _remove(client, staff.operator, order, line_id),
    ):
        assert error_code(response) == (403, "forbidden")
    view = get(client, staff.operator, order).json()
    assert view["allowed"] == {
        "edit": False,
        "edit_requires_reason": False,
        "cancel": False,
        "statuses": [{"status": "in_progress", "label": "In progress", "reason_required": False}],
        "accept": False,
        "delete": False,  # C2: operators cannot delete orders
        "lines_locked": False,
        "reject": False,
    }


# --- privacy -----------------------------------------------------------------------------------------------


@pytest.fixture
def log_file(settings: Settings) -> Iterator[Path]:
    path = setup_logging(settings.log_dir, "DEBUG", secrets=[TEST_TOKEN])
    yield path
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()


def test_personal_details_stay_out_of_history_and_logs(
    client: TestClient, database: Database, staff: Staff, log_file: Path
) -> None:
    name, phone = "Abena Privatename", "050 111 2233"
    walk_in, notes, line_note = "Kwame Walkinperson", "Call before noon", "Confidential results"
    customer_id = new_customer(client, staff.cashier, full_name=name, phone=phone)
    order = new_order(client, staff.cashier, customer_id=customer_id, customer_notes=notes)
    order = _ok(_patch(client, staff.cashier, order, customer_id=None, walk_in_name=walk_in, customer_notes="Changed note"))
    order = _ok(_add(client, staff.cashier, order, notes=line_note))
    order = _ok(_patch_line(client, staff.cashier, order, order["lines"][0]["id"], description="Medical report", notes="Sealed envelope"))
    client.get(ORDERS, params={"q": "Privatename"}, headers=staff.cashier.headers)
    client.get(ORDERS, params={"q": "1112233"}, headers=staff.cashier.headers)
    moved(client, staff.operator, order, "in_progress")
    history = client.get(f"{ORDERS}/{order['id']}/history", headers=staff.cashier.headers).text

    stored = " ".join(f"{e.details} {e.reason}" for e in events(database))
    for handler in logging.getLogger().handlers:
        handler.flush()
    log_text = log_file.read_text(encoding="utf-8")
    assert "/api/v1/orders" in log_text
    for value in (name, "Privatename", phone, "0501112233", "1112233", walk_in, notes, "Changed note", line_note, "Medical report", "Sealed envelope"):
        assert value not in stored, value
        assert value not in history, value
        assert value not in log_text, value
