"""R2: Word, Excel, PowerPoint and RTF files become PDFs automatically, with
the Microsoft Office installed on the shop PC (no new library, no internet).

The preparation queue (preparation.py) calls ``convert`` for one file at a
time. Safety, because the file is a customer's and untrusted:

- Office only ever sees a COPY, named ``source.<ext>`` (never the customer's
  file name), inside the document's private work folder; the original is
  never opened by Office.
- Macros are forced off (``AutomationSecurity = msoAutomationSecurityForceDisable``)
  before any file is opened. Files are opened read-only, links are not
  updated (Word's "update links at open" and "update fields before printing"
  are switched off for the run and put back after; Excel opens with
  ``UpdateLinks = 0``), alerts are off, nothing is added to recent files.
- Password-protected files are not unlocked: a made-up password is given so
  Office refuses at once instead of asking.
- Office runs hidden, under a time limit. If it does not finish, the
  PowerShell runner and the Office instance it started (only that one, by
  process id, never staff's own Word windows) are stopped.

Word prints document content without comments or tracked-change balloons;
Excel prints every sheet with content, honouring print areas; PowerPoint
prints one slide per page. If anything fails the file stays for staff to
prepare by hand (Portal P3: Open in Word, Attach edited PDF), with the
reason recorded. Nothing here prints.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from backend.app.models import document as doc

logger = logging.getLogger("printflow.documents")

# On in the app on Windows; the test suite switches it off (conftest) and on
# only where a test asks for it.
ENABLED = sys.platform == "win32"
TIMEOUT_SECONDS = 300
# After converting, how long Office may take to close before it is stopped.
CLOSE_GRACE_SECONDS = 10

APP_FOR_TYPE = {
    doc.DOC: "word",
    doc.DOCX: "word",
    doc.RTF: "word",
    doc.XLS: "excel",
    doc.XLSX: "excel",
    doc.PPT: "powerpoint",
    doc.PPTX: "powerpoint",
}
EXTENSION_FOR_TYPE = {
    doc.DOC: "doc",
    doc.DOCX: "docx",
    doc.RTF: "rtf",
    doc.XLS: "xls",
    doc.XLSX: "xlsx",
    doc.PPT: "ppt",
    doc.PPTX: "pptx",
}
PROGRAM_NAMES = {"word": "Word", "excel": "Excel", "powerpoint": "PowerPoint"}

# Exit codes of the runner script.
_CODES = {
    10: "office_not_installed",
    11: "office_open_failed",
    12: "office_export_failed",
}

# Reasons shown to staff (the queue stores the code; the frontend explains it).
MESSAGES = {
    "office_not_installed": "Microsoft Office is not installed on this PC, so the file was not converted.",
    "office_open_failed": "Office could not open the file (it may be password-protected or damaged).",
    "office_export_failed": "Office opened the file but could not save it as a PDF (it may be empty).",
    "office_timeout": "Office took too long to convert the file.",
    "office_no_output": "Office did not produce a PDF.",
    "office_pdf_unreadable": "The PDF Office made could not be read.",
    "office_error": "The file could not be converted.",
}

RUNNER = r"""
param([string]$App, [string]$Source, [string]$Output, [string]$PidFile)
$ErrorActionPreference = 'Stop'
$exe = @{ word = 'WINWORD'; excel = 'EXCEL'; powerpoint = 'POWERPNT' }[$App]
$progId = @{ word = 'Word.Application'; excel = 'Excel.Application'; powerpoint = 'PowerPoint.Application' }[$App]
$noPassword = 'PrintFlow-no-password'
$missing = [Type]::Missing
$before = @(Get-Process -Name $exe -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
try { $office = New-Object -ComObject $progId } catch { exit 10 }
# The Office process this run started (empty if Office reused one: then
# nothing is ever stopped by PrintFlow).
$started = @(Get-Process -Name $exe -ErrorAction SilentlyContinue | Where-Object { $before -notcontains $_.Id } | ForEach-Object { $_.Id })
Set-Content -LiteralPath $PidFile -Value ($started -join ',') -Encoding ascii
$code = 0
$restore = $null
try {
    $office.AutomationSecurity = 3  # msoAutomationSecurityForceDisable: no macros
    if ($App -eq 'word') {
        $office.Visible = $false
        $office.DisplayAlerts = 0
        $restore = @($office.Options.UpdateLinksAtOpen, $office.Options.UpdateFieldsAtPrint)
        $office.Options.UpdateLinksAtOpen = $false
        $office.Options.UpdateFieldsAtPrint = $false
        try {
            # FileName, ConfirmConversions, ReadOnly, AddToRecentFiles, PasswordDocument, PasswordTemplate,
            # Revert, WritePasswordDocument, WritePasswordTemplate
            $document = $office.Documents.Open($Source, $false, $true, $false, $noPassword, $noPassword, $false, $noPassword, $noPassword)
        } catch { $code = 11 }
        if ($code -eq 0) {
            # PDF (17), no opening after, optimised for print (0), all pages (0), from, to,
            # document content without comments or markup (0)
            try { $document.ExportAsFixedFormat($Output, 17, $false, 0, 0, 1, 1, 0) } catch { $code = 12 }
            $document.Close(0)
        }
    } elseif ($App -eq 'excel') {
        $office.Visible = $false
        $office.DisplayAlerts = $false
        $office.EnableEvents = $false
        try {
            # FileName, UpdateLinks (0: never), ReadOnly, Format, Password, WriteResPassword (a made-up
            # one breaks ordinary files), IgnoreReadOnlyRecommended
            $workbook = $office.Workbooks.Open($Source, 0, $true, $missing, $noPassword, $missing, $true)
        } catch { $code = 11 }
        if ($code -eq 0) {
            # PDF (0), standard quality (0), no document properties, print areas honoured
            try { $workbook.ExportAsFixedFormat(0, $Output, 0, $false, $false) } catch { $code = 12 }
            $workbook.Close($false)
        }
    } else {
        $office.DisplayAlerts = 1  # ppAlertsNone
        try {
            # "file::password::" makes a protected file fail at once instead of asking.
            # FileName, ReadOnly (msoTrue), Untitled (msoFalse), WithWindow (msoFalse)
            $presentation = $office.Presentations.Open("$($Source)::$($noPassword)::", -1, 0, 0)
        } catch { $code = 11 }
        if ($code -eq 0) {
            try { $presentation.SaveAs($Output, 32) } catch { $code = 12 }  # ppSaveAsPDF
            $presentation.Close()
        }
    }
} catch {
    if ($code -eq 0) { $code = 12 }
} finally {
    try {
        if ($restore -ne $null) {
            $office.Options.UpdateLinksAtOpen = $restore[0]
            $office.Options.UpdateFieldsAtPrint = $restore[1]
        }
    } catch { }
    try { if ($App -eq 'word') { $office.Quit(0) } else { $office.Quit() } } catch { }
    try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($office) } catch { }
}
exit $code
"""


def program_for(kind: str) -> str | None:
    """'Word', 'Excel' or 'PowerPoint' for a file PrintFlow converts with Office."""
    app = APP_FOR_TYPE.get(kind)
    return PROGRAM_NAMES[app] if app else None


def _failed(code: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": MESSAGES.get(code, MESSAGES["office_error"])}


def _powershell() -> str:
    # The system's own PowerShell, never one found on PATH.
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def _stop_started(pid_file: Path, *, grace_seconds: float = 0) -> None:
    """Waits up to ``grace_seconds`` for the Office instance this run started
    (its recorded process id) to close by itself, then stops it. Office does
    not always exit when asked over automation, and a hidden instance left
    behind would keep running. Only that instance is ever touched: staff's
    own Word or Excel windows are other processes."""
    try:
        ids = [int(part) for part in pid_file.read_text(encoding="ascii").strip().split(",") if part.strip()]
    except (OSError, ValueError):
        return
    if sys.platform != "win32":
        return
    import ctypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    synchronize, terminate, wait_timeout = 0x00100000, 0x0001, 0x00000102
    for pid in ids:
        handle = kernel32.OpenProcess(synchronize | terminate, False, pid)
        if not handle:
            continue  # already gone
        try:
            if kernel32.WaitForSingleObject(ctypes.c_void_p(handle), int(grace_seconds * 1000)) == wait_timeout:
                kernel32.TerminateProcess(ctypes.c_void_p(handle), 1)
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))


def convert(source: Path, kind: str, work: Path, *, timeout: float = TIMEOUT_SECONDS) -> dict[str, Any]:
    """Make ``work/office.pdf`` from ``source`` (an Office or RTF original,
    already verified). Returns ``{"ok": True, "pdf": Path}`` or
    ``{"ok": False, "code": ..., "message": ...}``. ``work`` is private to
    this document and removed by the caller."""
    app = APP_FOR_TYPE.get(kind)
    if app is None:
        return _failed("office_error")
    if sys.platform != "win32":
        return _failed("office_not_installed")
    work.mkdir(parents=True, exist_ok=True)
    copy = work / f"source.{EXTENSION_FOR_TYPE[kind]}"
    shutil.copyfile(source, copy)
    output = work / "office.pdf"
    pid_file = work / "office.pid"
    script = work / "convert.ps1"
    script.write_text(RUNNER, encoding="utf-8-sig")
    command = [
        _powershell(),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-App",
        app,
        "-Source",
        str(copy),
        "-Output",
        str(output),
        "-PidFile",
        str(pid_file),
    ]
    try:
        runner = subprocess.Popen(  # noqa: S603 - fixed program and arguments, no shell
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=work,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return _failed("office_error")
    try:
        exit_code = runner.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        runner.kill()
        runner.wait()
        _stop_started(pid_file)
        logger.warning("Office conversion stopped after %s seconds", timeout)
        return _failed("office_timeout")
    _stop_started(pid_file, grace_seconds=CLOSE_GRACE_SECONDS)
    if exit_code != 0:
        return _failed(_CODES.get(exit_code, "office_error"))
    if not output.is_file() or output.stat().st_size == 0:
        return _failed("office_no_output")
    return {"ok": True, "pdf": output}  