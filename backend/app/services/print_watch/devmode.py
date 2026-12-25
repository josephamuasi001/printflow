"""A print job's settings (DEVMODEW): paper, copies, colour and sides.

Each value is used only when the job says it is set (its ``dmFields`` bit);
otherwise it is ``None`` ("the job does not say"). Pure: works on bytes.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

DM_ORIENTATION = 0x1
DM_PAPERSIZE = 0x2
DM_PAPERLENGTH = 0x4
DM_PAPERWIDTH = 0x8
DM_COPIES = 0x100
DM_COLOR = 0x800
DM_DUPLEX = 0x1000
DM_FORMNAME = 0x10000

DMCOLOR_MONOCHROME = 1
DMCOLOR_COLOR = 2
DMDUP_SIMPLEX = 1

_FIELDS_END = 104  # dmFields .. dmCollate, before dmFormName
_FORM_NAME = slice(102, 166)

# Windows' DMPAPER_* numbers for the sizes print shops use, in millimetres.
PAPER_SIZES: dict[int, tuple[str, int, int]] = {
    1: ("Letter", 216, 279),
    5: ("Legal", 216, 356),
    8: ("A3", 297, 420),
    9: ("A4", 210, 297),
    10: ("A4", 210, 297),  # "A4 small"
    11: ("A5", 148, 210),
    12: ("B4", 250, 353),
    13: ("B5", 182, 257),
    66: ("A2", 420, 594),
    70: ("A6", 105, 148),
}


@dataclass(frozen=True)
class JobSettings:
    paper_code: int | None = None
    form_name: str | None = None
    # dmPaperWidth/Length, when the job gives a custom size (tenths of mm).
    width_mm: int | None = None
    height_mm: int | None = None
    copies: int | None = None
    colour: str | None = None  # "colour" / "black_white" / None (not said)
    sides: str | None = None  # "single" / "double" / None (not said)
    driver_data: bytes = b""  # the driver's own part (V2: its PrintTicket)


def parse(data: bytes | None) -> JobSettings:
    if not data or len(data) < _FIELDS_END:
        return JobSettings()
    size, extra, fields = struct.unpack_from("<HHI", data, 68)
    if size < _FIELDS_END or size > len(data):
        return JobSettings()
    _orientation, paper, length, width, _scale, copies, _source, _quality = struct.unpack_from("<hhhhhhhh", data, 76)
    colour, duplex = struct.unpack_from("<hh", data, 92)

    form_name = None
    if fields & DM_FORMNAME and size >= _FORM_NAME.stop:
        form_name = data[_FORM_NAME].decode("utf-16-le", errors="ignore").split("\x00", 1)[0].strip() or None

    width_mm = height_mm = None
    if fields & DM_PAPERWIDTH and fields & DM_PAPERLENGTH and width > 0 and length > 0:
        width_mm, height_mm = round(width / 10), round(length / 10)

    colour_value = None
    if fields & DM_COLOR:
        colour_value = {DMCOLOR_MONOCHROME: "black_white", DMCOLOR_COLOR: "colour"}.get(colour)
    sides = None
    if fields & DM_DUPLEX and duplex in (1, 2, 3):
        sides = "single" if duplex == DMDUP_SIMPLEX else "double"

    return JobSettings(
        paper_code=paper if fields & DM_PAPERSIZE and paper > 0 else None,
        form_name=form_name,
        width_mm=width_mm,
        height_mm=height_mm,
        copies=copies if fields & DM_COPIES and 1 <= copies <= 10000 else None,
        colour=colour_value,
        sides=sides,
        driver_data=data[size : size + extra],
    )


def paper_of(settings: JobSettings, form_size: tuple[int, int] | None = None) -> tuple[str | None, int | None, int | None]:
    """(label, width mm, height mm). The printer's own form size (``form_size``,
    looked up by name) wins, then a custom size, then the Windows number."""
    known = PAPER_SIZES.get(settings.paper_code or 0)
    if form_size is not None:
        label = settings.form_name or (known[0] if known else None)
        return label, form_size[0], form_size[1]
    if settings.width_mm and settings.height_mm:
        return settings.form_name or "Custom size", settings.width_mm, settings.height_mm
    if known is not None:
        return known
    return settings.form_name, None, None
