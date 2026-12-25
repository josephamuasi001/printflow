"""Test helpers for the print watch: real Windows print jobs, no printer needed.

``gdi_print`` prints pages through Windows to "Microsoft Print to PDF" with an
output file (so no Save dialog opens), as any other program would. Each page
is white with black text and, if asked, a red box (a colour page).
"""

from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes
from pathlib import Path

PDF_PRINTER = "Microsoft Print to PDF"

DM_COPIES = 0x100
DM_COLOR = 0x800
DM_DUPLEX = 0x1000
DM_PAPERSIZE = 0x2
DM_FORMNAME = 0x10000


class _DocInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_int),
        ("lpszDocName", wintypes.LPCWSTR),
        ("lpszOutput", wintypes.LPCWSTR),
        ("lpszDatatype", wintypes.LPCWSTR),
        ("fwType", wintypes.DWORD),
    ]


def gdi_print(document: str, output: Path, *, colour_pages: tuple[bool, ...] = (False,), printer: str = PDF_PRINTER) -> None:
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi.CreateDCW.restype = wintypes.HDC
    gdi.CreateDCW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]
    gdi.StartDocW.argtypes = [wintypes.HDC, ctypes.POINTER(_DocInfo)]
    for name in ("StartPage", "EndPage", "EndDoc", "DeleteDC"):
        getattr(gdi, name).argtypes = [wintypes.HDC]
    gdi.TextOutW.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int]
    gdi.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    gdi.SelectObject.restype = wintypes.HGDIOBJ
    gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi.Rectangle.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]

    dc = gdi.CreateDCW("WINSPOOL", printer, None, None)
    assert dc, "could not open the PDF printer"
    try:
        info = _DocInfo(ctypes.sizeof(_DocInfo), document, str(output), None, 0)
        assert gdi.StartDocW(dc, ctypes.byref(info)) > 0, ctypes.get_last_error()
        for number, colour in enumerate(colour_pages, start=1):
            gdi.StartPage(dc)
            text = f"Page {number}"
            gdi.TextOutW(dc, 400, 400, text, len(text))
            if colour:
                brush = gdi.CreateSolidBrush(0x0000FF)  # COLORREF 0x00BBGGRR: red
                old = gdi.SelectObject(dc, brush)
                gdi.Rectangle(dc, 400, 800, 2400, 2400)
                gdi.SelectObject(dc, old)
                gdi.DeleteObject(brush)
            gdi.EndPage(dc)
        gdi.EndDoc(dc)
    finally:
        gdi.DeleteDC(dc)


def devmode(
    *,
    fields: int = DM_COPIES | DM_COLOR | DM_DUPLEX | DM_PAPERSIZE | DM_FORMNAME,
    paper: int = 9,
    copies: int = 1,
    colour: int = 1,
    duplex: int = 1,
    form: str = "A4",
    driver_extra: bytes = b"",
) -> bytes:
    """A DEVMODEW as a driver would put it in a job (220 bytes + driver part)."""
    size = 220
    data = bytearray(size)
    name = "Test printer".encode("utf-16-le")
    data[0 : len(name)] = name
    struct.pack_into("<HHHHI", data, 64, 0x0401, 1, size, len(driver_extra), fields)
    # orientation, paper size, length, width, scale, copies, source, quality
    struct.pack_into("<hhhhhhhh", data, 76, 1, paper, 0, 0, 100, copies, 0, 600)
    struct.pack_into("<hh", data, 92, colour, duplex)
    form_bytes = form.encode("utf-16-le")
    data[102 : 102 + len(form_bytes)] = form_bytes
    return bytes(data) + driver_extra


class _Rect(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


def emf_page(*, colour: bool) -> bytes:
    """One A4 page as a Windows metafile: black text, and a blue box if ``colour``."""
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi.CreateEnhMetaFileW.restype = wintypes.HDC
    gdi.CreateEnhMetaFileW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.POINTER(_Rect), wintypes.LPCWSTR]
    gdi.CloseEnhMetaFile.restype = wintypes.HANDLE
    gdi.CloseEnhMetaFile.argtypes = [wintypes.HDC]
    gdi.GetEnhMetaFileBits.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p]
    gdi.DeleteEnhMetaFile.argtypes = [wintypes.HANDLE]
    gdi.TextOutW.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int]
    gdi.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    gdi.SelectObject.restype = wintypes.HGDIOBJ
    gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi.Rectangle.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]

    dc = gdi.CreateEnhMetaFileW(None, None, ctypes.byref(_Rect(0, 0, 21000, 29700)), None)
    gdi.TextOutW(dc, 100, 100, "Black text", 10)
    gdi.Rectangle(dc, 50, 300, 700, 400)  # a black outline: still black and white
    if colour:
        brush = gdi.CreateSolidBrush(0x00FF0000)  # blue
        old = gdi.SelectObject(dc, brush)
        gdi.Rectangle(dc, 100, 500, 600, 900)
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(brush)
    metafile = gdi.CloseEnhMetaFile(dc)
    size = gdi.GetEnhMetaFileBits(metafile, 0, None)
    buffer = ctypes.create_string_buffer(size)
    gdi.GetEnhMetaFileBits(metafile, size, buffer)
    gdi.DeleteEnhMetaFile(metafile)
    return buffer.raw


def emf_spool(*pages: tuple[bytes, int]) -> bytes:
    """An "NT EMF" spool file (MS-EMFSPOOL): a header, then one record per page.
    Each page is (metafile, record type): 0x0C a page, 0x0A a black and white page."""
    data = bytearray(struct.pack("<IIII", 0x00010000, 16, 0, 0))
    for metafile, record in pages:
        data += struct.pack("<II", record, len(metafile)) + metafile + b"\0" * (-len(metafile) % 4)
    return bytes(data)
