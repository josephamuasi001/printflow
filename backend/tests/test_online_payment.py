"""W3: online orders are paid in full by MoMo before anything is printed.

The customer types the MoMo transaction ID on the tracking page; staff see
it on the order (prefilled into the payment), check it, record the payment,
and only then can print. The database refuses a print of an unpaid online
order even if the check in the service were missed.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from backend.app.core.config import Settings
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.document import Document
from backend.app.models.order import Order
from backend.app.models.print_attempt import PrintAttempt
from backend.app.services import printing as printing_service
from backend.app.services.documents import preparation
from backend.tests.order_helpers import ORDERS, Staff, error_code, payment_body, staff  # noqa: F401
from backend.tests.portal_helpers import key, portal, portal_printing, set_print_options  # noqa: F401
from backend.tests.portal_helpers import start as wifi_start
from backend.tests.pricing_helpers import ok
from backend.tests.test_online_portal import printing, sent_online_order, server, set_online, start, web  # noqa: F401
from backend.tests.test_print_jobs import JOBS, attempt_body

PAYMENTS = "/api/v1/payments"


def claim(web: TestClient, token: str, transaction_id: str) -> Any:
    return web.post("/api/track/momo", json={"transaction_id": transaction_id}, headers={"X-Portal-Token": token})


def online_order(client: TestClient, staff: Staff, database: Database, settings: Settings, web: TestClient) -> tuple[str, dict[str, Any]]:  # noqa: F811
    """A sent online order, accepted by the shop, its file ready to print."""
    set_online(database)
    token = sent_online_order(web)
    with database.read() as session:
        order_id = session.query(Order.id).filter(Order.online.is_(True)).scalar()
    order = ok(client.get(f"{ORDERS}/{order_id}", headers=staff.owner.headers))
    ok(client.post(f"{ORDERS}/{order_id}/accept", json={"version": order["version"]}, headers=staff.owner.headers))
    while preparation.prepare_next(database, settings.documents_dir) is not None:
        pass
    return token, ok(client.get(f"{ORDERS}/{order_id}", headers=staff.owner.headers))


def document_of(database: Database, order_id: str) -> str:
    with database.read() as session:
        return str(session.query(Document.id).filter(Document.order_id == uuid.UUID(order_id)).scalar())


def test_online_ordering_needs_the_shops_momo_number(
    client: TestClient, web: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    service = portal_printing(client, staff.owner)
    ok(set_print_options(client, staff.owner, service["id"]))  # phone ordering works, but no MoMo details
    set_online(database)
    refused = start(web)
    assert error_code(refused) == (503, "momo_not_offered")


def test_the_customer_sends_the_momo_id_and_staff_see_it(
    client: TestClient,
    web: TestClient,
    portal: TestClient,  # noqa: F811
    database: Database,
    settings: Settings,
    staff: Staff,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
) -> None:
    token, order = online_order(client, staff, database, settings, web)
    tracked = ok(web.get("/api/track", headers={"X-Portal-Token": token}))
    assert tracked["payment"]["online"] is True and tracked["payment"]["momo_claim_id"] is None

    assert error_code(claim(web, token, "no!")) == (422, "invalid_transaction_id")
    tracked = ok(claim(web, token, " mp2412 25.1234 "))
    assert (tracked["payment"]["momo_claim_id"], tracked["payment"]["choice"], tracked["payment"]["status"]) == (
        "MP241225.1234",
        "mobile_money",
        "processing",
    )
    detail = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.cashier.headers))
    assert detail["online"] is True and detail["momo_claim_id"] == "MP241225.1234" and detail["momo_claim_at"]
    ok(claim(web, token, "MP241225.9999"))  # a typo corrected before the shop records it
    assert ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.cashier.headers))["momo_claim_id"] == "MP241225.9999"

    # A Wi-Fi order is paid at the counter: no MoMo ID box.
    wifi_token = wifi_start(portal, key)["token"]
    assert claim(portal, wifi_token, "MP241225.1234").status_code == 409

    # Once paid in full it cannot change any more.
    total = detail["pricing"]["total_pesewas"]
    amount = f"{total // 100}.{total % 100:02d}"
    body = payment_body(client, staff.cashier, "mobile_money", amount, transaction_id="MP241225.9999")
    assert client.post(f"{PAYMENTS}/orders/{order['id']}", json=body, headers=staff.cashier.headers).status_code == 201
    assert error_code(claim(web, token, "MP241225.0000")) == (409, "already_paid")


def test_an_online_order_is_printed_only_when_paid_in_full(
    client: TestClient,
    web: TestClient,
    database: Database,
    settings: Settings,
    staff: Staff,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token, order = online_order(client, staff, database, settings, web)
    document_id = document_of(database, order["id"])
    refused = client.post(JOBS, json=attempt_body(client, staff.operator, document_id), headers=staff.operator.headers)
    assert error_code(refused) == (409, "payment_required")

    # The database refuses it too, if the service's check were ever missed.
    monkeypatch.setattr(printing_service, "_require_paid_if_online", lambda _session, _order_id: None)
    attempt = ok(client.post(JOBS, json=attempt_body(client, staff.operator, document_id), headers=staff.operator.headers), 201)
    with pytest.raises(IntegrityError, match="fully paid"):
        with database.transaction() as session:
            session.execute(update(PrintAttempt).where(PrintAttempt.id == uuid.UUID(attempt["id"])).values(submitted_at=clock.utc_now(), outcome="submitted"))
    monkeypatch.undo()

    total = order["pricing"]["total_pesewas"]
    assert total and total > 1
    half = f"{(total // 2) // 100}.{(total // 2) % 100:02d}"
    rest = total - total // 2
    ok(client.post(f"{PAYMENTS}/orders/{order['id']}", json=payment_body(client, staff.cashier, "mobile_money", half), headers=staff.cashier.headers), 201)
    submitted = client.post(f"{JOBS}/{attempt['id']}/submitted", json={"printer_name": "Shop Laser", "manually_confirmed": False}, headers=staff.operator.headers)
    assert error_code(submitted) == (409, "payment_required")  # part paid is not enough

    body = payment_body(client, staff.cashier, "mobile_money", f"{rest // 100}.{rest % 100:02d}")
    ok(client.post(f"{PAYMENTS}/orders/{order['id']}", json=body, headers=staff.cashier.headers), 201)
    ok(client.post(f"{JOBS}/{attempt['id']}/submitted", json={"printer_name": "Shop Laser", "manually_confirmed": False}, headers=staff.operator.headers))
