"""The printer driver's own colour setting (V2), through Windows' PrintTicket.

Many drivers keep "colour / greyscale" in their private part of the job's
settings, which Windows' standard fields do not show. Windows can translate
a job's settings into a PrintTicket (an XML description) using the driver
itself (prntvpt.dll); its ``PageOutputColor`` feature then says Color,
Grayscale or Monochrome. ctypes only; any failure means "not known".
"""

from __future__ import annotations

import ctypes
import re
import sys
from ctypes import wintypes

K_PT_JOB_SCOPE = 2
COINIT_MULTITHREADED = 0x0
_OPTION = re.compile(
    rb'<psf:Feature\s+name="[^":]*:PageOutputColor"\s*>\s*<psf:Option\s+name="[^":]*:(\w+)"', re.IGNORECASE
)
_COLOURS = {b"color": "colour", b"grayscale": "black_white", b"monochrome": "black_white"}


def colour_from_ticket(xml: bytes) -> str | None:
    match = _OPTION.search(xml)
    return _COLOURS.get(match.group(1).lower()) if match else None


def driver_colour(printer_name: str, devmode: bytes | None) -> str | None:
    """"colour", "black_white" or None (the driver does not say, or failed)."""
    if sys.platform != "win32" or not devmode:
        return None
    xml = _print_ticket(printer_name, devmode)
    return colour_from_ticket(xml) if xml else None


def _print_ticket(printer_name: str, devmode: bytes) -> bytes | None:
    ole32 = ctypes.WinDLL("ole32")
    kernel32 = ctypes.WinDLL("kernel32")
    prntvpt = ctypes.WinDLL("prntvpt")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CreateStreamOnHGlobal.argtypes = [wintypes.HGLOBAL, wintypes.BOOL, ctypes.POINTER(ctypes.c_void_p)]
    ole32.CreateStreamOnHGlobal.restype = ctypes.c_long
    ole32.GetHGlobalFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.HGLOBAL)]
    ole32.GetHGlobalFromStream.restype = ctypes.c_long
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    prntvpt.PTOpenProvider.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    prntvpt.PTOpenProvider.restype = ctypes.c_long
    prntvpt.PTConvertDevModeToPrintTicket.argtypes = [wintypes.HANDLE, wintypes.ULONG, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
    prntvpt.PTConvertDevModeToPrintTicket.restype = ctypes.c_long
    prntvpt.PTCloseProvider.argtypes = [wintypes.HANDLE]

    initialised = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    provider = wintypes.HANDLE()
    stream = ctypes.c_void_p()
    try:
        if prntvpt.PTOpenProvider(printer_name, 1, ctypes.byref(provider)) < 0:
            return None
        if ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(stream)) < 0:
            return None
        if prntvpt.PTConvertDevModeToPrintTicket(provider, len(devmode), devmode, K_PT_JOB_SCOPE, stream) < 0:
            return None
        memory = wintypes.HGLOBAL()
        if ole32.GetHGlobalFromStream(stream, ctypes.byref(memory)) < 0:
            return None
        size = kernel32.GlobalSize(memory)
        pointer = kernel32.GlobalLock(memory)
        if not pointer or not 0 < size <= 4 * 1024 * 1024:
            return None
        try:
            return ctypes.string_at(pointer, size)
        finally:
            kernel32.GlobalUnlock(memory)
    finally:
        if stream.value:
            # IStream::Release is the third method of its table (IUnknown).
            vtable = ctypes.cast(stream, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtable[2])(stream)
        if provider:
            prntvpt.PTCloseProvider(provider)
        if initialised in (0, 1):  # S_OK / S_FALSE: ours to undo
            ole32.CoUninitialize()
