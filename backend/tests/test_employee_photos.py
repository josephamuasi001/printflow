"""I2: employee pictures, set by the Owner/Admin only.

Uploads are redrawn as a 256 x 256 PNG and never stored as sent; the audit
log records who changed whose picture, never the picture.
"""

from __future__ import annotations

import struct
import uuid
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.db.session import Database
from backend.app.models.employee_photo import EmployeePhoto
from backend.app.services import employee_photos
from backend.tests.auth_helpers import (
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    details_of,
    login_token,
    session_headers,
    setup_owner,
)

EMPLOYEES = "/api/v1/employees"


def picture(width: int, height: int, kind: str = "png", grey: int = 90) -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), kind == "png")
    pixmap.clear_with(grey)
    return pixmap.tobytes("jpg" if kind == "jpeg" else "png")


@pytest.fixture
def owner(client: TestClient) -> dict[str, Any]:
    body = setup_owner(client)
    return {"id": body["employee"]["id"], "headers": session_headers(body["session_token"])}


def put_picture(client: TestClient, who: dict[str, str], employee_id: str, data: bytes) -> Any:
    return client.put(f"{EMPLOYEES}/{employee_id}/picture", content=data, headers={**who, "Content-Type": "application/octet-stream"})


# --- the picture itself ----------------------------------------------------------------------------


@pytest.mark.parametrize(("width", "height", "kind"), [(600, 300, "png"), (300, 900, "jpeg"), (256, 256, "png"), (40, 30, "jpeg")])
def test_every_picture_becomes_a_256_square_png(width: int, height: int, kind: str) -> None:
    photo = employee_photos.make_photo(picture(width, height, kind))
    drawn = pymupdf.Pixmap(photo.png)
    assert photo.png.startswith(employee_photos.PNG_SIGNATURE)
    assert (drawn.width, drawn.height, drawn.alpha) == (256, 256, 0)


def test_hidden_text_in_the_upload_does_not_survive() -> None:
    # A PNG with a text chunk (where cameras and editors hide data) after the image.
    original = picture(300, 300)
    secret = b"Location: 5.6037N 0.1870W"
    chunk = struct.pack(">I", len(secret) + 8) + b"tEXt" + b"Comment\x00" + secret + b"\x00\x00\x00\x00"
    with_secret = original[:-12] + chunk + original[-12:]
    assert secret in with_secret
    assert secret not in employee_photos.make_photo(with_secret).png


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", "empty_file"),
        (b"GIF89a....", "not_a_picture"),
        (b"%PDF-1.7 not a picture", "not_a_picture"),
        (employee_photos.PNG_SIGNATURE + b"broken" * 20, "not_a_picture"),
        (
            employee_photos.PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 60_000, 60_000) + b"\x08\x02\x00\x00\x00" + b"\x00" * 16,
            "picture_too_large",
        ),
    ],
)
def test_what_is_not_a_usable_picture_is_refused(data: bytes, code: str) -> None:
    with pytest.raises(employee_photos.PhotoError) as caught:
        employee_photos.make_photo(data)
    assert caught.value.code == code


# --- the Owner/Admin sets, shows and removes pictures ----------------------------------------------


def test_the_admin_sets_and_removes_an_employees_picture(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    staff_id = str(add_employee(database, "kofi", role="cashier", full_name="Kofi Mensah"))
    changed = put_picture(client, owner["headers"], staff_id, picture(800, 600, "jpeg"))
    assert changed.status_code == 200, changed.text
    version = changed.json()["photo_version"]
    assert version and len(version) == 16

    listed = {e["id"]: e for e in client.get(EMPLOYEES, headers=owner["headers"]).json()["employees"]}
    assert listed[staff_id]["photo_version"] == version and listed[owner["id"]]["photo_version"] is None
    shown = client.get(f"{EMPLOYEES}/{staff_id}/picture", headers=owner["headers"])
    assert shown.headers["content-type"] == "image/png" and shown.headers["cache-control"] == "no-store"
    assert pymupdf.Pixmap(shown.content).width == 256

    # The employee sees their own picture, but cannot change it.
    staff = session_headers(login_token(client, "kofi", STAFF_PASSWORD))
    me = client.get("/api/v1/auth/me", headers=staff).json()["employee"]
    assert me["photo_version"] == version
    assert client.get("/api/v1/auth/me/picture", headers=staff).content == shown.content
    assert put_picture(client, staff, staff_id, picture(100, 100)).status_code == 403
    assert client.delete(f"{EMPLOYEES}/{staff_id}/picture", headers=staff).status_code == 403
    assert client.get(f"{EMPLOYEES}/{owner['id']}/picture", headers=staff).status_code == 403

    # A rename keeps the picture on screen.
    renamed = client.patch(f"{EMPLOYEES}/{staff_id}", json={"full_name": "Kofi K. Mensah"}, headers=owner["headers"])
    assert renamed.json()["photo_version"] == version

    removed = client.delete(f"{EMPLOYEES}/{staff_id}/picture", headers=owner["headers"])
    assert removed.status_code == 200 and removed.json()["photo_version"] is None
    assert client.get("/api/v1/auth/me/picture", headers=staff).status_code == 404

    actions = [(row.action, row.target_id) for row in audit_rows(database) if row.action.startswith("employee.picture")]
    assert actions == [("employee.picture_set", staff_id), ("employee.picture_removed", staff_id)]
    for row in audit_rows(database):
        if row.action.startswith("employee.picture"):
            assert details_of(row) == {"own_picture": False}


def test_the_admin_can_set_their_own_picture_and_the_same_picture_twice_is_one_change(
    client: TestClient, database: Database, owner: dict[str, Any]
) -> None:
    data = picture(400, 400)
    first = put_picture(client, owner["headers"], owner["id"], data).json()["photo_version"]
    again = put_picture(client, owner["headers"], owner["id"], data).json()["photo_version"]
    assert first == again
    assert client.get("/api/v1/auth/me", headers=owner["headers"]).json()["employee"]["photo_version"] == first
    rows = audit_rows(database, "employee.picture_set")
    assert len(rows) == 1 and details_of(rows[0]) == {"own_picture": True}
    with database.read() as session:
        stored = session.scalars(select(EmployeePhoto)).all()
    assert len(stored) == 1 and stored[0].png.startswith(employee_photos.PNG_SIGNATURE)


def test_uploads_are_checked_before_anything_is_stored(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    refused = put_picture(client, owner["headers"], owner["id"], b"not a picture at all")
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "not_a_picture"
    too_big = put_picture(client, owner["headers"], owner["id"], b"\x00" * (employee_photos.UPLOAD_MAX_BYTES + 1))
    assert too_big.status_code == 413 and too_big.json()["error"]["code"] == "file_too_large"
    missing = put_picture(client, owner["headers"], str(uuid.uuid4()), picture(50, 50))
    assert missing.status_code == 404
    with database.read() as session:
        assert session.scalars(select(EmployeePhoto)).all() == []
    assert audit_rows(database, "employee.picture_set") == []


def test_the_database_refuses_a_picture_that_is_not_a_small_png(database: Database, owner: dict[str, Any]) -> None:
    from sqlalchemy.exc import IntegrityError

    from backend.app.db import clock

    employee_id = uuid.UUID(owner["id"])
    with pytest.raises(IntegrityError):
        with database.transaction() as session:
            session.add(
                EmployeePhoto(
                    employee_id=employee_id,
                    png=b"x" * 300_001,
                    sha256="0" * 64,
                    updated_at=clock.utc_now(),
                    updated_by_employee_id=employee_id,
                )
            )
