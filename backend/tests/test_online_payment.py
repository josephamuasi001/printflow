"""Online orders pay and print like Wi-Fi and phone orders (owner's correction, 0022).

The customer pays by cash at the counter or by MoMo. A customer paying by MoMo
can type the transaction ID on the tracking page; staff see it on the order
(prefilled into the payment), check it and record the payment. Printing never
waits for the payment: the print is recorded with its price, an unpaid printed
order shows in the printed-but-unpaid list, and the day's money is handed over
and checked by the Owner/Admin.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.models.document import Document
from backend.app.models.order import Order
from backend.app.models.print_attempt import PrintAttempt
from backend.app.services import staff_report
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


def test_online_ordering_works_without_momo_and_the_customer_can_pay_cash(
    client: TestClient, web: TestClient, database: Database, settings: Settings, staff: Staff  # noqa: F811
) -> None:
    service = portal_printing(client, staff.owner)
    ok(set_print_options(client, staff.owner, service["id"]))  # no MoMo details
    token, order = online_order(client, staff, database, settings, web)
    headers = {"X-Portal-Token": token}
    assert error_code(web.post("/api/track/payment", json={"method": "mobile_money"}, headers=headers)) == (409, "momo_not_offered")
    tracked = ok(web.post("/api/track/payment", json={"method": "cash"}, headers=headers))
    assert (tracked["payment"]["online"], tracked["payment"]["choice"], tracked["payment"]["status"]) == (True, "cash", "processing")
    assert error_code(claim(web, token, "MP241225.1234")) == (409, "momo_not_offered")
    assert ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.cashier.headers))["payment_choice"] == "cash"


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


def test_an_online_order_prints_before_payment_and_shows_as_printed_unpaid(
    client: TestClient,
    web: TestClient,
    database: Database,
    settings: Settings,
    staff: Staff,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
) -> None:
    _token, order = online_order(client, staff, database, settings, web)
    document_id = document_of(database, order["id"])
    attempt = ok(client.post(JOBS, json=attempt_body(client, staff.operator, document_id), headers=staff.operator.headers), 201)
    sent = {"printer_name": "Shop Laser", "manually_confirmed": False}
    ok(client.post(f"{JOBS}/{attempt['id']}/submitted", json=sent, headers=staff.operator.headers))
    total = order["pricing"]["total_pesewas"]
    assert total and total > 1

    # Recorded with its price, and listed as printed but not paid.
    with database.read() as session:
        recorded = session.get(PrintAttempt, uuid.UUID(attempt["id"]))
        assert recorded is not None and recorded.submitted_at is not None and recorded.print_kind == "order" and recorded.line_value_pesewas == total
        unpaid = staff_report.printed_unpaid(session)
    assert [str(row.order_id) for row in unpaid] == [order["id"]]

    # The database no longer refuses it either (0022 dropped 0019's triggers).
    with database.read() as session:
        names = set(session.scalars(text("SELECT name FROM sqlite_master WHERE type = 'trigger'")))
    assert not names & {"trg_print_attempts_online_paid", "trg_print_attempts_online_paid_send"}

    # Paid in cash at the counter: off the list.
    body = payment_body(client, staff.cashier, "cash", f"{total // 100}.{total % 100:02d}")
    ok(client.post(f"{PAYMENTS}/orders/{order['id']}", json=body, headers=staff.cashier.headers), 201)
    with database.read() as session:
        assert staff_report.printed_unpaid(session) == []
