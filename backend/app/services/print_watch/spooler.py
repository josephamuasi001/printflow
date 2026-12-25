"""The Windows print queues (spooler) through ctypes: no extra dependency.

V1 of the print watch reads every job in every queue on this PC: the
document name, the Windows user and PC that sent it, its pages and the print
settings it carries (a DEVMODE: paper, copies, colour, sides). Nothing here
changes a queue, except ``delete_job`` (V2: a kept job PrintFlow has read)
and the setup helpers that run with administrator rights (V3).

Every function returns plain Python values; Windows errors return empty
results (a queue that cannot be opened is skipped, never fatal).
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime

# EnumPrinters flags and PRINTER_INFO_2 attributes.
PRINTER_ENUM_LOCAL = 0x2
PRINTER_ENUM_CONNECTIONS = 0x4
PRINTER_ATTRIBUTE_KEEPPRINTEDJOBS = 0x100
PRINTER_ATTRIBUTE_NETWORK = 0x10
PRINTER_ATTRIBUTE_LOCAL = 0x40
PRINTER_ALL_ACCESS = 0x000F000C
_ERROR_INSUFFICIENT_BUFFER = 122

# JOB_INFO_2 status bits.
JOB_STATUS_PAUSED = 0x1
JOB_STATUS_ERROR = 0x2
JOB_STATUS_DELETING = 0x4
JOB_STATUS_SPOOLING = 0x8
JOB_STATUS_PRINTING = 0x10
JOB_STATUS_OFFLINE = 0x20
JOB_STATUS_PAPEROUT = 0x40
JOB_STATUS_PRINTED = 0x80
JOB_STATUS_DELETED = 0x100
JOB_STATUS_COMPLETE = 0x1000
JOB_STATUS_RETAINED = 0x2000

JOB_CONTROL_DELETE = 5

PRINTER_CHANGE_JOB = 0x0000FF00
PRINTER_CHANGE_PRINTER = 0x000000FF
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_MAX_JOBS = 1024


def available() -> bool:
    return sys.platform == "win32"


# Printers that use no paper: Print to PDF, XPS Document Writer, OneNote,
# Fax, "print to file".
VIRTUAL_PORTS = frozenset({"nul:", "portprompt:", "shrfax:", "xpsport:", "file:"})
VIRTUAL_DRIVERS = ("microsoft print to pdf", "microsoft xps document writer", "onenote", "fax")


def is_virtual_port(port: str | None) -> bool:
    return (port or "").strip().lower() in VIRTUAL_PORTS


class SpoolerUnavailable(OSError):
    """The Windows print service did not answer (stopped, or not reachable)."""


@dataclass(frozen=True)
class PrinterInfo:
    name: str
    port: str
    driver: str
    datatype: str
    attributes: int
    shared: bool

    @property
    def keeps_printed_jobs(self) -> bool:
        return bool(self.attributes & PRINTER_ATTRIBUTE_KEEPPRINTEDJOBS)

    @property
    def on_this_pc(self) -> bool:
        """A queue of this PC, not a connection to another PC's shared printer."""
        return not self.attributes & PRINTER_ATTRIBUTE_NETWORK and not self.name.startswith("\\\\")


@dataclass(frozen=True)
class JobInfo:
    printer_name: str
    job_id: int
    document: str | None
    user: str | None
    machine: str | None
    datatype: str | None
    status: int
    total_pages: int
    pages_printed: int
    size_bytes: int
    submitted_at: datetime | None
    devmode: bytes | None

    @property
    def finished(self) -> bool:
        """Printed (or deleted): nothing more will change."""
        return bool(self.status & (JOB_STATUS_PRINTED | JOB_STATUS_COMPLETE | JOB_STATUS_DELETED))

    @property
    def cancelled(self) -> bool:
        return bool(self.status & (JOB_STATUS_DELETING | JOB_STATUS_DELETED)) and not (
            self.status & (JOB_STATUS_PRINTED | JOB_STATUS_COMPLETE)
        )


class _SystemTime(ctypes.Structure):
    _fields_ = [
        ("wYear", wintypes.WORD),
        ("wMonth", wintypes.WORD),
        ("wDayOfWeek", wintypes.WORD),
        ("wDay", wintypes.WORD),
        ("wHour", wintypes.WORD),
        ("wMinute", wintypes.WORD),
        ("wSecond", wintypes.WORD),
        ("wMilliseconds", wintypes.WORD),
    ]


