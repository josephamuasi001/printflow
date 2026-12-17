"""Guided workflow G4: the order's stage and the customer's progress are
worked out from its records (accepting, starting work, printed files,
payments, status), never stored."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services import order_progress as op
from backend.app.services.documents import preparation
from backend.tests import document_helpers as h
from backend.tests.order_helpers import ORDERS, Staff, moved, new_order, staff  # noqa: F401
from backend.tests.portal_helpers import key, portal, submitted, track  # noqa: F401
from backend.tests.portal_helpers import printing as portal_prices  # noqa: F401
from backend.tests.pricing_helpers import ok
from backend.tests.test_documents_api import DOCS, uploaded
from backend.tests.test_payments import pay, printing, priced_order  # noqa: F401
from backend.tests.test_print_jobs import JOBS, attempt_body

# --- the rules, without a database -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "awaiting", "required", "printed", "paid", "stage"),
    [
        ("received", True, 0, 0, False, "accept"),
        ("received", False, 2, 0, False, "review"),
        ("received", False, 0, 0, True, "review"),
        ("in_progress", False, 2, 1, True, "print"),
        ("in_progress", False, 2, 2, False, "checkout"),
        ("in_progress", False, 0, 0, False, "checkout"),  # nothing to print
        ("in_progress", False, 2, 2, True, "complete"),
        ("in_progress", False, 0, 0, True, "complete"),
        ("ready_for_pickup", False, 2, 0, False, "ready"),
        ("collected", False, 0, 0, False, "collected"),
        ("cancelled", False, 1, 0, False, "cancelled"),
    ],
)
def test_stage_rules(status: str, awaiting: bool, required: int, printed: int, paid: bool, stage: str) -> None:
    assert (
        op.stage_for(
            status=status, awaiting_acceptance=awaiting, files_required=required, files_printed=printed, fully_paid=paid
        )
        == stage
    )


def progress(**overrides: Any) -> op.Progress:
    base: dict[str, Any] = dict(
        stage="review",
        needs_acceptance=True,
        accepted_at=None,
        files_required=2,
        files_printed=0,
        is_priced=True,
        total_pesewas=1000,
        paid_pesewas=0,
        balance_pesewas=1000,
        ready_at=None,
    )
    return op.Progress(**{**base, **overrides})


def states(steps: list[op.Step]) -> list[str]:
    return [step.state for step in steps]


def test_customer_steps_follow_the_order() -> None:
    now = datetime(2026, 12, 17, tzinfo=UTC)
    waiting = op.customer_steps(progress(), "received")
    assert [s.label for s in waiting] == ["Received", "Accepted", "Printing", "Paid", "Ready for pickup"]
    assert states(waiting) == ["done", "current", "waiting", "waiting", "waiting"]

    printing_now = op.customer_steps(progress(accepted_at=now, files_printed=1), "in_progress")
    assert states(printing_now) == ["done", "done", "current", "waiting", "waiting"]
    assert printing_now[2].detail == "1 of 2 files printed"

    # Paying before printing finishes shows Paid as done.
    paid_early = op.customer_steps(progress(accepted_at=now, paid_pesewas=1000, balance_pesewas=0), "in_progress")
    assert states(paid_early) == ["done", "done", "current", "done", "waiting"]

    ready = op.customer_steps(progress(accepted_at=now, balance_pesewas=0), "ready_for_pickup")
    assert states(ready) == ["done"] * 5
    collected = op.customer_steps(progress(accepted_at=now, balance_pesewas=0), "collected")
    assert collected[4].detail == "Collected"

    assert op.customer_steps(progress(), "cancelled") == []


def test_desk_orders_and_orders_without_files() -> None:
    desk = op.customer_steps(progress(needs_acceptance=False, files_required=0), "received")
    assert states(desk) == ["done", "done", "current", "waiting", "waiting"]
    assert desk[2].detail == "Nothing to print"
    started = op.customer_steps(progress(needs_acceptance=False, files_required=0), "in_progress")
    assert states(started) == ["done", "done", "done", "current", "waiting"]


# --- through the API ---------------------------------------------------------------------------------


def order_of(client: TestClient, who: Any, order_id: str) -> dict[str, Any]:
    return ok(client.get(f"{ORDERS}/{order_id}", headers=who.headers))


def print_it(client: TestClient, who: Any, document_id: str) -> None:
    attempt = ok(client.post(JOBS, json=attempt_body(client, who, document_id), headers=who.headers), 201)
    ok(client.post(f"{JOBS}/{attempt['id']}/submitted", json={"printer_name": "Test printer"}, headers=who.headers))
    ok(client.post(f"{JOBS}/{attempt['id']}/confirm", json={"outcome": "printed"}, headers=who.headers))


def test_a_desk_order_moves_through_every_stage(
    client: TestClient,
    staff: Staff,  # noqa: F811
    priced_order: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
) -> None:
    order = priced_order
    assert order["progress"]["stage"] == "review"
    assert order["progress"]["needs_acceptance"] is False
    assert order["progress"]["files_required"] == 0

    document = uploaded(client, staff.operator, order["id"], "thesis.pdf", h.pdf_bytes(2))
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    order = moved(client, staff.cashier, order_of(client, staff.cashier, order["id"]), "in_progress")
    assert order["progress"]["stage"] == "print"
    assert (order["progress"]["files_required"], order["progress"]["files_printed"]) == (1, 0)
    assert order["progress"]["next_file"] == {"id": document["id"], "name": "thesis.pdf", "ready": True}

    # A cancelled attempt does not count as printed.
    attempt = ok(
        client.post(JOBS, json=attempt_body(client, staff.cashier, document["id"]), headers=staff.cashier.headers), 201
    )
    ok(
        client.post(
            f"{JOBS}/{attempt['id']}/confirm", json={"outcome": "cancelled", "reason": "wrong tray"}, headers=staff.cashier.headers
        )
    )
    assert order_of(client, staff.cashier, order["id"])["progress"]["stage"] == "print"

    print_it(client, staff.operator, document["id"])
    order = order_of(client, staff.cashier, order["id"])
    assert order["progress"]["stage"] == "checkout"
    assert "next_file" not in order["progress"]
    assert order["progress"]["balance_pesewas"] == 7000
    assert order["progress"]["balance"] == "70.00"
    assert order["progress"]["fully_paid"] is False

    # Operators see whether it is paid, never how much.
    seen = order_of(client, staff.operator, order["id"])["progress"]
    assert seen["stage"] == "checkout" and seen["fully_paid"] is False
    assert not {"total_pesewas", "paid_pesewas", "balance_pesewas", "balance"} & seen.keys()

    assert pay(client, staff.cashier, order["id"], "cash", "30.00").status_code == 201
    assert order_of(client, staff.cashier, order["id"])["progress"]["stage"] == "checkout"
    assert pay(client, staff.cashier, order["id"], "cash", "40.00").status_code == 201
    order = order_of(client, staff.cashier, order["id"])
    assert order["progress"]["stage"] == "complete"
    assert order["progress"]["fully_paid"] is True
    assert order_of(client, staff.operator, order["id"])["progress"]["fully_paid"] is True

    order = moved(client, staff.cashier, order, "ready_for_pickup")
    assert order["progress"]["stage"] == "ready"
    assert order["progress"]["ready_at"] is not None
    order = moved(client, staff.cashier, order, "collected")
    assert order["progress"]["stage"] == "collected"


def test_unpriced_orders_without_files_wait_at_checkout(client: TestClient, staff: Staff) -> None:  # noqa: F811
    order = moved(client, staff.cashier, new_order(client, staff.cashier), "in_progress")
    assert order["progress"]["stage"] == "checkout"
    assert order["progress"]["files_required"] == 0
    assert order["progress"]["is_priced"] is False
    assert order["progress"]["balance_pesewas"] is None


def test_removed_files_and_files_on_removed_lines_are_not_required(
    client: TestClient, staff: Staff, database: Database, settings: Settings  # noqa: F811
) -> None:
    order = new_order(client, staff.cashier)
    first, second = (line["id"] for line in order["lines"])
    kept = uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1), first)
    removed = uploaded(client, staff.operator, order["id"], "b.pdf", h.pdf_bytes(1), first)
    on_line = uploaded(client, staff.operator, order["id"], "c.pdf", h.pdf_bytes(1), second)
    # Not prepared yet: required, but not printable.
    waiting = order_of(client, staff.cashier, order["id"])["progress"]
    assert waiting["files_required"] == 3
    assert waiting["next_file"] == {"id": kept["id"], "name": "a.pdf", "ready": False}
    while preparation.prepare_next(database, settings.documents_dir) is not None:
        pass
    assert order_of(client, staff.cashier, order["id"])["progress"]["next_file"]["ready"] is True

    ok(client.post(f"{DOCS}/{removed['id']}/remove", json={"reason": "duplicate"}, headers=staff.operator.headers))
    order = order_of(client, staff.cashier, order["id"])
    assert order["progress"]["files_required"] == 2

    ok(
        client.post(
            f"{ORDERS}/{order['id']}/lines/{second}/remove", json={"version": order["version"]}, headers=staff.cashier.headers
        )
    )
    order = moved(client, staff.cashier, order_of(client, staff.cashier, order["id"]), "in_progress")
    assert order["progress"]["files_required"] == 1
    assert order["progress"]["stage"] == "print"
    assert order["progress"]["next_file"]["id"] == kept["id"]
    assert on_line["id"] != kept["id"]

    print_it(client, staff.operator, kept["id"])
    assert order_of(client, staff.cashier, order["id"])["progress"]["stage"] == "checkout"


def test_the_customer_tracking_page_shows_the_five_steps(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    portal_prices: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
) -> None:
    token, tracked = submitted(portal, key, h.pdf_bytes(1))
    assert [s["key"] for s in tracked["progress"]] == ["received", "accepted", "printing", "paid", "ready"]
    assert [s["state"] for s in tracked["progress"]] == ["done", "current", "waiting", "waiting", "waiting"]

    [summary] = ok(client.get(ORDERS, params={"source": "portal"}, headers=staff.cashier.headers))["orders"]
    order = order_of(client, staff.cashier, summary["id"])
    assert order["progress"]["stage"] == "accept"
    assert order["progress"]["needs_acceptance"] is True
    order = ok(client.post(f"{ORDERS}/{order['id']}/accept", json={"version": order["version"]}, headers=staff.cashier.headers))
    assert order["progress"]["stage"] == "review"
    assert [s["state"] for s in track(portal, token)["progress"]][:3] == ["done", "done", "current"]

    order = moved(client, staff.cashier, order, "in_progress")
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    [document] = ok(client.get(f"{DOCS}", params={"order_id": order["id"]}, headers=staff.cashier.headers))["documents"]
    assert track(portal, token)["progress"][2]["detail"] == "0 of 1 files printed"
    print_it(client, staff.cashier, document["id"])
    steps = track(portal, token)["progress"]
    assert [s["state"] for s in steps] == ["done", "done", "done", "current", "waiting"]
    assert steps[2]["detail"] == "1 of 1 files printed"

    total = order_of(client, staff.cashier, order["id"])["progress"]["balance"]
    assert pay(client, staff.cashier, order["id"], "cash", total).status_code == 201
    order = moved(client, staff.cashier, order_of(client, staff.cashier, order["id"]), "ready_for_pickup")
    assert [s["state"] for s in track(portal, token)["progress"]] == ["done"] * 5

    # A cancelled order shows no steps (the page says it was cancelled).
    token2, _ = submitted(portal, key, h.pdf_bytes(1))
    summaries = ok(client.get(ORDERS, params={"source": "portal", "awaiting_acceptance": "true"}, headers=staff.cashier.headers))
    [waiting] = summaries["orders"]
    waiting = order_of(client, staff.cashier, waiting["id"])
    ok(client.post(f"{ORDERS}/{waiting['id']}/cancel", json={"version": waiting["version"], "reason": "customer asked"}, headers=staff.cashier.headers))
    assert track(portal, token2)["progress"] == []
