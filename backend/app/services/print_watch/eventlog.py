"""The Windows print log (V3): what Windows itself wrote about each print.

Windows can keep a log of printing (Event Viewer: Applications and Services
Logs > Microsoft > Windows > PrintService > Operational). It is off by
default; the one-time setup (``setup``) turns it on. Every printed document
then gets an entry 307, "Document N, NAME owned by USER on PC was printed on
PRINTER through port PORT. Size in bytes: B. Pages printed: P."

PrintFlow reads it (any signed-in Windows user may read it, only an
administrator may clear it) to record prints made while PrintFlow was not
watching. The log says nothing about colour, paper or sides.

Read through wevtapi.dll with ctypes: no extra dependency.
"""

from __future__ import annotations

import ctypes
import re
import sys
import xml.etree.ElementTree as ElementTree
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime

CHANNEL = "Microsoft-Windows-PrintService/Operational"
DOCUMENT_PRINTED = 307

# wevtapi values
_EVT_QUERY_CHANNEL_PATH = 0x1
_EVT_QUERY_FORWARD = 0x100
_EVT_RENDER_EVENT_XML = 1
_EVT_OPEN_CHANNEL_PATH = 1
_EVT_LOG_NUMBER_OF_RECORDS = 5
_EVT_LOG_OLDEST_RECORD = 6
_EVT_CHANNEL_CONFIG_ENABLED = 0
_EVT_CHANNEL_MAX_SIZE = 8
_ERROR_NO_MORE_ITEMS = 259
_ERROR_INSUFFICIENT_BUFFER = 122
_BATCH = 32


@dataclass(frozen=True)
class LoggedPrint:
    record_id: int
    at: datetime
    job_id: int
    document: str | None
    user: str | None
    machine: str | None
    printer: str
    port: str | None
    size_bytes: int | None
    pages: int | None


@dataclass(frozen=True)
class LogState:
    enabled: bool
    max_bytes: int | None
    oldest: int | None  # record numbers; None when the log is empty
    newest: int | None


class _Variant(ctypes.Structure):
    _fields_ = [("value", ctypes.c_uint64), ("count", wintypes.DWORD), ("type", wintypes.DWORD)]


_wevtapi: ctypes.WinDLL | None = None


def _api() -> ctypes.WinDLL:
    global _wevtapi
    if _wevtapi is None:
        dll = ctypes.WinDLL("wevtapi.dll", use_last_error=True)
        handle = ctypes.c_void_p
        dll.EvtQuery.argtypes = [handle, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        dll.EvtQuery.restype = handle
        dll.EvtNext.argtypes = [handle, wintypes.DWORD, ctypes.POINTER(handle), wintypes.DWORD, wintypes.DWORD, wintypes.LPDWORD]
        dll.EvtNext.restype = wintypes.BOOL
        dll.EvtRender.argtypes = [handle, handle, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.LPDWORD, wintypes.LPDWORD]
        dll.EvtRender.restype = wintypes.BOOL
        dll.EvtClose.argtypes = [handle]
        dll.EvtClose.restype = wintypes.BOOL
        dll.EvtOpenLog.argtypes = [handle, wintypes.LPCWSTR, wintypes.DWORD]
        dll.EvtOpenLog.restype = handle
        dll.EvtGetLogInfo.argtypes = [handle, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_Variant), wintypes.LPDWORD]
        dll.EvtGetLogInfo.restype = wintypes.BOOL
        dll.EvtOpenChannelConfig.argtypes = [handle, wintypes.LPCWSTR, wintypes.DWORD]
        dll.EvtOpenChannelConfig.restype = handle
        dll.EvtGetChannelConfigProperty.argtypes = [handle, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_Variant), wintypes.LPDWORD]
        dll.EvtGetChannelConfigProperty.restype = wintypes.BOOL
        _wevtapi = dll
    return _wevtapi


def available() -> bool:
    return sys.platform == "win32"


# --- reading the XML of one entry ------------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _time(text: str | None) -> datetime | None:
    """'2026-12-25T10:00:00.1234567Z' (seven decimals) as a UTC datetime."""
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?Z?", (text or "").strip())
    if match is None:
        return None
    try:
        at = datetime.fromisoformat(match.group(1)).replace(tzinfo=UTC)
    except ValueError:
        return None
    fraction = (match.group(2) or "0")[:6].ljust(6, "0")
    return at.replace(microsecond=int(fraction))


def _number(text: str | None) -> int | None:
    try:
        return int((text or "").strip())
    except ValueError:
        return None


def _clean(text: str | None, limit: int) -> str | None:
    text = (text or "").strip()
    return text[:limit] if text else None


