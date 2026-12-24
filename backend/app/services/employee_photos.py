"""Employee profile pictures (I2): set and removed by the Owner/Admin only.

What is uploaded is never stored. It must be a PNG or JPEG of at most
``UPLOAD_MAX_BYTES``; its pixel size is read from the file's header before
anything is decoded (so a small file that claims a huge picture is refused
without using the PC's memory). PrintFlow then draws a centred square of it
at 256 × 256 and saves that as a fresh PNG: nothing else of the original
(hidden text, a photo's location, other pictures inside it) survives.

The audit log records who changed whose picture and when, never the
picture itself.
"""

from __future__ import annotations

import hashlib
import struct
import uuid
from dataclasses import dataclass

import pymupdf
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.models.employee_photo import PHOTO_MAX_BYTES, EmployeePhoto
from backend.app.services import audit
from backend.app.services.employees import _check_actor, _target

UPLOAD_MAX_BYTES = 5 * 1024 * 1024
SIZE = 256  # pixels, both sides
MAX_SIDE = 10_000  # pixels: bigger pictures are refused before decoding
MAX_PIXELS = 40_000_000

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
JPEG_SIGNATURE = b"\xff\xd8\xff"
# JPEG start-of-frame markers (they carry the picture's size); not DHT/JPG/DAC.
_SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


class PhotoError(Exception):
    """A picture that cannot be used (422 unless said otherwise)."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Photo:
    png: bytes
    sha256: str


# --- reading the upload -----------------------------------------------------------------------------


def _png_size(data: bytes) -> tuple[int, int] | None:
    # The first chunk of every PNG is IHDR: width and height, 4 bytes each.
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    at = 2
    while at + 4 <= len(data):
        if data[at] != 0xFF:
            return None
        marker = data[at + 1]
        if marker == 0xFF:  # padding
            at += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # no length
            at += 2
            continue
        (length,) = struct.unpack(">H", data[at + 2 : at + 4])
        if length < 2:
            return None
        if marker in _SOF_MARKERS:
            if at + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[at + 5 : at + 9])
            return width, height
        if marker == 0xDA:  # image data starts before any size was given
            return None
        at += 2 + length
    return None


def _kind_and_size(data: bytes) -> tuple[str, tuple[int, int]]:
    if data.startswith(PNG_SIGNATURE):
        kind, size = "png", _png_size(data)
    elif data.startswith(JPEG_SIGNATURE):
        kind, size = "jpeg", _jpeg_size(data)
    else:
        raise PhotoError("not_a_picture", "Choose a PNG or JPEG picture.")
    if size is None:
        raise PhotoError("not_a_picture", "This picture could not be read. Choose another PNG or JPEG.")
    width, height = size
    if width < 1 or height < 1:
        raise PhotoError("not_a_picture", "This picture could not be read. Choose another PNG or JPEG.")
    if width > MAX_SIDE or height > MAX_SIDE or width * height > MAX_PIXELS:
        raise PhotoError(
            "picture_too_large", f"This picture is too big ({width} × {height}). Use one under {MAX_SIDE:,} pixels a side."
        )
    return kind, size


def make_photo(data: bytes) -> Photo:
    """The 256 × 256 PNG drawn from an uploaded PNG or JPEG. Raises PhotoError."""
    if not data:
        raise PhotoError("empty_file", "The picture is empty.")
    if len(data) > UPLOAD_MAX_BYTES:
        raise PhotoError("file_too_large", "The picture is larger than 5 MB.", 413)
    kind, _size = _kind_and_size(data)
    try:
        with pymupdf.open(stream=data, filetype=kind) as picture:
            page = picture[0]
            area = page.rect
            side = min(area.width, area.height)
            left = area.x0 + (area.width - side) / 2
            top = area.y0 + (area.height - side) / 2
            clip = pymupdf.Rect(left, top, left + side, top + side)
            zoom = SIZE / side
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False, colorspace=pymupdf.csRGB)
            if (pixmap.width, pixmap.height) != (SIZE, SIZE):
                # Rounding can leave a pixel either way: redraw at exactly 256 × 256.
                pixmap = pymupdf.Pixmap(pixmap, SIZE, SIZE, None)
            png = pixmap.tobytes("png")
    except PhotoError:
        raise
    except Exception:
        raise PhotoError("not_a_picture", "This picture could not be read. Choose another PNG or JPEG.") from None
    if not 0 < len(png) <= PHOTO_MAX_BYTES:  # never for a 256 × 256 picture
        raise PhotoError("not_a_picture", "This picture could not be used. Choose another PNG or JPEG.")
    return Photo(png, hashlib.sha256(png).hexdigest())


# --- storing -----------------------------------------------------------------------------------------


def photo_version(session: Session, employee_id: uuid.UUID) -> str | None:
    """A short fingerprint of the picture (None: no picture), so screens know when it changed."""
    sha = session.scalar(select(EmployeePhoto.sha256).where(EmployeePhoto.employee_id == employee_id))
    return sha[:16] if sha else None


def photo_versions(database: Database) -> dict[uuid.UUID, str]:
    with database.read() as session:
        return {row.employee_id: row.sha256[:16] for row in session.execute(select(EmployeePhoto.employee_id, EmployeePhoto.sha256))}


def read_photo(database: Database, employee_id: uuid.UUID) -> bytes | None:
    with database.read() as session:
        return session.scalar(select(EmployeePhoto.png).where(EmployeePhoto.employee_id == employee_id))


def _record(session: Session, actor: Employee, action: str, target: Employee) -> None:
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=actor.id,
        target_type="employee",
        target_id=target.id,
        details={"own_picture": actor.id == target.id},
    )


def set_photo(database: Database, actor: AuthContext, employee_id: uuid.UUID, data: bytes) -> Employee:
    """The Owner/Admin sets anyone's picture (their own too)."""
    photo = make_photo(data)  # before the transaction: the slow part
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        employee = _target(session, employee_id)
        row = session.get(EmployeePhoto, employee.id)
        if row is not None and row.sha256 == photo.sha256:
            return employee  # the same picture again: nothing changes
        if row is None:
            row = EmployeePhoto(employee_id=employee.id)
            session.add(row)
        row.png, row.sha256 = photo.png, photo.sha256
        row.updated_at, row.updated_by_employee_id = clock.utc_now(), acting.id
        _record(session, acting, "employee.picture_set", employee)
    return employee


def remove_photo(database: Database, actor: AuthContext, employee_id: uuid.UUID) -> Employee:
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        employee = _target(session, employee_id)
        row = session.get(EmployeePhoto, employee.id)
        if row is not None:
            session.delete(row)
            _record(session, acting, "employee.picture_removed", employee)
    return employee

