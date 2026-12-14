"""Customers (Phase 5 M1): records, phone rules, search, archive, permissions, privacy."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from backend.app.auth.sessions import authenticate
from backend.app.core.config import Settings
from backend.app.core.logging_config import setup_logging
from backend.app.db.session import Database
from backend.app.models.customer import Customer
from backend.app.models.employee import Employee
from backend.app.services import customers as customer_service
from backend.tests.auth_helpers import (
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    details_of,
    login_token,
    session_headers,
    setup_owner,
)
from backend.tests.conftest import AUTH_HEADERS, TEST_TOKEN

BASE = "/api/v1/customers"


@pytest.fixture
def owner(client: TestClient) -> dict[str, Any]:
    body = setup_owner(client)
    return {"id": uuid.UUID(body["employee"]["id"]), "headers": session_headers(body["session_token"])}


@pytest.fixture
def cashier(client: TestClient, database: Database, owner: dict[str, Any]) -> dict[str, Any]:
    employee_id = add_employee(database, "kofi", role="cashier", full_name="Kofi Mensah")
    return {"id": employee_id, "headers": session_headers(login_token(client, "kofi", STAFF_PASSWORD))}


@pytest.fixture
def operator(client: TestClient, database: Database, owner: dict[str, Any]) -> dict[str, Any]:
    add_employee(database, "esi", role="operator", full_name="Esi Asante")
    return {"headers": session_headers(login_token(client, "esi", STAFF_PASSWORD))}


def _create(client: TestClient, who: dict[str, Any], full_name: str = "Ama Owusu", phone: str = "024 123 4567") -> Any:
    return client.post(BASE, json={"full_name": full_name, "phone": phone}, headers=who["headers"])


def _created(client: TestClient, who: dict[str, Any], **body: str) -> dict[str, Any]:
    response = _create(client, who, **body)
    assert response.status_code == 201, response.text
    return dict(response.json())


def _search(client: TestClient, who: dict[str, Any], **params: Any) -> dict[str, Any]:
    response = client.get(BASE, params=params, headers=who["headers"])
    assert response.status_code == 200, response.text
    return dict(response.json())


def _names(body: dict[str, Any]) -> list[str]:
    return [c["full_name"] for c in body["customers"]]


# --- creating ---------------------------------------------------------------------


def test_cashier_creates_customer(client: TestClient, database: Database, cashier: dict[str, Any]) -> None:
    response = _create(client, cashier, full_name="  Ama   Owusu ", phone="  024 123-4567 ")
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    customer = body["customer"]
    assert customer["full_name"] == "Ama Owusu"  # extra spaces collapsed
    assert customer["phone"] == "024 123-4567"  # as typed, only the ends trimmed
    assert customer["is_active"] is True and customer["archived_at"] is None
    assert body["same_phone"] == []
    assert "phone_digits" not in customer
    with database.read() as session:
        row = session.get(Customer, uuid.UUID(customer["id"]))
        assert row is not None
        assert (row.phone_digits, row.created_by_employee_id) == ("0241234567", cashier["id"])
        assert row.id.version == 7
    (entry,) = audit_rows(database, "customer.created")
    assert (entry.actor_employee_id, entry.target_type, entry.target_id) == (cashier["id"], "customer", customer["id"])
    assert entry.details is None


def test_owner_can_create_customer(client: TestClient, owner: dict[str, Any]) -> None:
    assert _create(client, owner).status_code == 201


@pytest.mark.parametrize(
    "phone",
    [
        "0241234567",
        "+233 24 123 4567",
        "(024) 123.4567",
        "024-123-4567",
        "123456789",  # 9 digits: the minimum
        "123456789012345",  # 15 digits: the maximum
        "+44 20 7946 0958",
    ],
)
def test_valid_phone_numbers(client: TestClient, cashier: dict[str, Any], phone: str) -> None:
    response = _create(client, cashier, phone=phone)
    assert response.status_code == 201, response.text
    assert response.json()["customer"]["phone"] == phone


@pytest.mark.parametrize(
    "phone",
    [
        "   ",
        "12345678",  # 8 digits
        "1234567890123456",  # 16 digits
        "024-ABC-4567",
        "++233241234567",
        "0241234567+",
        "024\t1234567",
        "٠٢٤١٢٣٤٥٦٧",  # Arabic-Indic digits: digits, but not 0-9
        "0 2 4 1 2 3 4 5 6 7 8 9 0 1 2 3",  # longer than 30 characters
        "024 123 4567 ext 5",
    ],
)
def test_invalid_phone_numbers(client: TestClient, database: Database, cashier: dict[str, Any], phone: str) -> None:
    response = _create(client, cashier, phone=phone)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_phone"
    assert phone.strip() not in error["message"] or not phone.strip()
    assert audit_rows(database, "customer.created") == []


@pytest.mark.parametrize("full_name", ["   ", "A" * 101])
def test_invalid_names(client: TestClient, cashier: dict[str, Any], full_name: str) -> None:
    response = _create(client, cashier, full_name=full_name)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_full_name"


@pytest.mark.parametrize(
    "body",
    [
        {"full_name": "Ama Owusu"},  # phone missing
        {"phone": "0241234567"},  # name missing
        {"full_name": "", "phone": "0241234567"},
        {"full_name": "Ama Owusu", "phone": "0241234567", "email": "ama@example.com"},  # unknown field
    ],
)
def test_incomplete_or_unknown_fields_rejected(client: TestClient, cashier: dict[str, Any], body: dict[str, str]) -> None:
    response = client.post(BASE, json=body, headers=cashier["headers"])
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_shared_phone_is_allowed_and_reported(client: TestClient, cashier: dict[str, Any]) -> None:
    mother = _created(client, cashier, full_name="Akosua Owusu", phone="024 123 4567")
    archived = _created(client, cashier, full_name="Old Record", phone="0241234567")
    client.post(f"{BASE}/{archived['customer']['id']}/archive", headers=cashier["headers"])
    # Same number written the international way: still recognised.
    son = _created(client, cashier, full_name="Kwabena Owusu", phone="+233 24 123 4567")
    assert son["same_phone"] == [
        {"id": mother["customer"]["id"], "full_name": "Akosua Owusu", "phone": "024 123 4567"}
    ]  # archived customers are not suggested
    other = _created(client, cashier, full_name="Yaw Darko", phone="020 765 4321")
    assert other["same_phone"] == []


# --- reading and searching ----------------------------------------------------------


@pytest.fixture
def directory(client: TestClient, cashier: dict[str, Any]) -> dict[str, str]:
    people = {
        "Ama Owusu": "024 123 4567",
        "Kwame Owusu-Ansah": "+233 20 555 0101",
        "Abena Darko": "055 987 6543",
        "Yaw 100% Mensah": "027 111 2222",
        "Efua_Boateng": "026 333 4444",
    }
    ids = {}
    for name, phone in people.items():
        ids[name] = _created(client, cashier, full_name=name, phone=phone)["customer"]["id"]
    return ids


def test_list_is_ordered_by_name(client: TestClient, cashier: dict[str, Any], directory: dict[str, str]) -> None:
    body = _search(client, cashier)
    assert _names(body) == ["Abena Darko", "Ama Owusu", "Efua_Boateng", "Kwame Owusu-Ansah", "Yaw 100% Mensah"]
    assert (body["total"], body["limit"], body["offset"]) == (5, 50, 0)


def test_search_by_part_of_name_ignores_case(client: TestClient, cashier: dict[str, Any], directory: dict[str, str]) -> None:
    assert _names(_search(client, cashier, q="owu")) == ["Ama Owusu", "Kwame Owusu-Ansah"]
    assert _names(_search(client, cashier, q="  ABENA  ")) == ["Abena Darko"]


def test_search_by_part_of_phone_number(client: TestClient, cashier: dict[str, Any], directory: dict[str, str]) -> None:
    assert _names(_search(client, cashier, q="123 45")) == ["Ama Owusu"]
    assert _names(_search(client, cashier, q="0101")) == ["Kwame Owusu-Ansah"]
    assert _names(_search(client, cashier, q="+233")) == ["Kwame Owusu-Ansah"]
    # Fewer than 3 digits is not searched as a phone number (it would match nearly everyone).
    assert _search(client, cashier, q="02")["total"] == 0


def test_search_wildcards_are_literal(client: TestClient, cashier: dict[str, Any], directory: dict[str, str]) -> None:
    assert _names(_search(client, cashier, q="%")) == ["Yaw 100% Mensah"]
    assert _names(_search(client, cashier, q="_")) == ["Efua_Boateng"]


def test_archived_customers_hidden_unless_requested(client: TestClient, cashier: dict[str, Any], directory: dict[str, str]) -> None:
    client.post(f"{BASE}/{directory['Abena Darko']}/archive", headers=cashier["headers"])
    assert "Abena Darko" not in _names(_search(client, cashier))
    body = _search(client, cashier, include_archived=True)
    assert body["total"] == 5
    assert _names(body)[-1] == "Abena Darko"  # archived customers listed last
    assert body["customers"][-1]["is_active"] is False


def test_paging(client: TestClient, cashier: dict[str, Any], directory: dict[str, str]) -> None:
    first = _search(client, cashier, limit=2)
    second = _search(client, cashier, limit=2, offset=2)
    last = _search(client, cashier, limit=2, offset=4)
    assert _names(first) + _names(second) + _names(last) == _names(_search(client, cashier))
    assert first["total"] == second["total"] == last["total"] == 5


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"q": "x" * 101}, {"limit": "many"}]
)
def test_bad_list_parameters(client: TestClient, cashier: dict[str, Any], params: dict[str, Any]) -> None:
    response = client.get(BASE, params=params, headers=cashier["headers"])
    assert response.status_code == 422


def test_get_one_customer(client: TestClient, cashier: dict[str, Any], directory: dict[str, str]) -> None:
    response = client.get(f"{BASE}/{directory['Ama Owusu']}", headers=cashier["headers"])
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert (response.json()["full_name"], response.json()["phone"]) == ("Ama Owusu", "024 123 4567")
    missing = client.get(f"{BASE}/{uuid.uuid4()}", headers=cashier["headers"])
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "not_found")
    assert client.get(f"{BASE}/not-a-uuid", headers=cashier["headers"]).status_code == 422


# --- editing and archiving ----------------------------------------------------------------


def test_edit_name_and_phone(client: TestClient, database: Database, cashier: dict[str, Any]) -> None:
    first = _created(client, cashier, full_name="Ama Owusu", phone="024 123 4567")
    other = _created(client, cashier, full_name="Kofi Owusu", phone="020 765 4321")
    url = f"{BASE}/{other['customer']['id']}"

    renamed = client.patch(url, json={"full_name": "Kofi  Owusu-Ansah"}, headers=cashier["headers"])
    assert renamed.status_code == 200
    assert renamed.json()["customer"]["full_name"] == "Kofi Owusu-Ansah"
    assert renamed.json()["same_phone"] == []

    rephoned = client.patch(url, json={"phone": " 0241234567 "}, headers=cashier["headers"])
    assert rephoned.json()["customer"]["phone"] == "0241234567"
    assert [c["id"] for c in rephoned.json()["same_phone"]] == [first["customer"]["id"]]

    unchanged = client.patch(url, json={"full_name": "Kofi Owusu-Ansah", "phone": "0241234567"}, headers=cashier["headers"])
    assert unchanged.status_code == 200

    entries = audit_rows(database, "customer.updated")
    assert [details_of(e) for e in entries] == [{"name_changed": True}, {"phone_changed": True}]  # no-op not audited


def test_edit_validation(client: TestClient, cashier: dict[str, Any]) -> None:
    url = f"{BASE}/{_created(client, cashier)['customer']['id']}"
    assert client.patch(url, json={"phone": "123"}, headers=cashier["headers"]).json()["error"]["code"] == "invalid_phone"
    assert client.patch(url, json={"full_name": "  "}, headers=cashier["headers"]).json()["error"]["code"] == "invalid_full_name"
    assert client.patch(url, json={"email": "x@example.com"}, headers=cashier["headers"]).status_code == 422
    missing = client.patch(f"{BASE}/{uuid.uuid4()}", json={"full_name": "X Y"}, headers=cashier["headers"])
    assert missing.status_code == 404


def test_archive_and_restore(client: TestClient, database: Database, cashier: dict[str, Any]) -> None:
    customer_id = _created(client, cashier)["customer"]["id"]
    url = f"{BASE}/{customer_id}"

    archived = client.post(f"{url}/archive", headers=cashier["headers"])
    assert archived.status_code == 200 and archived.json()["is_active"] is False
    first_time = archived.json()["archived_at"]
    again = client.post(f"{url}/archive", headers=cashier["headers"])
    assert again.json()["archived_at"] == first_time  # archiving twice keeps the first time

    blocked = client.patch(url, json={"full_name": "New Name"}, headers=cashier["headers"])
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "customer_archived")
    assert client.get(url, headers=cashier["headers"]).status_code == 200  # still readable

    restored = client.post(f"{url}/unarchive", headers=cashier["headers"])
    assert restored.json()["is_active"] is True
    client.post(f"{url}/unarchive", headers=cashier["headers"])
    assert client.patch(url, json={"full_name": "New Name"}, headers=cashier["headers"]).status_code == 200

    assert len(audit_rows(database, "customer.archived")) == 1
    assert len(audit_rows(database, "customer.unarchived")) == 1
    with database.read() as session:
        assert session.get(Customer, uuid.UUID(customer_id)) is not None  # never deleted


# --- permissions ---------------------------------------------------------------------------


def _every_route(customer_id: str) -> list[tuple[str, str, dict[str, Any] | None]]:
    return [
        ("GET", BASE, None),
        ("POST", BASE, {"full_name": "Ama Owusu", "phone": "0241234567"}),
        ("GET", f"{BASE}/{customer_id}", None),
        ("PATCH", f"{BASE}/{customer_id}", {"full_name": "Changed Name"}),
        ("POST", f"{BASE}/{customer_id}/archive", None),
        ("POST", f"{BASE}/{customer_id}/unarchive", None),
    ]


def test_operator_is_refused_everywhere(
    client: TestClient, database: Database, cashier: dict[str, Any], operator: dict[str, Any]
) -> None:
    customer_id = _created(client, cashier)["customer"]["id"]
    for method, url, body in _every_route(customer_id):
        response = client.request(method, url, json=body, headers=operator["headers"])
        assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden"), (method, url)
        assert "Ama" not in response.text and "0241234567" not in response.text
    assert len(audit_rows(database, "auth.permission_denied")) == 6
    with database.read() as session:
        row = session.get(Customer, uuid.UUID(customer_id))
        assert row is not None and row.full_name == "Ama Owusu" and not row.is_archived


def test_signed_out_requests_are_refused(client: TestClient, cashier: dict[str, Any]) -> None:
    customer_id = _created(client, cashier)["customer"]["id"]
    for method, url, body in _every_route(customer_id):
        no_session = client.request(method, url, json=body, headers=AUTH_HEADERS)
        assert (no_session.status_code, no_session.json()["error"]["code"]) == (401, "session_invalid")
        no_token = client.request(method, url, json=body)
        assert no_token.status_code == 401


def test_demoted_employee_is_refused_inside_the_transaction(
    client: TestClient, database: Database, cashier: dict[str, Any]
) -> None:
    """The route checked the permission; the role changed before the write."""
    token = login_token(client, "kofi", STAFF_PASSWORD)
    context = authenticate(database, token)
    with database.transaction() as session:
        session.execute(update(Employee).where(Employee.id == cashier["id"]).values(role="operator"))
    with pytest.raises(customer_service.NotPermittedError):
        customer_service.create_customer(database, context, full_name="Ama Owusu", phone="0241234567")
    assert customer_service.search_customers(database).total == 0


# --- database safeguards ---------------------------------------------------------------------


def test_database_rejects_invalid_phone_digits(database: Database, cashier: dict[str, Any]) -> None:
    with database.engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        assert raw is not None
        for digits in ("12345678", "1234567890123456", "02412345a7"):
            with pytest.raises(sqlite3.IntegrityError, match="phone_digits_format"):
                raw.execute(
                    "INSERT INTO customers (id, full_name, phone, phone_digits, created_by_employee_id, created_at, updated_at)"
                    " VALUES (?, 'X', 'x', ?, ?, '2026-01-01 00:00:00.000000', '2026-01-01 00:00:00.000000')",
                    (uuid.uuid4().hex, digits, cashier["id"].hex),
                )


def test_employee_with_customers_cannot_be_deleted(client: TestClient, database: Database, cashier: dict[str, Any]) -> None:
    _created(client, cashier)
    with database.engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        assert raw is not None
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("DELETE FROM employees WHERE id = ?", (cashier["id"].hex,))


# --- privacy --------------------------------------------------------------------------------


@pytest.fixture
def log_file(settings: Settings) -> Iterator[Path]:
    path = setup_logging(settings.log_dir, "DEBUG", secrets=[TEST_TOKEN])
    yield path
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()


def test_names_and_phones_stay_out_of_logs_and_audit(
    client: TestClient, database: Database, cashier: dict[str, Any], log_file: Path
) -> None:
    name, phone, new_name, new_phone = "Yaa Asantewaa Testname", "055 987 6543", "Nana Yaa Renamed", "0209998887"
    created = _created(client, cashier, full_name=name, phone=phone)
    customer_id = created["customer"]["id"]
    _search(client, cashier, q="Asantewaa")
    _search(client, cashier, q="987 65")
    client.patch(f"{BASE}/{customer_id}", json={"full_name": new_name, "phone": new_phone}, headers=cashier["headers"])
    bad = client.post(BASE, json={"full_name": "Secret Person", "phone": "0201234 ABC"}, headers=cashier["headers"])
    assert bad.status_code == 422 and "0201234 ABC" not in bad.text and "Secret Person" not in bad.text
    client.post(f"{BASE}/{customer_id}/archive", headers=cashier["headers"])

    for handler in logging.getLogger().handlers:
        handler.flush()
    log_text = log_file.read_text(encoding="utf-8")
    assert "/api/v1/customers" in log_text  # the requests were logged...
    audit_text = " ".join(f"{r.action} {r.details}" for r in audit_rows(database))
    for value in (name, "Asantewaa", phone, "0559876543", "98765", new_name, new_phone, "Secret Person", "0201234"):
        assert value not in log_text, value  # ...without personal data
        assert value not in audit_text, value
