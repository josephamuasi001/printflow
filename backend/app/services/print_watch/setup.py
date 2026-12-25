"""The one-time setup of Windows for the print watch (V3).

The desktop app starts the backend in this mode with Windows' "run as
administrator" prompt (``--print-watch-setup RESULT_FILE``); the Owner/Admin
must approve it. It changes three Windows settings and nothing else:

1. The print log (``eventlog.CHANNEL``) is turned on and may grow to
   ``LOG_MAX_BYTES``, overwriting its oldest entries when full (so it never
   stops). Windows' own ``wevtutil`` does it.
2. The policy "Allow job name in event logs" is turned on, so the log holds
   the real document names instead of "Print Document".
3. "Keep printed documents" is turned on for each real printer of this PC
   (not virtual printers, not other PCs' shared printers). A printed job then
   stays in the queue until PrintFlow has read its pages; PrintFlow removes it
   after recording it, only on the printers listed here as changed by it.

It writes what it did to RESULT_FILE (JSON); the running backend reads that
file (``apply_result``), checks it against Windows and records the setup.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from backend.app.services.print_watch import eventlog, spooler

LOG_MAX_BYTES = 100 * 1024 * 1024
POLICY_KEY = r"SOFTWARE\Policies\Microsoft\Windows NT\Printers"
POLICY_VALUE = "ShowJobTitleInEventLogs"
RESULT_VERSION = 1
RESULT_MAX_BYTES = 64 * 1024
FLAG = "--print-watch-setup"


@dataclass
class SetupResult:
    log_on: bool = False
    job_names: bool = False
    changed_printers: list[str] = field(default_factory=list)  # PrintFlow turned "keep" on
    already_keeping: list[str] = field(default_factory=list)  # set by someone else: left alone
    failed_printers: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps({"version": RESULT_VERSION, **self.__dict__})


def is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def printers_to_keep(printers: list[spooler.PrinterInfo]) -> list[spooler.PrinterInfo]:
    """The printers whose printed documents are kept: this PC's real ones."""
    return [p for p in printers if p.on_this_pc and not spooler.is_virtual(p)]


def _wevtutil() -> str:
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wevtutil.exe")


def turn_log_on() -> bool:
    completed = subprocess.run(  # noqa: S603 - Windows' own tool, fixed arguments
        [_wevtutil(), "sl", eventlog.CHANNEL, "/e:true", f"/ms:{LOG_MAX_BYTES}", "/rt:false"],
        capture_output=True,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    return completed.returncode == 0


def allow_job_names() -> bool:
    import winreg  # Windows only

    try:
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, POLICY_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
            winreg.SetValueEx(key, POLICY_VALUE, 0, winreg.REG_DWORD, 1)
        return True
    except OSError:
        return False


def run(
    *,
    list_printers: Callable[[], list[spooler.PrinterInfo]] = spooler.printers,
    log_on: Callable[[], bool] = turn_log_on,
    job_names: Callable[[], bool] = allow_job_names,
    keep: Callable[[str, bool], bool] = spooler.set_keep_printed_jobs,
) -> SetupResult:
    result = SetupResult()
    result.log_on = log_on()
    if not result.log_on:
        result.problems.append("The Windows print log could not be turned on.")
    result.job_names = job_names()
    if not result.job_names:
        result.problems.append("Windows could not be set to write document names in its print log.")
    try:
        printers = printers_to_keep(list_printers())
    except spooler.SpoolerUnavailable:
        result.problems.append("The Windows print service did not answer.")
        printers = []
    for printer in printers:
        if printer.keeps_printed_jobs:
            result.already_keeping.append(printer.name)
        elif keep(printer.name, True):
            result.changed_printers.append(printer.name)
        else:
            result.failed_printers.append(printer.name)
    if result.failed_printers:
        result.problems.append("Some printers could not be set to keep printed documents.")
    return result


def main(args: list[str]) -> int:
    """``--print-watch-setup RESULT_FILE`` (run as administrator)."""
    if len(args) != 1:
        sys.stderr.write("PrintFlow print watch setup: expected one result file\n")
        return 2
    target = Path(args[0])
    if not target.is_absolute() or target.name != "print-watch-setup.json":
        sys.stderr.write("PrintFlow print watch setup: invalid result file\n")
        return 2
    if not is_elevated():
        result = SetupResult(problems=["The setup needs administrator rights."])
    else:
        result = run()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(result.to_json(), encoding="utf-8")
    os.replace(temporary, target)
    return 0 if not result.problems else 1


def read_result(path: Path) -> SetupResult | None:
    """The helper's result file, checked; None if missing or not valid."""
    try:
        if not path.is_file() or path.stat().st_size > RESULT_MAX_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != RESULT_VERSION:
        return None

    def names(key: str) -> list[str]:
        value = data.get(key)
        if not isinstance(value, list):
            return []
        return [n for n in value if isinstance(n, str) and 0 < len(n) <= 220][:100]

    return SetupResult(
        log_on=data.get("log_on") is True,
        job_names=data.get("job_names") is True,
        changed_printers=names("changed_printers"),
        already_keeping=names("already_keeping"),
        failed_printers=names("failed_printers"),
        problems=[p[:200] for p in names("problems")],
    )
