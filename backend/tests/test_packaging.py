"""The packaged backend (PyInstaller) carries every data file the code reads.

0.2.0 and 0.3.0 shipped without the customer portal's pages and the
common-password list: the installed portal answered 500 and a new
installation could not check passwords. This test lists every non-Python
file under backend/app and fails if its folder is not in the spec's datas.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "backend" / "printflow-backend.spec"
APP = ROOT / "backend" / "app"

# Shipped with the code but never read at run time.
NOT_NEEDED = {"README.md"}


def test_every_data_folder_is_bundled() -> None:
    spec = SPEC.read_text(encoding="utf-8")
    folders = {
        path.parent.relative_to(ROOT).as_posix()
        for path in APP.rglob("*")
        if path.is_file()
        and path.suffix not in {".py", ".pyc"}
        and "__pycache__" not in path.parts
        and path.name not in NOT_NEEDED
    }
    assert folders == {"backend/app/portal/static", "backend/app/auth/wordlists"}
    for folder in folders:
        assert f'"{folder}")' in spec, f"{folder} is not in the PyInstaller datas"


def test_cloudflared_is_bundled_next_to_the_backend_with_its_licence() -> None:
    """W2: the tunnel program ships beside printflow-backend.exe, where the
    packaged backend looks for it, with Cloudflare's Apache licence."""
    from backend.app.portal import tunnel

    resources = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))["bundle"]["resources"]
    assert resources["../backend/dist/printflow-backend.exe"] == "printflow-backend.exe"
    assert resources["../backend/vendor/cloudflared.exe"] == tunnel.PROGRAM_NAME  # the same folder
    assert resources["../backend/vendor/cloudflared-LICENSE.txt"] == "licenses/cloudflared-LICENSE.txt"
    script = (ROOT / "distribution" / "get_cloudflared.py").read_text(encoding="utf-8")
    assert re.search(r'^VERSION = "\d{4}\.\d{1,2}\.\d+"$', script, re.M)
    assert len(re.findall(r'^(PROGRAM|LICENSE)_SHA256 = "[0-9a-f]{64}"$', script, re.M)) == 2
    assert "backend/vendor/" in (ROOT / ".gitignore").read_text(encoding="utf-8")
