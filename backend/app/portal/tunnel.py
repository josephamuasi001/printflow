"""The Cloudflare tunnel (W2): runs cloudflared while online ordering is on.

cloudflared connects OUT from this PC to Cloudflare; customers reach the
shop's online address and Cloudflare passes their requests back down that
connection to the online portal on 127.0.0.1 (server.OnlinePortalServer).
Nothing on the PC listens on the internet and no router setting is needed.

- Test mode: a Quick Tunnel (``cloudflared tunnel --url ...``). Free, no
  account; Cloudflare gives a random <words>.trycloudflare.com address that
  changes on every start. It is read from cloudflared's output and given to
  the online portal, which then accepts that address only.
- Live mode: the shop's own tunnel, made once in the Cloudflare dashboard
  (public hostname -> http://127.0.0.1:<online port>). Its token is kept
  encrypted (services/portal/online.py) and given to cloudflared only in
  the TUNNEL_TOKEN variable: never on the command line (other programs can
  read command lines), never logged.
- It is watched: if cloudflared stops (no internet, PC asleep) it is started
  again after a pause that grows to a minute. The Wi-Fi portal and the rest
  of PrintFlow work the same without it.
- cloudflared is tied to this process with a Windows job object: if the
  backend ends in any way, Windows ends cloudflared too.
- cloudflared's own output is read for status only and never written to
  PrintFlow's logs (it names addresses and connection details).

The program is bundled next to the backend (``cloudflared.exe``);
``PRINTFLOW_CLOUDFLARED`` may point to another copy (development).
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from backend.app.core import dpapi
from backend.app.db.session import Database
from backend.app.services.portal import online as online_settings

logger = logging.getLogger(__name__)

PROGRAM_NAME = "cloudflared.exe"
FIRST_RETRY_SECONDS = 5.0
MAX_RETRY_SECONDS = 60.0
STOP_WAIT_SECONDS = 10.0

OFF, STARTING, CONNECTED, RETRYING, FAILED = "off", "starting", "connected", "retrying", "failed"

_QUICK_URL = re.compile(r"https://([a-z0-9-]+\.trycloudflare\.com)\b")
_CONNECTED = ("Registered tunnel connection", "Connection registered")
_TOKEN_REFUSED = ("Unauthorized", "invalid tunnel token", "Invalid tunnel secret", "Provided Tunnel token is not valid")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class TunnelStatus:
    state: str  # off / starting / connected / retrying / failed
    problem: str | None  # cloudflared_missing / token_missing / token_unreadable / token_refused / stopped
    test_hostname: str | None  # Test mode: the Quick Tunnel's address while it runs
    restarts: int


def find_program(environ: dict[str, str] | None = None) -> Path | None:
    env = os.environ if environ is None else environ
    override = env.get("PRINTFLOW_CLOUDFLARED")
    candidates = [Path(override)] if override else []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).parent / PROGRAM_NAME)
    else:
        candidates.append(Path(__file__).resolve().parents[3] / "backend" / "vendor" / PROGRAM_NAME)
    for path in candidates:
        if path.is_absolute() and path.is_file():
            return path
    return None


class _KillWithUs:
    """A Windows job object that ends its processes when PrintFlow ends."""

    def __init__(self) -> None:
        self._handle = None
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes

        class _Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _Io(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("r", "w", "o", "rb", "wb", "ob")]

        class _Extended(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _Basic),
                ("IoInfo", _Io),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            return
        info = _Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):  # extended limits
            kernel32.CloseHandle(handle)
            return
        self._kernel32 = kernel32
        self._handle = handle

    def add(self, process: subprocess.Popen[bytes]) -> bool:
        if self._handle is None:
            return False
        return bool(self._kernel32.AssignProcessToJobObject(self._handle, int(process._handle)))  # type: ignore[attr-defined]


class TunnelManager:
    def __init__(
        self,
        database: Database,
        set_test_hostname: Callable[[str | None], None],
        *,
        program: Sequence[str] | None = None,
    ) -> None:
        """``program``: the command to run instead of the bundled cloudflared (tests)."""
        self._database = database
        self._set_test_hostname = set_test_hostname
        self._program = list(program) if program else None
        self._lock = threading.Lock()
        self._wanted: tuple[str, int] | None = None  # (mode, port) of the running supervisor
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._state = OFF
        self._problem: str | None = None
        self._test_hostname: str | None = None
        self._restarts = 0
        self._job = _KillWithUs()

    # --- public ----------------------------------------------------------------------------------

    def status(self) -> TunnelStatus:
        with self._lock:
            return TunnelStatus(self._state, self._problem, self._test_hostname, self._restarts)

    def apply(self, *, restart: bool = False) -> TunnelStatus:
        """Start, stop or restart cloudflared to match the online settings."""
        current = online_settings.get_settings(self._database)
        wanted = (current.mode, current.port) if current.enabled else None
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
        if restart or wanted != self._wanted or (wanted is not None and not running):
            self._stop_supervisor()
            if wanted is not None:
                self._start_supervisor(wanted)
        return self.status()

    def stop(self) -> None:
        self._stop_supervisor()

    # --- internals ------------------------------------------------------------------------------

    def _set(self, state: str, problem: str | None = None) -> None:
        with self._lock:
            self._state, self._problem = state, problem

    def _start_supervisor(self, wanted: tuple[str, int]) -> None:
        self._stop = threading.Event()
        self._wanted = wanted
        with self._lock:
            self._restarts = 0
        self._set(STARTING)
        thread = threading.Thread(target=self._supervise, args=(wanted, self._stop), name="printflow-tunnel", daemon=True)
        self._thread = thread
        thread.start()

    def _stop_supervisor(self) -> None:
        self._stop.set()
        process = self._process
        if process is not None and process.poll() is None:
            process.terminate()
        if self._thread is not None:
            self._thread.join(STOP_WAIT_SECONDS)
        self._thread = None
        self._wanted = None
        self._forget_test_hostname()
        self._set(OFF)

    def _forget_test_hostname(self) -> None:
        with self._lock:
            self._test_hostname = None
        self._set_test_hostname(None)

    def _command(self, mode: str, port: int) -> tuple[list[str], dict[str, str]] | str:
        """The command and environment, or the problem that stops it."""
        if self._program is not None:
            base = list(self._program)
        else:
            path = find_program()
            if path is None:
                return "cloudflared_missing"
            base = [str(path)]
        # Nothing of PrintFlow's own environment is passed on.
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith(("PRINTFLOW_", "TUNNEL_"))}
        common = ["tunnel", "--no-autoupdate"]
        if mode == online_settings.LIVE:
            try:
                token = online_settings.load_token(self._database)
            except (dpapi.DpapiError, ValueError):
                return "token_unreadable"
            if not token:
                return "token_missing"
            env["TUNNEL_TOKEN"] = token
            return [*base, *common, "run"], env
        return [*base, *common, "--url", f"http://{online_settings.LOCAL_HOST}:{port}"], env

    def _supervise(self, wanted: tuple[str, int], stop: threading.Event) -> None:
        mode, port = wanted
        pause = FIRST_RETRY_SECONDS
        while not stop.is_set():
            prepared = self._command(mode, port)
            if isinstance(prepared, str):
                self._set(FAILED, prepared)
                logger.warning("The online tunnel cannot start: %s", prepared)
                stop.wait(MAX_RETRY_SECONDS)  # e.g. the token is pasted meanwhile: apply() restarts it
                continue
            command, env = prepared
            self._set(STARTING)
            try:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    env=env,
                    creationflags=_NO_WINDOW,
                )
            except OSError:
                self._set(FAILED, "cloudflared_missing")
                logger.warning("The online tunnel program could not be started")
                stop.wait(MAX_RETRY_SECONDS)
                continue
            self._job.add(process)
            self._process = process
            if stop.is_set():  # stopped while starting
                process.terminate()
            logger.info("Online tunnel started (%s mode)", mode)
            refused, connected = self._read_output(process.stderr, mode)  # until cloudflared ends
            process.wait()
            self._process = None
            self._forget_test_hostname()
            if stop.is_set():
                break
            with self._lock:
                self._restarts += 1
            problem = "token_refused" if refused else "stopped"
            self._set(RETRYING, problem)
            logger.warning("The online tunnel stopped (%s); starting it again in %d seconds", problem, int(pause))
            if connected:  # it worked for a while: try again soon
                pause = FIRST_RETRY_SECONDS
            if stop.wait(pause):
                break
            pause = min(pause * 2, MAX_RETRY_SECONDS)
        logger.info("Online tunnel stopped")

    def _read_output(self, stream: IO[bytes] | None, mode: str) -> tuple[bool, bool]:
        """Follow cloudflared's output until it ends: the test address and
        'connected'. Returns (token refused, was connected)."""
        refused = connected = False
        if stream is None:
            return refused, connected
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace")[:2000]
            if mode == online_settings.TEST:
                match = _QUICK_URL.search(line)
                if match and online_settings.is_test_hostname(match.group(1)):
                    with self._lock:
                        self._test_hostname = match.group(1)
                    self._set_test_hostname(match.group(1))
            if any(marker in line for marker in _CONNECTED):
                connected = True
                self._set(CONNECTED)
            if any(marker.lower() in line.lower() for marker in _TOKEN_REFUSED):
                refused = True
        stream.close()
        return refused, connected
