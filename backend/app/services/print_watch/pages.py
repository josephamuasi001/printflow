"""What the printed pages show (V2): how many pages, and which have colour.

Windows keeps a print job's pages in the queue in one of a few forms,
depending on the printer driver:

- XPS (newer "v4" drivers, and Microsoft's own): a zip package. Opened with
  PyMuPDF (already used for PDFs) and drawn small.
- EMF spool ("NT EMF" data type, many older "v3" drivers): one Windows
  metafile per page, drawn small with Windows' own GDI. Pages the driver
  marks as black and white are taken as such.
- PDF (a few drivers): opened with PyMuPDF.
- The printer's own language (PCL, PostScript, ...): cannot be read
  reliably; returns None and the colour comes from the settings.

A page has colour when enough of its pixels are clearly coloured (not grey):
grey anti-aliasing of black text, and the faint tint of a scanned black and
white page, do not count. Pure: bytes in, ``PageColours`` out.
"""

from __future__ import annotations

import ctypes
import struct
import sys
from ctypes import wintypes

import pymupdf

from backend.app.services.print_watch.common import PageColours

RENDER_DPI = 30
MAX_PAGES = 500  # pages read per job; more than this and the pages are not used
# A pixel is coloured when its channels differ by more than this (0-255),
# and a page has colour when more than COLOUR_PIXELS of its pixels are.
CHROMA = 40
COLOUR_PIXELS = 3

# EMF spool records (MS-EMFSPOOL).
EMRI_METAFILE = 0x01
EMRI_BW_METAFILE = 0x0A
EMRI_BW_FORM_METAFILE = 0x0B
EMRI_FORM_METAFILE = 0x09
EMRI_METAFILE_DATA = 0x0C
EMF_SIGNATURE = 0x464D4520  # " EMF"


def coloured_pixels(samples: bytes, channels: int) -> int:
    """How many pixels of an RGB(A)/BGR(A) image are clearly coloured."""
    count = 0
    for i in range(0, len(samples) - channels + 1, channels):
        a, b, c = samples[i], samples[i + 1], samples[i + 2]
        if max(a, b, c) - min(a, b, c) > CHROMA:
            count += 1
            if count > COLOUR_PIXELS:
                break
    return count


def _has_colour(samples: bytes, channels: int) -> bool:
    return coloured_pixels(samples, channels) > COLOUR_PIXELS


def _document_pages(data: bytes, filetype: str) -> PageColours | None:
    try:
        document = pymupdf.open(stream=data, filetype=filetype)
    except Exception:  # noqa: BLE001 - not readable as this type
        return None
    with document:
        if document.page_count == 0 or document.page_count > MAX_PAGES:
            return None
        colour = []
        for page in document:
            picture = page.get_pixmap(dpi=RENDER_DPI, colorspace=pymupdf.csRGB, alpha=False)
            if _has_colour(picture.samples, picture.n):
                colour.append(page.number + 1)
        return PageColours(document.page_count, tuple(colour))


# --- EMF spool ------------------------------------------------------------------------------


def emf_pages(data: bytes) -> list[tuple[bytes, bool]] | None:
    """The pages of an EMF spool file: (metafile bytes, marked black and white).
    None if ``data`` is not one."""
    if len(data) < 16:
        return None
    version, header_size = struct.unpack_from("<II", data, 0)
    if version != 0x00010000 or not 8 <= header_size <= len(data):
        return None
    pages: list[tuple[bytes, bool]] = []
    black_white_next = False
    offset = (header_size + 3) & ~3
    while offset + 8 <= len(data):
        record, size = struct.unpack_from("<II", data, offset)
        body = data[offset + 8 : offset + 8 + size]
        if len(body) != size:
            return None
        if record in (EMRI_BW_METAFILE, EMRI_BW_FORM_METAFILE):
            black_white_next = True
        if record in (EMRI_METAFILE, EMRI_FORM_METAFILE, EMRI_BW_METAFILE, EMRI_BW_FORM_METAFILE, EMRI_METAFILE_DATA):
            if len(body) >= 44 and struct.unpack_from("<I", body, 40)[0] == EMF_SIGNATURE:
                pages.append((body, black_white_next or record in (EMRI_BW_METAFILE, EMRI_BW_FORM_METAFILE)))
                black_white_next = False
        offset += 8 + ((size + 3) & ~3)
    return pages or None


class _Rect(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _gdi() -> ctypes.WinDLL:
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi.SetEnhMetaFileBits.restype = wintypes.HANDLE
    gdi.SetEnhMetaFileBits.argtypes = [wintypes.UINT, ctypes.c_char_p]
    gdi.DeleteEnhMetaFile.argtypes = [wintypes.HANDLE]
    gdi.CreateCompatibleDC.restype = wintypes.HDC
    gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi.CreateDIBSection.restype = wintypes.HBITMAP
    gdi.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
    gdi.SelectObject.restype = wintypes.HGDIOBJ
    gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi.DeleteDC.argtypes = [wintypes.HDC]
    gdi.PlayEnhMetaFile.argtypes = [wintypes.HDC, wintypes.HANDLE, ctypes.POINTER(_Rect)]
    gdi.GdiFlush.argtypes = []
    return gdi


def _emf_has_colour(emf: bytes) -> bool | None:
    """Draw one page's metafile small and look at it; None if it cannot be drawn."""
    # The EMF header's rclFrame: the picture's size in hundredths of a millimetre.
    left, top, right, bottom = struct.unpack_from("<llll", emf, 24)
    width_mm, height_mm = (right - left) / 100, (bottom - top) / 100
    if not (10 <= width_mm <= 5000 and 10 <= height_mm <= 5000):
        return None
    width = max(1, round(width_mm / 25.4 * RENDER_DPI))
    height = max(1, round(height_mm / 25.4 * RENDER_DPI))
    gdi = _gdi()
    metafile = gdi.SetEnhMetaFileBits(len(emf), emf)
    if not metafile:
        return None
    dc = gdi.CreateCompatibleDC(None)
    header = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    bitmap = gdi.CreateDIBSection(dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    try:
        if not dc or not bitmap or not bits.value:
            return None
        old = gdi.SelectObject(dc, bitmap)
        size = width * height * 4
        ctypes.memset(bits.value, 0xFF, size)  # white paper
        gdi.PlayEnhMetaFile(dc, metafile, ctypes.byref(_Rect(0, 0, width, height)))
        gdi.GdiFlush()
        samples = ctypes.string_at(bits.value, size)
        gdi.SelectObject(dc, old)
        return _has_colour(samples, 4)
    finally:
        if bitmap:
            gdi.DeleteObject(bitmap)
        if dc:
            gdi.DeleteDC(dc)
        gdi.DeleteEnhMetaFile(metafile)


def _emf_spool(data: bytes) -> PageColours | None:
    pages = emf_pages(data)
    if pages is None or len(pages) > MAX_PAGES or sys.platform != "win32":
        return None
    colour = []
    for number, (emf, black_white) in enumerate(pages, start=1):
        if black_white:
            continue
        found = _emf_has_colour(emf)
        if found is None:
            return None  # a page that cannot be drawn: do not guess
        if found:
            colour.append(number)
    return PageColours(len(pages), tuple(colour))


def analyse(data: bytes | None) -> PageColours | None:
    """The pages of a spooled job, or None if their form cannot be read."""
    if not data:
        return None
    if data.startswith(b"PK\x03\x04"):
        return _document_pages(data, "xps")
    if data.startswith(b"%PDF-"):
        return _document_pages(data, "pdf")
    if data.startswith(b"\x00\x00\x01\x00"):
        return _emf_spool(data)
    return None
