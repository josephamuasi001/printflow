"""Moving a shop off this PC, and bringing one in (M3).

A *shop copy* is a folder on the Desktop or a USB drive:

    PrintFlow shop - Kumasi Copy Centre - 2026-12-21 1530\\
        printflow-shop.json          what is in the copy (manifest)
        data\\printflow.db           a consistent, checked copy of the database
        documents\\...  backups\\...  every file, byte for byte

The manifest lists every file with its size and SHA-256 fingerprint, the
shop's name and its installation id (which ties the copy to its shop).

Moving off (the Owner/Admin, password and the shop's name typed again):
1. ``export_copy`` (the running backend) records the move in the audit log,
   then writes the copy and checks it by reading every file back.
2. The desktop app stops the backend and runs ``verify_against_shop``
   (``--verify-shop-copy``): the copy must be intact, belong to this shop and
   hold every document and backup the shop has. Only then does the desktop
   app remove the shop's folder. If anything fails, nothing is removed.

Bringing in: the desktop app lists copies (``--list-shop-copies``), and
``import_copy`` (``--import-shop-copy``) checks the chosen one and copies it
into a new, empty shop folder, checking every file again.

Copies are only ever written to, or read from, the Desktop or the root of a
removable drive, as found by this module; no path comes from the web page.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import shutil
import sqlite3
import string
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from backend.app import __version__
from backend.app.auth import passwords
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.config import Settings
from backend.app.db import clock
from backend.app.db.backup import BackupError, migration_revision, sha256_of, table_counts, verify_backup
from backend.app.db.engine import BUSY_TIMEOUT_MS
from backend.app.db.session import Database
from backend.app.models.app_metadata import INSTALLATION_ID_KEY, AppMetadata
from backend.app.models.employee import Employee
from backend.app.services import audit
from backend.app.services import auth as auth_service
from backend.app.services import orders as order_service
from backend.app.services import shop as shop_service

logger = logging.getLogger("printflow.shop_transfer")

FORMAT = "printflow-shop-copy"
FORMAT_VERSION = 1
MANIFEST_NAME = "printflow-shop.json"
DATABASE_PATH = "data/printflow.db"
# Everything a shop has besides its database. Logs and quarantine are left out.
COPIED_FOLDERS = ("documents", "backups")
SPACE_MARGIN_BYTES = 50 * 1024 * 1024
_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
DRIVE_REMOVABLE = 2


class ShopTransferError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Destination:
    id: str  # "desktop" or a drive letter such as "E"
    label: str
    path: Path


@dataclass(frozen=True)
class CopyResult:
    path: Path
    files: int
    bytes: int


@dataclass(frozen=True)
class CopyInfo:
    path: Path
    shop_name: str
    created_at: str
    installation_id: str
    bytes: int


# --- where copies may go --------------------------------------------------------------------


def _desktop_path() -> Path | None:
    """The signed-in Windows user's Desktop (also when OneDrive moved it)."""
    if os.name == "nt":
        try:
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

            desktop = GUID(0xB4BFCC3A, 0xDB2C, 0x424C, (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41))
            buffer = ctypes.c_wchar_p()
            shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
            if shell32.SHGetKnownFolderPath(ctypes.byref(desktop), 0, None, ctypes.byref(buffer)) == 0:
                try:
                    return Path(buffer.value or "")
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(buffer)  # type: ignore[attr-defined]
        except (OSError, AttributeError):
            pass
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME")
    return Path(home) / "Desktop" if home else None


def _removable_roots() -> list[tuple[str, Path]]:
    """USB drives and memory cards plugged in now: [("E", Path("E:/")), ...]."""
    if os.name != "nt":
        return []
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    mask = kernel32.GetLogicalDrives()
    roots = []
    for index, letter in enumerate(string.ascii_uppercase):
        if mask & (1 << index) and kernel32.GetDriveTypeW(f"{letter}:\\") == DRIVE_REMOVABLE:
            roots.append((letter, Path(f"{letter}:\\")))
    return roots


# Only when running from source (never in the installed, packaged backend):
# the end-to-end test of moving shops (M4) uses throwaway folders instead of
# the real Desktop and USB drives. Folders separated by ";".
TEST_PLACES_ENV = "PRINTFLOW_TEST_COPY_PLACES"


