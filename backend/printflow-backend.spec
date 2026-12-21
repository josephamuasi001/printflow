# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

project_root = Path(SPECPATH).parent
# Every non-Python file the backend reads at run time must be listed here,
# at the same relative path, or the installed app cannot find it:
# - migrations: the database schema;
# - portal/static: the customer's upload and tracking pages;
# - auth/wordlists: the common-password list checked when passwords are set.
# backend/tests/test_packaging.py fails if a new data folder is not listed.
datas = [
    (str(project_root / "backend" / "migrations"), "backend/migrations"),
    (str(project_root / "backend" / "app" / "portal" / "static"), "backend/app/portal/static"),
    (str(project_root / "backend" / "app" / "auth" / "wordlists"), "backend/app/auth/wordlists"),
]
binaries = []
hiddenimports = []

for package in ("segno", "uvicorn"):
    package_datas, package_binaries, package_hiddenimports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports

a = Analysis(
    [str(project_root / "backend" / "app" / "__main__.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="printflow-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
)