class _DevModeHead(ctypes.Structure):
    """Only the part of DEVMODEW needed to know its full size."""

    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
    ]


class _PrinterInfo2(ctypes.Structure):
    _fields_ = [
        ("pServerName", wintypes.LPWSTR),
        ("pPrinterName", wintypes.LPWSTR),
        ("pShareName", wintypes.LPWSTR),
        ("pPortName", wintypes.LPWSTR),
        ("pDriverName", wintypes.LPWSTR),
        ("pComment", wintypes.LPWSTR),
        ("pLocation", wintypes.LPWSTR),
        ("pDevMode", ctypes.c_void_p),
        ("pSepFile", wintypes.LPWSTR),
        ("pPrintProcessor", wintypes.LPWSTR),
        ("pDatatype", wintypes.LPWSTR),
        ("pParameters", wintypes.LPWSTR),
        ("pSecurityDescriptor", ctypes.c_void_p),
        ("Attributes", wintypes.DWORD),
        ("Priority", wintypes.DWORD),
        ("DefaultPriority", wintypes.DWORD),
        ("StartTime", wintypes.DWORD),
        ("UntilTime", wintypes.DWORD),
        ("Status", wintypes.DWORD),
        ("cJobs", wintypes.DWORD),
        ("AveragePPM", wintypes.DWORD),
    ]


class _JobInfo2(ctypes.Structure):
    _fields_ = [
        ("JobId", wintypes.DWORD),
        ("pPrinterName", wintypes.LPWSTR),
        ("pMachineName", wintypes.LPWSTR),
        ("pUserName", wintypes.LPWSTR),
        ("pDocument", wintypes.LPWSTR),
        ("pNotifyName", wintypes.LPWSTR),
        ("pDatatype", wintypes.LPWSTR),
        ("pPrintProcessor", wintypes.LPWSTR),
        ("pParameters", wintypes.LPWSTR),
        ("pDriverName", wintypes.LPWSTR),
        ("pDevMode", ctypes.c_void_p),
        ("pStatus", wintypes.LPWSTR),
        ("pSecurityDescriptor", ctypes.c_void_p),
        ("Status", wintypes.DWORD),
        ("Priority", wintypes.DWORD),
        ("Position", wintypes.DWORD),
        ("StartTime", wintypes.DWORD),
        ("UntilTime", wintypes.DWORD),
        ("TotalPages", wintypes.DWORD),
        ("Size", wintypes.DWORD),
        ("Submitted", _SystemTime),
        ("Time", wintypes.DWORD),
        ("PagesPrinted", wintypes.DWORD),
    ]


class _FormInfo1(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("pName", wintypes.LPWSTR),
        ("cx", wintypes.LONG),  # Size: thousandths of a millimetre
        ("cy", wintypes.LONG),
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _PrinterDefaults(ctypes.Structure):
    _fields_ = [("pDatatype", wintypes.LPWSTR), ("pDevMode", ctypes.c_void_p), ("DesiredAccess", wintypes.DWORD)]


_winspool: ctypes.WinDLL | None = None


def _api() -> ctypes.WinDLL:
    global _winspool
    if _winspool is None:
        dll = ctypes.WinDLL("winspool.drv", use_last_error=True)
        handle = ctypes.POINTER(wintypes.HANDLE)
        dll.EnumPrintersW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPDWORD]
        dll.EnumPrintersW.restype = wintypes.BOOL
        dll.OpenPrinterW.argtypes = [wintypes.LPWSTR, handle, ctypes.c_void_p]
        dll.OpenPrinterW.restype = wintypes.BOOL
        dll.ClosePrinter.argtypes = [wintypes.HANDLE]
        dll.ClosePrinter.restype = wintypes.BOOL
        dll.EnumJobsW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPDWORD]
        dll.EnumJobsW.restype = wintypes.BOOL
        dll.GetJobW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.LPDWORD]
        dll.GetJobW.restype = wintypes.BOOL
        dll.SetJobW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dll.SetJobW.restype = wintypes.BOOL
        dll.GetFormW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.LPDWORD]
        dll.GetFormW.restype = wintypes.BOOL
        dll.ReadPrinter.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.LPDWORD]
        dll.ReadPrinter.restype = wintypes.BOOL
        dll.GetPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.LPDWORD]
        dll.GetPrinterW.restype = wintypes.BOOL
        dll.SetPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dll.SetPrinterW.restype = wintypes.BOOL
        dll.FindFirstPrinterChangeNotification.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        dll.FindFirstPrinterChangeNotification.restype = wintypes.HANDLE
        dll.FindNextPrinterChangeNotification.argtypes = [wintypes.HANDLE, wintypes.LPDWORD, ctypes.c_void_p, ctypes.c_void_p]
        dll.FindNextPrinterChangeNotification.restype = wintypes.BOOL
        dll.FindClosePrinterChangeNotification.argtypes = [wintypes.HANDLE]
        dll.FindClosePrinterChangeNotification.restype = wintypes.BOOL
        _winspool = dll
    return _winspool


