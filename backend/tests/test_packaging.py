"""The packaged backend (PyInstaller) carries every data file the code reads.

0.2.0 and 0.3.0 shipped without the customer portal's pages and the
common-password list: the installed portal answered 500 and a new
installation could not check passwords. This test lists every non-Python
file under backend/app and fails if its folder is not in the spec's datas.
"""

from __future__ import annotations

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
