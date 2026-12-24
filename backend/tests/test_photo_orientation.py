"""A phone photo's orientation flag (EXIF) is honoured when it is prepared
for printing and for the customer's thumbnail, so it never prints sideways."""

from __future__ import annotations

import struct
from pathlib import Path

import pymupdf
import pytest

from backend.app.services.documents import convert

RED, BLUE = (255, 0, 0), (0, 0, 255)


def _photo(tmp_path: Path, orientation: int) -> Path:
    """A 400x200 photo, red left half, blue right half, with an EXIF orientation flag."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 200), False)
    pix.set_rect(pymupdf.IRect(0, 0, 200, 200), RED)
    pix.set_rect(pymupdf.IRect(200, 0, 400, 200), BLUE)
    jpeg = pix.tobytes("jpeg")
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 1)
    tiff += struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0) + struct.pack("<I", 0)
    app1 = b"Exif\x00\x00" + tiff
    path = tmp_path / f"photo-{orientation}.jpg"
    path.write_bytes(jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + jpeg[2:])
    return path


def _colour(pixel: tuple[int, ...]) -> str:
    return "red" if pixel[0] > 200 and pixel[2] < 60 else "blue" if pixel[2] > 200 and pixel[0] < 60 else "other"


# Orientation flag -> (page shape, colour at the top, colour at the left) once shown upright.
EXPECTED = {
    1: ("landscape", None, "red"),  # as stored
    3: ("landscape", None, "blue"),  # turned 180°
    6: ("portrait", "red", None),  # turned 90° clockwise: the left half is now on top
    8: ("portrait", "blue", None),  # turned 90° anticlockwise
}


@pytest.mark.parametrize("orientation", sorted(EXPECTED))
def test_photos_print_and_preview_the_right_way_up(tmp_path: Path, orientation: int) -> None:
    shape, top, left = EXPECTED[orientation]
    source = _photo(tmp_path, orientation)
    out = tmp_path / "out"
    out.mkdir()
    assert convert.prepare(str(source), "jpeg", "", str(out))["ok"] is True
    with pymupdf.open(out / "prepared.pdf") as prepared:
        page = prepared[0]
        assert ("portrait" if page.rect.height > page.rect.width else "landscape") == shape
        pixmaps = [page.get_pixmap(dpi=30)]
    thumb = tmp_path / "thumb.png"
    assert convert.thumbnail(str(source), "jpeg", str(thumb))["ok"] is True
    pixmaps.append(pymupdf.Pixmap(str(thumb)))
    for pix in pixmaps:  # the print file and the customer's thumbnail
        if top:
            assert _colour(pix.pixel(pix.width // 2, int(pix.height * 0.3))) == top
        if left:
            assert _colour(pix.pixel(int(pix.width * 0.3), pix.height // 2)) == left


# Employee pictures: the 256 x 256 square is cut from the upright photo.
PICTURE_EXPECTED = {1: ("left", "red"), 3: ("left", "blue"), 6: ("top", "red"), 8: ("top", "blue")}


@pytest.mark.parametrize("orientation", sorted(PICTURE_EXPECTED))
def test_employee_pictures_are_the_right_way_up(tmp_path: Path, orientation: int) -> None:
    from backend.app.services import employee_photos

    side, colour = PICTURE_EXPECTED[orientation]
    photo = employee_photos.make_photo(_photo(tmp_path, orientation).read_bytes())
    pix = pymupdf.Pixmap(photo.png)
    point = (pix.width // 2, 20) if side == "top" else (20, pix.height // 2)
    assert _colour(pix.pixel(*point)) == colour
