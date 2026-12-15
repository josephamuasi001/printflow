# PrintFlow – Phase 0 Environment Verification Report

**Date:** 2026-12-14
**Machine:** Windows 11 Pro 10.0.26300 (x64)
**Result:** ✅ **GO**: continue with Python 3.14

---

## 1. Toolchain

| Tool | Version | Status |
|---|---|---|
| Python (system, via `py -3.14`) | 3.14.7 (MSC v.1944, 64-bit) | ✅ |
| pip (in venv) | 26.3.1 | ✅ |
| SQLite (bundled with Python) | 3.50.4 | ✅ |
| Rust toolchain | stable-x86_64-pc-windows-msvc | ✅ |
| rustc / cargo | 1.100.1 / 1.100.1 | ✅ |
| MSVC Build Tools | Visual Studio Community 2026 (18.13), VC x86/x64 tools | ✅ |
| Git | repo on `main`, no commits yet | ✅ |

## 2. Core Python dependencies

All of these were installed with `--only-binary :all:`. That means every package came as a pre-built wheel and **nothing had to be compiled from source** on Python 3.14.

| Package | Version | Wheel type |
|---|---|---|
| fastapi | 0.168.0 | pure Python |
| uvicorn | 0.56.0 | pure Python |
| sqlalchemy | 2.1.10 | cp314 win_amd64 |
| pymupdf | 2.2 | cp311-abi3 win_amd64 |
| pyinstaller | 6.22.3 | win_amd64 |
| pydantic / pydantic-core | 2.14.4 / 2.50.5 | cp314 win_amd64 |
| starlette | 1.10.0 | pure Python |

The full pinned list, including indirect dependencies, is in `requirements.txt` (33 packages). `pip check` reported no broken requirements.

## 3. Verification tests

| # | Acceptance criterion | Test performed | Result |
|---|---|---|---|
| 1 | Python can create/activate the venv | `py -3.14 -m venv .venv`; the venv interpreter reports 3.14.7, with `sys.prefix` = `.venv`; `.venv\Scripts\Activate.ps1` puts the venv's `python` first on PATH (CurrentUser execution policy: RemoteSigned) | ✅ PASS |
| 2 | Imports work | Imported fastapi, uvicorn, sqlalchemy, pymupdf, PyInstaller, pydantic, pydantic_core, starlette | ✅ PASS |
| 3 | Compilation works | `compileall` over the test scripts and each dependency's package folder: all exited 0 | ✅ PASS |
| 4 | SQLAlchemy works | Created a table in in-memory SQLite, then inserted and read back a row | ✅ PASS |
| 5 | FastAPI starts a local test server | Uvicorn on `127.0.0.1:8765`: `GET /health` returned `{"status":"ok"}` and `GET /docs` returned 200; the server was then stopped and the port confirmed closed | ✅ PASS |
| 6 | PyMuPDF can create and open a PDF | Created a 1-page A4 PDF with text, saved it, reopened it and extracted the exact text back | ✅ PASS |
| 7 | PyInstaller builds a Windows exe | `--onefile` build of a hello script produced `hello.exe` (9.9 MB), which ran and printed `python 3.14, frozen=True` | ✅ PASS |
| 8 | Rust compiles an MSVC-targeted project | `cargo build --target x86_64-pc-windows-msvc` succeeded; the exe ran and printed "Hello, world!"; the PE header shows MSVC linker 14.52 | ✅ PASS |
| 9 | Git ignores the venv and build output | `git status` shows only `.gitignore`, `requirements.txt`, `docs/`; `git check-ignore` confirmed `.venv/`, `__pycache__/`, `dist/`, `src-tauri/target/`, `data/`, `.env` | ✅ PASS |

All test scripts and build output were kept **outside the repository** (in a temporary scratch folder), so nothing from testing was added to the project.

## 4. Issues and observations (none blocking)

1. **PyMuPDF 2.2 brings in large extra dependencies.** Installing `pymupdf` also installs `pymupdf4llm`, `pymupdf-layout`, `onnxruntime` (~52 MB), `numpy` (~31 MB), `networkx` (~16 MB) and others. The whole venv is about 295 MB. PrintFlow probably needs only basic PDF reading (page counts, page sizes). These extras could make the bundled sidecar `.exe` much larger.
   *Recommendation:* during the packaging phase, check whether they can be excluded (e.g. PyInstaller `--exclude-module`) or whether a lighter PyMuPDF install is available. Decide **before** packaging, not now.
2. **The `fitz` import name is deprecated.** `import fitz` prints a `FutureWarning`. Application code should use `import pymupdf`.
3. **The venv `python.exe` is a launcher.** On Windows it starts the real interpreter as a child process, so the process ID you launch is not the server's process ID. This matters later when Tauri starts and stops the FastAPI sidecar: the stop logic must end the whole process tree.
4. **`link.exe` is not on the normal PATH.** This is expected. Rust finds the MSVC linker by itself, so no Developer Command Prompt is needed.

## 5. Go / No-Go

**GO.** Every acceptance criterion passed on Python 3.14.7. All core dependencies ship native Python 3.14 (or ABI-stable) Windows wheels, so there is no need to fall back to an older Python.

## 6. Recreating this environment

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install --no-deps -r requirements.txt
```

*Updated in Phase 7 M1:* `--no-deps` is needed because PyMuPDF's unused extras
(observation 1 in section 4) were removed from `requirements.txt`; see
`docs/phase-7-documents.md`.
