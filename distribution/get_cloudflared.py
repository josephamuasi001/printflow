"""Download the pinned cloudflared for bundling (W2), checked by SHA-256.

    .venv\\Scripts\\python.exe -I distribution\\get_cloudflared.py

Puts ``cloudflared.exe`` and its licence in ``backend/vendor/`` (not in git:
see .gitignore). Tauri bundles both next to the backend
(src-tauri/tauri.conf.json "resources"); the backend finds the program there
(backend/app/portal/tunnel.py). Run it once before ``npm run tauri build``
or ``tauri dev``.

cloudflared is Cloudflare's tunnel client, Apache License 2.0
(https://github.com/cloudflare/cloudflared). To update: change VERSION and
both hashes to the new release's published SHA-256 values (GitHub shows
each asset's digest), then run this again and test the tunnel.
"""

from __future__ import annotations

import hashlib
import sys
import tempfile
import urllib.request
from pathlib import Path

VERSION = "2026.12.2"
PROGRAM_URL = f"https://github.com/cloudflare/cloudflared/releases/download/{VERSION}/cloudflared-windows-amd64.exe"
PROGRAM_SHA256 = "6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264"
LICENSE_URL = f"https://raw.githubusercontent.com/cloudflare/cloudflared/{VERSION}/LICENSE"
LICENSE_SHA256 = "58d1e17ffe5109a7ae296caafcadfdbe6a7d176f0bc4ab01e12a689b0499d8bd"

VENDOR = Path(__file__).resolve().parents[1] / "backend" / "vendor"
PROGRAM = VENDOR / "cloudflared.exe"
LICENSE = VENDOR / "cloudflared-LICENSE.txt"
MAX_BYTES = 200 * 1024 * 1024


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fetch(url: str, target: Path, expected: str) -> None:
    if target.is_file() and _sha256(target) == expected:
        print(f"{target.name}: already here, checksum OK")
        return
    VENDOR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=VENDOR, delete=False, suffix=".part") as part:
        temporary = Path(part.name)
        request = urllib.request.Request(url, headers={"User-Agent": "printflow-build"})
        with urllib.request.urlopen(request, timeout=60) as response:
            size = 0
            for chunk in iter(lambda: response.read(1 << 20), b""):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise SystemExit(f"{url}: larger than expected, stopped")
                part.write(chunk)
    actual = _sha256(temporary)
    if actual != expected:
        temporary.unlink()
        raise SystemExit(f"{target.name}: CHECKSUM MISMATCH (got {actual}); nothing was kept")
    temporary.replace(target)
    print(f"{target.name}: downloaded, checksum OK")


def main() -> int:
    _fetch(PROGRAM_URL, PROGRAM, PROGRAM_SHA256)
    _fetch(LICENSE_URL, LICENSE, LICENSE_SHA256)
    return 0


if __name__ == "__main__":
    sys.exit(main())