def parse_entry(xml: str) -> tuple[int, int, datetime] | None:
    """(record number, event id, time) of any log entry."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return None
    record = event = at = None
    for element in root.iter():
        name = _local(element.tag)
        if name == "EventRecordID":
            record = _number(element.text)
        elif name == "EventID":
            event = _number(element.text)
        elif name == "TimeCreated":
            at = _time(element.get("SystemTime"))
    if record is None or event is None or at is None:
        return None
    return record, event, at


def parse_printed(xml: str) -> LoggedPrint | None:
    """One entry 307 (Param1..Param8, in Windows' own order)."""
    head = parse_entry(xml)
    if head is None or head[1] != DOCUMENT_PRINTED:
        return None
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return None
    params: dict[str, str | None] = {}
    for element in root.iter():
        name = _local(element.tag)
        if re.fullmatch(r"Param[1-8]", name):
            params[name] = element.text
    job_id, printer = _number(params.get("Param1")), _clean(params.get("Param5"), 200)
    if job_id is None or printer is None:
        return None
    return LoggedPrint(
        record_id=head[0],
        at=head[2],
        job_id=job_id,
        document=_clean(params.get("Param2"), 255),
        user=_clean(params.get("Param3"), 200),
        machine=_clean(params.get("Param4"), 200),
        printer=printer,
        port=_clean(params.get("Param6"), 200),
        size_bytes=_number(params.get("Param7")),
        pages=_number(params.get("Param8")),
    )


# --- Windows calls ---------------------------------------------------------------------


def _render(event: int) -> str | None:
    api = _api()
    used, count = wintypes.DWORD(0), wintypes.DWORD(0)
    api.EvtRender(None, event, _EVT_RENDER_EVENT_XML, 0, None, ctypes.byref(used), ctypes.byref(count))
    if ctypes.get_last_error() != _ERROR_INSUFFICIENT_BUFFER or used.value == 0:
        return None
    buffer = ctypes.create_string_buffer(used.value)
    if not api.EvtRender(None, event, _EVT_RENDER_EVENT_XML, used.value, buffer, ctypes.byref(used), ctypes.byref(count)):
        return None
    return buffer.raw[: used.value].decode("utf-16-le").rstrip("\x00")


def query(channel: str, xpath: str, limit: int) -> list[str]:
    """The XML of up to ``limit`` entries matching ``xpath``, oldest first."""
    if not available():
        return []
    api = _api()
    results = api.EvtQuery(None, channel, xpath, _EVT_QUERY_CHANNEL_PATH | _EVT_QUERY_FORWARD)
    if not results:
        return []
    found: list[str] = []
    try:
        events = (ctypes.c_void_p * _BATCH)()
        while len(found) < limit:
            returned = wintypes.DWORD(0)
            if not api.EvtNext(results, _BATCH, events, 0, 0, ctypes.byref(returned)):
                break  # ERROR_NO_MORE_ITEMS, or the log cannot be read
            for index in range(returned.value):
                try:
                    if len(found) < limit:
                        xml = _render(events[index])
                        if xml is not None:
                            found.append(xml)
                finally:
                    api.EvtClose(events[index])
    finally:
        api.EvtClose(results)
    return found


def _log_number(log: int, property_id: int) -> int | None:
    variant, used = _Variant(), wintypes.DWORD(0)
    if not _api().EvtGetLogInfo(log, property_id, ctypes.sizeof(variant), ctypes.byref(variant), ctypes.byref(used)):
        return None
    return int(variant.value)


def _config_value(config: int, property_id: int) -> int | None:
    variant, used = _Variant(), wintypes.DWORD(0)
    if not _api().EvtGetChannelConfigProperty(config, property_id, 0, ctypes.sizeof(variant), ctypes.byref(variant), ctypes.byref(used)):
        return None
    return int(variant.value)


def channel_state(channel: str = CHANNEL) -> LogState | None:
    """Is the log on, how big may it grow, which entries does it hold. None
    if Windows does not answer."""
    if not available():
        return None
    api = _api()
    config = api.EvtOpenChannelConfig(None, channel, 0)
    if not config:
        return None
    try:
        enabled = _config_value(config, _EVT_CHANNEL_CONFIG_ENABLED)
        max_bytes = _config_value(config, _EVT_CHANNEL_MAX_SIZE)
    finally:
        api.EvtClose(config)
    if enabled is None:
        return None
    oldest = newest = None
    log = api.EvtOpenLog(None, channel, _EVT_OPEN_CHANNEL_PATH)
    if log:
        try:
            count, first = _log_number(log, _EVT_LOG_NUMBER_OF_RECORDS), _log_number(log, _EVT_LOG_OLDEST_RECORD)
        finally:
            api.EvtClose(log)
        if count and first:
            oldest, newest = first, first + count - 1
    # A BOOL in the low 32 bits.
    return LogState(enabled=bool(enabled & 0xFFFFFFFF), max_bytes=max_bytes, oldest=oldest, newest=newest)


class WindowsLog:
    """The print log as the print watch uses it (tests pass a pretend one)."""

    def __init__(self, channel: str = CHANNEL) -> None:
        self.channel = channel

    def state(self) -> LogState | None:
        return channel_state(self.channel)

    def printed_after(self, record_id: int, limit: int) -> list[LoggedPrint]:
        xpath = f"*[System[(EventID={DOCUMENT_PRINTED}) and (EventRecordID>{int(record_id)})]]"
        found = []
        for xml in query(self.channel, xpath, limit):
            entry = parse_printed(xml)
            if entry is not None:
                found.append(entry)
        return found

    def time_of(self, record_id: int) -> datetime | None:
        """When entry ``record_id`` was written; None if it is not there."""
        for xml in query(self.channel, f"*[System[(EventRecordID={int(record_id)})]]", 1):
            entry = parse_entry(xml)
            if entry is not None:
                return entry[2]
        return None
