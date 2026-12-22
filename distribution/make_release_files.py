"""Prepare the files to upload for a PrintFlow release (run after `npm run tauri build`).

    .venv\\Scripts\\python.exe distribution\\make_release_files.py

Writes release-upload\\<version>\\ (git-ignored) with:

- PrintFlow_<version>_x64-setup.exe   the installer (signed for the updater)
- PrintFlow-Setup.exe                 the same file under a fixed name, so the
                                      download page's button always gets the
                                      newest one
- latest.json                         what installed PrintFlow reads to find an
                                      update (version, notes, signature, address)
- SHA256.txt                          the installer's fingerprint for the page
- index.html                          the download page with this version and
                                      fingerprint filled in

Nothing is uploaded: you upload these yourself (see distribution/README.md).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OWNER, REPO = "josephamuasi001", "printflow-releases"
NOTES_FILE = ROOT / "distribution" / "update-notes.txt"


def main() -> int:
    config = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    version = config["version"]
    bundle = ROOT / "src-tauri" / "target" / "release" / "bundle" / "nsis"
    installer = bundle / f"PrintFlow_{version}_x64-setup.exe"
    signature = Path(f"{installer}.sig")
    if not installer.is_file():
        print(f"Not found: {installer}. Run `npm run build:backend` and `npm run tauri build` first.")
        return 1
    if not signature.is_file():
        print(f"Not found: {signature}. Set TAURI_SIGNING_PRIVATE_KEY (and its password) before `npm run tauri build`.")
        return 1

    out = ROOT / "release-upload" / version
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copyfile(installer, out / installer.name)
    shutil.copyfile(installer, out / "PrintFlow-Setup.exe")

    digest = hashlib.sha256((out / installer.name).read_bytes()).hexdigest().upper()
    (out / "SHA256.txt").write_text(f"{digest}  {installer.name}\n", encoding="utf-8")

    notes = NOTES_FILE.read_text(encoding="utf-8").strip() if NOTES_FILE.is_file() else f"PrintFlow {version}"
    latest = {
        "version": version,
        "notes": notes,
        "pub_date": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "platforms": {
            "windows-x86_64": {
                "signature": signature.read_text(encoding="utf-8").strip(),
                "url": f"https://github.com/{OWNER}/{REPO}/releases/download/v{version}/{installer.name}",
            }
        },
    }
    (out / "latest.json").write_text(json.dumps(latest, indent=2) + "\n", encoding="utf-8")

    page = (ROOT / "distribution" / "index.html").read_text(encoding="utf-8")
    page = page.replace("{{VERSION}}", version).replace("{{SHA256}}", digest)
    (out / "index.html").write_text(page, encoding="utf-8")

    print(f"Ready to upload: {out}")
    for item in sorted(out.iterdir()):
        print(f"  {item.name}  ({item.stat().st_size:,} bytes)")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