def is_virtual(printer: PrinterInfo) -> bool:
    driver = printer.driver.lower()
    return is_virtual_port(printer.port) or any(name in driver for name in VIRTUAL_DRIVERS)


def _text(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value[:limit] if value else None


def _devmode_bytes(pointer: int | None) -> bytes | None:
    if not pointer:
        return None
    head = _DevModeHead.from_address(pointer)
    size = int(head.dmSize) + int(head.dmDriverExtra)
    if size < ctypes.sizeof(_DevModeHead) or size > 65536:
        return None
    return ctypes.string_at(pointer, size)


def _submitted(value: _SystemTime) -> datetime | None:
    try:
        return datetime(
            value.wYear, value.wMonth, value.wDay, value.wHour, value.wMinute, value.wSecond, value.wMilliseconds * 1000, tzinfo=UTC
        )
    except ValueError:
        return None


def _enumerate(call: object, *args: object, struct: type[ctypes.Structure]) -> list[ctypes.Structure]:
    """The usual two-call pattern: ask the size, then fill a buffer."""
    needed, returned = wintypes.DWORD(0), wintypes.DWORD(0)
    call(*args, None, 0, ctypes.byref(needed), ctypes.byref(returned))  # type: ignore[operator]
    if needed.value == 0:
        return []
    buffer = ctypes.create_string_buffer(needed.value)
    if not call(*args, buffer, needed.value, ctypes.byref(needed), ctypes.byref(returned)):  # type: ignore[operator]
        return []
    # from_buffer keeps the buffer alive: the rows' strings point into it.
    return list((struct * returned.value).from_buffer(buffer))


def printers() -> list[PrinterInfo]:
    """Every printer of this PC and every shared printer it is connected to.
    Raises SpoolerUnavailable when the print service does not answer."""
    if not available():
        return []
    api = _api()
    flags = PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS
    needed, returned = wintypes.DWORD(0), wintypes.DWORD(0)
    if not api.EnumPrintersW(flags, None, 2, None, 0, ctypes.byref(needed), ctypes.byref(returned)):
        error = ctypes.get_last_error()
        if error != _ERROR_INSUFFICIENT_BUFFER:
            raise SpoolerUnavailable(error, "The Windows print service did not answer")
    rows = _enumerate(api.EnumPrintersW, flags, None, 2, struct=_PrinterInfo2)
    found = []
    for row in rows:
        name = row.pPrinterName
        if not name:
            continue
        found.append(
            PrinterInfo(
                name=name,
                port=row.pPortName or "",
                driver=row.pDriverName or "",
                datatype=row.pDatatype or "",
                attributes=int(row.Attributes),
                shared=bool(row.pShareName),
            )
        )
    return found


class Printer:
    """An open queue handle (closed on exit)."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.handle = wintypes.HANDLE()

    def __enter__(self) -> Printer | None:
        if not available() or not _api().OpenPrinterW(self.name, ctypes.byref(self.handle), None):
            return None
        return self

    def __exit__(self, *_: object) -> None:
        if self.handle:
            _api().ClosePrinter(self.handle)
            self.handle = wintypes.HANDLE()


def _job(printer_name: str, row: object) -> JobInfo:
    return JobInfo(
        printer_name=printer_name,
        job_id=int(row.JobId),  # type: ignore[attr-defined]
        document=_text(row.pDocument, 255),  # type: ignore[attr-defined]
        user=_text(row.pUserName, 200),  # type: ignore[attr-defined]
        machine=_text(row.pMachineName, 200),  # type: ignore[attr-defined]
        datatype=_text(row.pDatatype, 40),  # type: ignore[attr-defined]
        status=int(row.Status),  # type: ignore[attr-defined]
        total_pages=int(row.TotalPages),  # type: ignore[attr-defined]
        pages_printed=int(row.PagesPrinted),  # type: ignore[attr-defined]
        size_bytes=int(row.Size),  # type: ignore[attr-defined]
        submitted_at=_submitted(row.Submitted),  # type: ignore[attr-defined]
        devmode=_devmode_bytes(row.pDevMode),  # type: ignore[attr-defined]
    )


def jobs(printer_name: str) -> list[JobInfo]:
    with Printer(printer_name) as printer:
        if printer is None:
            return []
        rows = _enumerate(_api().EnumJobsW, printer.handle, 0, _MAX_JOBS, 2, struct=_JobInfo2)
        return [_job(printer_name, row) for row in rows]


def form_size_mm(printer_name: str, form_name: str) -> tuple[int, int] | None:
    """The paper size of a named form (e.g. "A4") in whole millimetres."""
    with Printer(printer_name) as printer:
        if printer is None:
            return None
        needed = wintypes.DWORD(0)
        api = _api()
        api.GetFormW(printer.handle, form_name, 1, None, 0, ctypes.byref(needed))
        if needed.value == 0:
            return None
        buffer = ctypes.create_string_buffer(needed.value)
        if not api.GetFormW(printer.handle, form_name, 1, buffer, needed.value, ctypes.byref(needed)):
            return None
        form = _FormInfo1.from_buffer(buffer)
        if form.cx <= 0 or form.cy <= 0:
            return None
        return round(form.cx / 1000), round(form.cy / 1000)


def read_job_data(printer_name: str, job_id: int, limit: int) -> bytes | None:
    """The job's spooled data (V2), at most ``limit`` bytes; None if Windows
    does not let this user read it or it is larger."""
    with Printer(f"{printer_name},Job {job_id}") as job:
        if job is None:
            return None
        chunks: list[bytes] = []
        total = 0
        buffer = ctypes.create_string_buffer(1024 * 1024)
        read = wintypes.DWORD(0)
        while True:
            if not _api().ReadPrinter(job.handle, buffer, len(buffer), ctypes.byref(read)):
                return None
            if read.value == 0:
                break
            total += read.value
            if total > limit:
                return None
            chunks.append(buffer.raw[: read.value])
        return b"".join(chunks)


def delete_job(printer_name: str, job_id: int) -> bool:
    with Printer(printer_name) as printer:
        if printer is None:
            return False
        return bool(_api().SetJobW(printer.handle, job_id, 0, None, JOB_CONTROL_DELETE))


def set_keep_printed_jobs(printer_name: str, keep: bool) -> bool:
    """Turn "Keep printed documents" on or off (V3 setup). Needs administrator
    rights; returns False when Windows refuses. Only the attribute changes:
    the printer's security and default settings are left as they are."""
    defaults = _PrinterDefaults(None, None, PRINTER_ALL_ACCESS)
    handle = wintypes.HANDLE()
    api = _api()
    if not available() or not api.OpenPrinterW(printer_name, ctypes.byref(handle), ctypes.byref(defaults)):
        return False
    try:
        needed = wintypes.DWORD(0)
        api.GetPrinterW(handle, 2, None, 0, ctypes.byref(needed))
        if needed.value == 0:
            return False
        buffer = ctypes.create_string_buffer(needed.value)
        if not api.GetPrinterW(handle, 2, buffer, needed.value, ctypes.byref(needed)):
            return False
        info = _PrinterInfo2.from_buffer(buffer)
        attributes = int(info.Attributes)
        wanted = attributes | PRINTER_ATTRIBUTE_KEEPPRINTEDJOBS if keep else attributes & ~PRINTER_ATTRIBUTE_KEEPPRINTEDJOBS
        if wanted == attributes:
            return True
        info.Attributes = wanted
        info.pSecurityDescriptor = None  # NULL: the security is not changed
        info.pDevMode = None  # NULL: the default settings are not changed
        return bool(api.SetPrinterW(handle, 2, buffer, 0))
    finally:
        api.ClosePrinter(handle)