def _test_places() -> list[Destination] | None:
    import sys

    value = os.environ.get(TEST_PLACES_ENV)
    if not value or getattr(sys, "frozen", False):
        return None
    paths = [Path(part) for part in value.split(";") if part]
    return [
        Destination("desktop" if index == 0 else f"T{index}", "Desktop" if index == 0 else f"Test drive {index}", path)
        for index, path in enumerate(paths)
    ]


def destinations() -> list[Destination]:
    test_places = _test_places()
    if test_places is not None:
        return [place for place in test_places if place.path.is_dir()]
    found = []
    desktop = _desktop_path()
    if desktop is not None and desktop.is_dir():
        found.append(Destination("desktop", "Desktop", desktop))
    for letter, root in _removable_roots():
        if root.is_dir():
            found.append(Destination(letter, f"USB drive ({letter}:)", root))
    return found


def _destination(destination_id: str) -> Destination:
    for destination in destinations():
        if destination.id == destination_id:
            return destination
    raise ShopTransferError("destination_unavailable", "That place to save the copy is not available. Plug the USB drive in again, or choose the Desktop.")


# --- the manifest ----------------------------------------------------------------------------


def _files_under(root: Path, folders: Iterable[str]) -> list[Path]:
    """Every regular file under root/<folder>, sorted; links and other odd entries are refused."""
    found = []
    for folder in folders:
        base = root / folder
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                raise ShopTransferError("unexpected_link", f"The shop folder holds a link ({path.name}); copy it by hand.")
            if path.is_file():
                found.append(path)
    return found


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _installation_id(database_file: Path) -> str:
    connection = sqlite3.connect(f"file:{database_file.as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute("SELECT value FROM app_metadata WHERE key = ?", (INSTALLATION_ID_KEY,)).fetchone()
    finally:
        connection.close()
    if row is None:
        raise ShopTransferError("not_a_shop_database", "The copy's database does not belong to a PrintFlow shop.")
    return str(row[0])


def read_manifest(copy_dir: Path) -> dict[str, object]:
    try:
        manifest = json.loads((copy_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ShopTransferError("not_a_shop_copy", "This folder is not a PrintFlow shop copy.") from error
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT or manifest.get("version") != FORMAT_VERSION:
        raise ShopTransferError("not_a_shop_copy", "This folder is not a PrintFlow shop copy this version can read.")
    if not isinstance(manifest.get("files"), list) or not isinstance(manifest.get("shop_name"), str):
        raise ShopTransferError("not_a_shop_copy", "The shop copy's list of files is damaged.")
    return manifest


def verify_copy(copy_dir: Path) -> dict[str, object]:
    """Raise ShopTransferError unless every file in the copy matches its manifest exactly."""
    manifest = read_manifest(copy_dir)
    listed: dict[str, dict[str, object]] = {}
    for entry in manifest["files"]:  # type: ignore[union-attr]
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ShopTransferError("copy_damaged", "The shop copy's list of files is damaged.")
        relative = entry["path"]
        if relative.startswith("/") or ".." in Path(relative).parts or ":" in relative:
            raise ShopTransferError("copy_damaged", "The shop copy lists a file outside the copy.")
        listed[relative] = entry
    if DATABASE_PATH not in listed:
        raise ShopTransferError("copy_damaged", "The shop copy has no database.")
    present = {_relative(path, copy_dir) for path in _files_under(copy_dir, ("data", *COPIED_FOLDERS))}
    if present != set(listed):
        raise ShopTransferError("copy_damaged", "The shop copy is missing files or holds files it should not.")
    for relative, entry in listed.items():
        path = copy_dir / relative
        if path.stat().st_size != entry.get("size") or sha256_of(path) != entry.get("sha256"):
            raise ShopTransferError("copy_damaged", f"A file in the shop copy is damaged ({relative}).")
    database_file = copy_dir / DATABASE_PATH
    try:
        connection = sqlite3.connect(f"file:{database_file.as_posix()}?mode=ro", uri=True)
        try:
            if [row[0] for row in connection.execute("PRAGMA integrity_check")] != ["ok"]:
                raise ShopTransferError("copy_damaged", "The shop copy's database failed its check.")
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise ShopTransferError("copy_damaged", "The shop copy's database cannot be opened.") from error
    if _installation_id(database_file) != manifest.get("installation_id"):
        raise ShopTransferError("copy_damaged", "The shop copy's database does not match its list of files.")
    return manifest


# --- making a copy (the running backend, Owner/Admin) ---------------------------------------


def _folder_name(shop_name: str, now: datetime) -> str:
    safe = " ".join(_UNSAFE_NAME.sub(" ", shop_name).split()).strip(" .")[:60] or "Shop"
    return f"PrintFlow shop - {safe} - {now.strftime('%Y-%m-%d %H%M')}"


def _check_password(database: Database, actor: AuthContext, password: str) -> None:
    with database.read() as session:
        employee = session.get(Employee, actor.employee_id)
    if employee is None or employee.is_archived:
        raise auth_service.InvalidCredentialsError()
    if employee.is_locked(clock.utc_now()):
        raise auth_service.AccountLockedError()
    checked_hash = employee.password_hash
    if passwords.verify_secret(password, checked_hash):
        return
    with database.transaction() as session:
        fresh = session.get(Employee, employee.id, populate_existing=True)
        if fresh is not None and fresh.password_hash == checked_hash:
            auth_service.register_failed_password(
                session, fresh, clock.utc_now(), action="shop.move_off", actor_employee_id=fresh.id
            )
    raise auth_service.CurrentPasswordIncorrectError()


def _write_copy(settings: Settings, copy_dir: Path, shop_name: str, installation_id: str) -> CopyResult:
    data_dir = settings.data_dir
    sources = _files_under(data_dir, COPIED_FOLDERS)
    needed = settings.database_path.stat().st_size + sum(path.stat().st_size for path in sources)
    free = shutil.disk_usage(copy_dir.parent).free
    if free < needed + SPACE_MARGIN_BYTES:
        raise ShopTransferError(
            "not_enough_space",
            f"Not enough free space there: {free // (1024 * 1024)} MB free, about {(needed + SPACE_MARGIN_BYTES) // (1024 * 1024)} MB needed.",
        )
    copy_dir.mkdir()

    # The database: one consistent snapshot, checked like a backup.
    database_copy = copy_dir / DATABASE_PATH
    database_copy.parent.mkdir()
    source = sqlite3.connect(settings.database_path, timeout=BUSY_TIMEOUT_MS / 1000)
    try:
        destination = sqlite3.connect(database_copy)
        try:
            source.backup(destination)
            destination.execute("PRAGMA journal_mode = DELETE")
            destination.commit()
        finally:
            destination.close()
        expected_revision = migration_revision(source)
        expected_counts = table_counts(source)
    finally:
        source.close()
    try:
        verify_backup(database_copy, expected_revision, expected_counts)
    except BackupError as error:
        raise ShopTransferError("copy_failed", f"The database copy failed its check: {error}") from error

    entries = [{"path": DATABASE_PATH, "size": database_copy.stat().st_size, "sha256": sha256_of(database_copy)}]
    for path in sources:
        relative = _relative(path, data_dir)
        target = copy_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        source_hash = sha256_of(path)
        if sha256_of(target) != source_hash:
            raise ShopTransferError("copy_failed", f"A file did not copy correctly ({relative}).")
        entries.append({"path": relative, "size": target.stat().st_size, "sha256": source_hash})

    manifest = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "shop_name": shop_name,
        "installation_id": installation_id,
        "created_at": clock.utc_now().isoformat().replace("+00:00", "Z"),
        "app_version": __version__,
        "files": entries,
    }
    (copy_dir / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    verify_copy(copy_dir)  # read everything back
    return CopyResult(path=copy_dir, files=len(entries), bytes=sum(int(e["size"]) for e in entries))  # type: ignore[call-overload]


def export_copy(
    settings: Settings,
    database: Database,
    actor: AuthContext,
    *,
    destination_id: str,
    password: str,
    confirm_name: str,
) -> CopyResult:
    """Owner/Admin: make a checked copy of this shop for moving it off this PC."""
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.SETTINGS_MANAGE)
        profile = shop_service.read_profile(session)
        installation = session.get(AppMetadata, INSTALLATION_ID_KEY)
    if profile.name is None or installation is None:
        raise ShopTransferError("shop_not_named", "Save the shop's name in Shop details first.")
    if " ".join(confirm_name.split()).casefold() != profile.name.casefold():
        raise ShopTransferError("name_mismatch", "Type the shop's name exactly as it is shown.")
    _check_password(database, actor, password)
    destination = _destination(destination_id)
    copy_dir = destination.path / _folder_name(profile.name, datetime.now())
    if copy_dir.exists():
        raise ShopTransferError("copy_exists", "A copy with this name is already there. Wait a minute and try again.", 409)

    # Recorded first, so the copy itself carries the record of the move.
    with database.transaction() as session:
        audit.record(
            session,
            action="shop.move_off_started",
            outcome="success",
            actor_employee_id=actor.employee_id,
            target_type="setting",
            target_id="shop",
            details={"destination": "desktop" if destination.id == "desktop" else "removable_drive"},
        )
    try:
        result = _write_copy(settings, copy_dir, profile.name, installation.value)
    except Exception as error:
        shutil.rmtree(copy_dir, ignore_errors=True)
        with database.transaction() as session:
            audit.record(
                session,
                action="shop.move_off_started",
                outcome="failure",
                actor_employee_id=actor.employee_id,
                target_type="setting",
                target_id="shop",
                details={"reason": getattr(error, "code", "copy_failed")},
            )
        if isinstance(error, ShopTransferError):
            raise
        logger.exception("Shop copy failed")
        raise ShopTransferError("copy_failed", "The copy could not be made. Nothing was removed.") from error
    logger.info("Shop copy made (%d files)", result.files)
    return result


# --- helpers run by the desktop app while no backend is running -----------------------------


def verify_against_shop(copy_dir: Path, shop_dir: Path) -> None:
    """Before removing a shop: the copy is intact, is this shop's, and holds every file it has."""
    manifest = verify_copy(copy_dir)
    database_file = shop_dir / "data" / "printflow.db"
    if not database_file.is_file() or _installation_id(database_file) != manifest.get("installation_id"):
        raise ShopTransferError("wrong_shop", "That copy is of a different shop.")
    fingerprints = {entry["path"]: entry["sha256"] for entry in manifest["files"]}  # type: ignore[index, union-attr]
    for path in _files_under(shop_dir, COPIED_FOLDERS):
        relative = _relative(path, shop_dir)
        if fingerprints.get(relative) != sha256_of(path):
            raise ShopTransferError("copy_out_of_date", f"The shop changed after the copy was made ({relative}). Make the copy again.")


def import_copy(copy_dir: Path, target_dir: Path) -> CopyInfo:
    """Copy a checked shop copy into an empty shop folder and check it there."""
    manifest = verify_copy(copy_dir)
    if any(target_dir.iterdir()):
        raise ShopTransferError("target_not_empty", "The new shop's folder is not empty.")
    for entry in manifest["files"]:  # type: ignore[union-attr]
        relative = entry["path"]
        target = target_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(copy_dir / relative, target)
        if sha256_of(target) != entry["sha256"]:
            raise ShopTransferError("copy_failed", f"A file did not copy correctly ({relative}).")
    return _info(copy_dir, manifest)


def _info(copy_dir: Path, manifest: dict[str, object]) -> CopyInfo:
    files = manifest["files"]
    return CopyInfo(
        path=copy_dir,
        shop_name=str(manifest["shop_name"]),
        created_at=str(manifest.get("created_at", "")),
        installation_id=str(manifest.get("installation_id", "")),
        bytes=sum(int(entry.get("size", 0)) for entry in files),  # type: ignore[union-attr]
    )


def list_copies(roots: Callable[[], list[Destination]] | None = None) -> list[CopyInfo]:
    """Shop copies directly inside the Desktop or a USB drive's top folder (not checked yet)."""
    found = []
    for destination in (roots or destinations)():
        try:
            children = sorted(destination.path.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir() and not child.is_symlink() and (child / MANIFEST_NAME).is_file():
                try:
                    found.append(_info(child, read_manifest(child)))
                except ShopTransferError:
                    continue
    return found


def is_listed_copy(path: Path) -> bool:
    """Is ``path`` one of the copies list_copies finds (so a path never comes from elsewhere)?"""
    try:
        wanted = path.resolve()
    except OSError:
        return False
    return any(info.path.resolve() == wanted for info in list_copies())
