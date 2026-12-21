"""M3: moving a shop off this PC as a checked copy, and bringing one in.

The Desktop and USB drives are replaced by temporary folders; the shop's
real files are those of the test's own temporary installation.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import __main__ as entry
from backend.app.core.config import Settings
from backend.app.services import shop_transfer
from backend.tests.auth_helpers import OWNER_PASSWORD
from backend.tests.order_helpers import Staff, error_code, staff  # noqa: F401
from backend.tests.pricing_helpers import ok

MOVE = "/api/v1/settings/move-off"


@pytest.fixture
def places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    desktop = tmp_path / "Desktop"
    usb = tmp_path / "USB"
    desktop.mkdir()
    usb.mkdir()
    found = [
        shop_transfer.Destination("desktop", "Desktop", desktop),
        shop_transfer.Destination("E", "USB drive (E:)", usb),
    ]
    monkeypatch.setattr(shop_transfer, "destinations", lambda: list(found))
    return {"desktop": desktop, "usb": usb}


@pytest.fixture
def named_shop(client: TestClient, staff: Staff, settings: Settings) -> Settings:  # noqa: F811
    ok(client.put("/api/v1/settings/shop", json={"name": "Wa Print Shop"}, headers=staff.owner.headers))
    documents = settings.documents_dir / "originals" / "ab"
    documents.mkdir(parents=True)
    (documents / "thesis.pdf").write_bytes(b"%PDF-1.7 the customer's file")
    return settings


def _move(client: TestClient, who: Any, **body: Any) -> Any:
    payload = {"destination": "E", "password": OWNER_PASSWORD, "confirm_name": "wa print shop", **body}
    return client.post(MOVE, json=payload, headers=who.headers)


def _audit_actions(database_file: Path) -> list[tuple[str, str]]:
    connection = sqlite3.connect(f"file:{database_file.as_posix()}?mode=ro", uri=True)
    try:
        return [tuple(row) for row in connection.execute("SELECT action, outcome FROM audit_log ORDER BY id")]
    finally:
        connection.close()


def test_destinations_are_the_desktop_and_usb_drives(client: TestClient, staff: Staff, places: dict[str, Path]) -> None:  # noqa: F811
    body = ok(client.get(f"{MOVE}/destinations", headers=staff.owner.headers))
    assert body == {"destinations": [{"id": "desktop", "label": "Desktop"}, {"id": "E", "label": "USB drive (E:)"}]}


def test_move_off_makes_a_checked_copy_that_brings_the_shop_back(
    client: TestClient, staff: Staff, named_shop: Settings, places: dict[str, Path], tmp_path: Path  # noqa: F811
) -> None:
    result = ok(_move(client, staff.owner))
    copy = Path(result["copy_path"])
    assert copy.parent == places["usb"] and copy.name.startswith("PrintFlow shop - Wa Print Shop - ")
    assert (copy / "documents" / "originals" / "ab" / "thesis.pdf").read_bytes() == b"%PDF-1.7 the customer's file"
    manifest = json.loads((copy / "printflow-shop.json").read_text(encoding="utf-8"))
    assert manifest["shop_name"] == "Wa Print Shop" and manifest["format"] == "printflow-shop-copy"
    assert result["files"] == len(manifest["files"])
    # The move is in the copy's own audit log.
    assert ("shop.move_off_started", "success") in _audit_actions(copy / "data" / "printflow.db")

    # What the desktop app runs before removing the shop: the copy holds it all.
    shop_transfer.verify_against_shop(copy, named_shop.data_dir)
    # What another PC runs to bring it in.
    target = tmp_path / "other-pc-shop"
    target.mkdir()
    info = shop_transfer.import_copy(copy, target)
    assert info.shop_name == "Wa Print Shop"
    assert (target / "documents" / "originals" / "ab" / "thesis.pdf").is_file()
    connection = sqlite3.connect(target / "data" / "printflow.db")
    try:
        assert connection.execute("SELECT value FROM app_metadata WHERE key = 'shop.name'").fetchone() == ("Wa Print Shop",)
    finally:
        connection.close()
    assert [copy_info.shop_name for copy_info in shop_transfer.list_copies()] == ["Wa Print Shop"]


def test_damaged_or_changed_copies_are_refused(
    client: TestClient, staff: Staff, named_shop: Settings, places: dict[str, Path], tmp_path: Path  # noqa: F811
) -> None:
    copy = Path(ok(_move(client, staff.owner))["copy_path"])

    # The shop gets a new file after the copy: removing it now would lose that file.
    late = named_shop.documents_dir / "originals" / "ab" / "late.pdf"
    late.write_bytes(b"%PDF late")
    with pytest.raises(shop_transfer.ShopTransferError) as changed:
        shop_transfer.verify_against_shop(copy, named_shop.data_dir)
    assert changed.value.code == "copy_out_of_date"
    late.unlink()

    # A copy of another shop never counts as this shop's copy.
    other = tmp_path / "other"
    (other / "data").mkdir(parents=True)
    connection = sqlite3.connect(other / "data" / "printflow.db")
    connection.execute("CREATE TABLE app_metadata (key TEXT PRIMARY KEY, value TEXT)")
    connection.execute("INSERT INTO app_metadata VALUES ('installation_id', 'someone-else')")
    connection.commit()
    connection.close()
    with pytest.raises(shop_transfer.ShopTransferError) as wrong:
        shop_transfer.verify_against_shop(copy, other)
    assert wrong.value.code == "wrong_shop"

    # A changed or extra file in the copy.
    (copy / "documents" / "originals" / "ab" / "thesis.pdf").write_bytes(b"tampered")
    with pytest.raises(shop_transfer.ShopTransferError) as damaged:
        shop_transfer.verify_copy(copy)
    assert damaged.value.code == "copy_damaged"
    (copy / "documents" / "originals" / "ab" / "thesis.pdf").write_bytes(b"%PDF-1.7 the customer's file")
    shop_transfer.verify_copy(copy)
    (copy / "documents" / "extra.txt").write_text("not in the list")
    with pytest.raises(shop_transfer.ShopTransferError):
        shop_transfer.verify_copy(copy)

    # Bringing in needs an empty folder.
    target = tmp_path / "busy"
    target.mkdir()
    (target / "something").write_text("x")
    (copy / "documents" / "extra.txt").unlink()
    with pytest.raises(shop_transfer.ShopTransferError) as busy:
        shop_transfer.import_copy(copy, target)
    assert busy.value.code == "target_not_empty"


def test_move_off_needs_the_owner_password_and_the_shop_name(
    client: TestClient, staff: Staff, named_shop: Settings, places: dict[str, Path]  # noqa: F811
) -> None:
    assert error_code(_move(client, staff.owner, password="wrong-password-123")) == (403, "current_password_incorrect")
    assert error_code(_move(client, staff.owner, confirm_name="Another Shop")) == (422, "name_mismatch")
    assert error_code(_move(client, staff.owner, destination="Z")) == (422, "destination_unavailable")
    assert error_code(_move(client, staff.cashier))[0] == 403
    assert error_code(client.get(f"{MOVE}/destinations", headers=staff.cashier.headers))[0] == 403
    assert list(places["usb"].iterdir()) == [] and list(places["desktop"].iterdir()) == []


def test_helpers_only_accept_listed_copies(
    client: TestClient, staff: Staff, named_shop: Settings, places: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]  # noqa: F811
) -> None:
    copy = Path(ok(_move(client, staff.owner))["copy_path"])
    assert entry.shop_copy_cli("--verify-shop-copy", [str(copy), str(named_shop.data_dir)]) == entry.EXIT_OK
    assert json.loads(capsys.readouterr().out) == {"ok": True}

    elsewhere = tmp_path / "elsewhere"
    copy.rename(elsewhere)  # a perfectly good copy, but not on the Desktop or a USB drive
    assert entry.shop_copy_cli("--verify-shop-copy", [str(elsewhere), str(named_shop.data_dir)]) != entry.EXIT_OK
    assert entry.shop_copy_cli("--list-shop-copies", []) == entry.EXIT_OK
    assert json.loads(capsys.readouterr().out) == []


def test_test_places_are_never_used_by_the_installed_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import sys

    monkeypatch.setenv(shop_transfer.TEST_PLACES_ENV, str(tmp_path))
    assert [place.path for place in shop_transfer.destinations()] == [tmp_path]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert tmp_path not in [place.path for place in shop_transfer.destinations()]
