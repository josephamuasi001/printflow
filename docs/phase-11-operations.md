# Phase 11: Windows packaging, audit history, and recovery

Phase 11 packages the React app and Python backend for Windows and adds the
Owner/Admin audit and backup screens. No database migration or business-data
change is required.

## Windows build

The backend is built as a PyInstaller one-file executable from
`backend/printflow-backend.spec`. Tauri's release build runs that step before
the frontend build and includes `printflow-backend.exe` as an application
resource. At runtime, Tauri starts it from the resource directory; Python does
not need to be installed on the shop computer.

From the repository root, with the project virtual environment and pinned
requirements installed:

```powershell
npm run build:backend
npm run tauri build
```

`npm run tauri build` also invokes the backend and frontend builds itself.
Development continues to use `.venv\Scripts\python.exe`.

The backend remains bound to `127.0.0.1`, uses a per-launch token, and stores
the database, documents, logs, and backups under
`%LOCALAPPDATA%\com.printflow.app`, outside the installation directory.

The packaged executable also supports:

- `printflow-backend.exe --check-file ...` for isolated document checking;
- `printflow-backend.exe --recover-owner` for the local Owner/Admin password
  recovery tool;
- an internal `--stage-restore <backup-id>` mode used only by the local
  startup-recovery screen.

## Audit history

Owner/Admin can inspect append-only audit entries in the **Audit log** screen.
The list supports action, outcome, and UTC date filters and is paginated.
Backend authorization requires `audit.view`; the UI is not the security
boundary. Audit details use the existing secret-key protections.

## Backups and restore

- On the first backend start of each UTC day, PrintFlow creates one verified
  daily backup.
- Owner/Admin can create a manual backup and restore a listed local backup.
- Migration backups remain in `backups\pre-migration`; other backup types are
  kept in their own subfolders.
- Backups are retained indefinitely. PrintFlow does not delete old backups
  automatically; monitor disk usage and copy important backups to an external
  drive.
- Each restore verifies the SHA-256 manifest, SQLite integrity, foreign keys,
  migration revision, and recorded table counts before staging.
- A normal restore requires the Owner/Admin backup permission. The local
  startup-recovery screen is available when the database prevents sign-in;
  it cannot authenticate staff, so anyone with access to the Windows account
  can use it.
- Before swapping databases, Tauri stops the backend and moves the current
  database and SQLite sidecar files into a per-restore quarantine folder.
  The restored database is then started by the backend, which records the
  restore completion in the audit history.
- Restoring an older backup can lose records created after its timestamp.
  External-drive copies and verification remain the shop's responsibility.

## Verification still required on the shop PC

The automated checks cover authorization, backup verification and staging,
daily scheduling, restore marker auditing, the packaged backend startup, and
the Tauri database file swap. Before distributing an installer, install and
launch the Windows package on a clean Windows account without Python, create a
manual backup, test a restore using disposable data, and test the startup
recovery screen with a disposable damaged database. Do not test recovery
against the shop's live database.
