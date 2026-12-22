"""Is the portal's Wi-Fi a "Public" network in Windows? (read only)

Windows sorts every network into Private (home, work, a shop's own Wi-Fi) or
Public (cafes, hotspots). Windows Firewall usually blocks other devices from
reaching programs on Public networks, so phones scanning the QR code then
silently get nothing. PrintFlow only READS the category of the network the
portal uses and tells staff how to change it; it never changes it.

One PowerShell call (Get-NetIPAddress / Get-NetConnectionProfile), at most
once a minute per address. The address was already checked to be a private
IPv4 address of this PC (settings.check_host), so it is safe in the command.
"""

from __future__ import annotations

import ipaddress
import logging
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

logger = logging.getLogger("printflow.portal")

CACHE_SECONDS = 60
TIMEOUT_SECONDS = 10
_SCRIPT = (
    "$ErrorActionPreference='Stop';"
    "$a=(Get-NetIPAddress -IPAddress '{ip}' -AddressFamily IPv4 | Select-Object -First 1).InterfaceAlias;"
    "$p=Get-NetConnectionProfile -InterfaceAlias $a | Select-Object -First 1;"
    "[Console]::Out.Write([string]$p.NetworkCategory + '|' + [string]$p.Name)"
)


@dataclass(frozen=True)
class NetworkProfile:
    category: str  # "Public", "Private" or "DomainAuthenticated"
    name: str  # the network's name in Windows, e.g. the Wi-Fi's name

    @property
    def is_public(self) -> bool:
        return self.category.lower() == "public"


_cache: dict[str, tuple[float, NetworkProfile | None]] = {}
_lock = threading.Lock()


def _ask_windows(ip: str) -> NetworkProfile | None:
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT.format(ip=ip)],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.info("Could not read the Wi-Fi's network type from Windows")
        return None
    category, _, name = result.stdout.strip().partition("|")
    if result.returncode != 0 or category not in ("Public", "Private", "DomainAuthenticated"):
        return None
    return NetworkProfile(category=category, name=name.strip()[:100])


def profile_for(host: str | None) -> NetworkProfile | None:
    """The Windows network type of the network that has ``host``, or None
    (not Windows, unknown, or the address is not a private IPv4 address)."""
    if host is None or sys.platform != "win32":
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if address.version != 4 or not address.is_private or address.is_loopback:
        return None
    ip = str(address)
    with _lock:
        cached = _cache.get(ip)
        if cached is not None and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
    found = _ask_windows(ip)
    with _lock:
        _cache[ip] = (time.monotonic(), found)
    return found
