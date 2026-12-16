# PrintFlow – Phase 2: Backend Foundation

**Status:** complete (2026-12-14)

Phase 2 makes the desktop app start, talk to, monitor and stop the Python
backend securely. It contains no database or business features. Those start
in Phase 3.

---

## 1. Architecture

```
┌──────────────────────────── PrintFlow.exe (Tauri, Rust) ─────────────────────────────┐
│                                                                                       │
│  WebView2 (React)                     BackendManager (src-tauri/src/backend/)          │
│   │  invoke("get_backend_info") ────►  status: Starting | Ready | Failed | Stopped     │
│   │  event "backend-status"     ◄────  owns: Job Object, child process, token          │
│   │                                       │ stdin: token, then kept open               │
│   │                                       │ stdout: PRINTFLOW_READY {"port":…}         │
│   │                                       ▼                                            │
│   │                              ┌── Windows Job Object (kill on close) ──┐            │
│   │  fetch + Bearer token        │  python.exe (launcher / PyInstaller)   │            │
│   └─────────────────────────────►│    └─ python.exe  FastAPI on          │            │
│        http://127.0.0.1:<port>   │                   127.0.0.1:<port>     │            │
│                                  └────────────────────────────────────────┘            │
└───────────────────────────────────────────────────────────────────────────────────────┘
Data: %APPDATA%\com.printflow.app\  (logs\backend.log, logs\desktop.log)
```

## 2. Startup sequence

1. Tauri resolves the data folder (`%APPDATA%\com.printflow.app`) and opens `logs\desktop.log`.
2. It generates a 32-byte token with `BCryptGenRandom`.
3. It creates a Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`.
4. It starts the backend **suspended**, assigns it to the job, then resumes it.
   Any process the backend starts therefore joins the job too.
5. It writes the token to the backend's stdin.
6. The backend binds `127.0.0.1:0` (Windows picks a free port) with
   `SO_EXCLUSIVEADDRUSE`, starts uvicorn on that already-bound socket, and prints
   `PRINTFLOW_READY {"port": …, "pid": …, "version": …}`.
   Because the socket is held from the moment the port is chosen, no other
   program can take the port in between.
7. Tauri waits up to 30 s for that line, then calls `GET /api/v1/health` with
   the token (retrying for up to 5 s) and requires `200 {"status":"ok"}`.
8. Only then does the status become **Ready**, and an event tells React.
9. React fetches the port and token, makes its own authenticated health call,
   and shows "Backend connected".

Every failure goes to **Failed** with a reason, and the backend's last stderr
lines are written to `desktop.log`. React shows the reason and a **Retry**
button. Nothing retries forever on its own.

## 3. Shutdown guarantees

| Situation | Mechanism |
|---|---|
| Window closed normally | Tauri closes stdin → backend shuts down gracefully → Tauri waits up to 5 s → `TerminateJobObject` removes anything left |
| PrintFlow crashes / "End task" | Windows closes the job handle → kills the whole backend tree |
| Backend dies while the app runs | stdout reaches EOF → status Failed → Retry |
| Backend hangs while shutting down | It forces its own exit after 10 s; the Job kills it after 5 s anyway |

## 4. Security model

**The token protects against casual local access. It does not protect against
malware running as the same Windows user.**

| Threat | Protected? | How |
|---|---|---|
| Another computer on the network | Yes | Binds to 127.0.0.1 only |
| A website in the user's browser calling the local API | Yes | Token required; CORS allows only PrintFlow's origins; strict Host check blocks DNS rebinding |
| Another local program or user calling the API casually | Yes | Token required; it changes every launch and is never written to disk |
| Port hijacking (another program binding the same port) | Yes | `SO_EXCLUSIVEADDRUSE` |
| Script injected into the PrintFlow window (XSS) | Mitigated | Strict CSP (no inline or remote scripts, no `eval`); React escapes output; no remote content |
| Malware running as the same Windows user | **No** | It could read the token from process memory or open the data files directly. Only Windows account security and disk permissions can defend against this. |

**Token handling rules:**
- It is passed over the stdin pipe only: never in arguments, environment
  variables or files.
- It is kept in memory only (Rust state, Python process, React module
  variable). It is never put in `localStorage`.
- It is never logged. Request logs contain only method, path, status and timing.
  A log filter also redacts it, and tests check that it never appears in the
  log files.
- It is compared with a constant-time comparison.

**Why React receives the token:** the alternative is routing every API call
through Rust, which keeps the token out of JavaScript completely. That would
mean duplicating every endpoint in Rust and makes file uploads awkward. With the
strict CSP, the remaining risk is small enough to accept.

## 5. Content Security Policy

Production policy (`src-tauri/tauri.conf.json`):

```
default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:;
font-src 'self'; connect-src 'self' ipc: http://ipc.localhost http://127.0.0.1:*;
object-src 'none'; base-uri 'self'; form-action 'none'; frame-src 'none'
```

- `http://127.0.0.1:*`: the port is chosen at runtime, so a port wildcard is
  needed. It is limited to the loopback IP; `localhost` and other hosts are blocked.
- `ipc: http://ipc.localhost`: Tauri's own command channel on Windows.
- Tauri automatically adds a hash for its own inline script. No `'unsafe-inline'`
  or `'unsafe-eval'` is used.
- **Coding rule:** do not use inline `style={{…}}` attributes in React. The CSP
  blocks them in production. Use CSS classes.

**The CSP is NOT applied during `npm run tauri dev`.** In development the page
comes straight from the Vite dev server, which Tauri does not modify. (A
`devCsp` setting was tried and checked: it had no effect, so it was removed.)
To check the CSP, build with embedded assets:

```powershell
npx tauri build --debug --no-bundle
.\src-tauri\target\debug\printflow.exe
```

This uses the real CSP and `http://tauri.localhost`, while still running the
backend from `.venv`.

## 6. Configuration

| Variable | Set by | Meaning |
|---|---|---|
| `PRINTFLOW_DATA_DIR` | Tauri | Data folder (must be absolute) |
| `PRINTFLOW_ENV` | Tauri | `development` (debug build) or `production` |
| `PRINTFLOW_LOG_LEVEL` | optional, you | `DEBUG`, `INFO` (default), `WARNING`, `ERROR` |

Invalid values stop the backend with exit code 2, and the reason is shown in
`desktop.log`.

Backend exit codes: 0 normal, 1 unexpected error, 2 bad token or configuration,
3 could not bind the socket (uvicorn also uses 3 for an app startup failure).

## 7. Running the backend on its own

```powershell
.\.venv\Scripts\Activate.ps1
python -m backend.app
```

Paste any 64-character lowercase hex string and press Enter. Stop it with
Ctrl+Z then Enter (end of input), or Ctrl+C.

## 8. Known limitations

- A release build bundles `printflow-backend.exe` as a Tauri application
  resource. `npm run tauri build` builds the Python-free Windows package;
  runtime does not require the project virtual environment.
- The Rust process-management code is Windows-only, which matches the Version 1
  scope.
- Interactive API docs (`/docs`) are disabled. They load from a CDN (not
  offline) and would expose the API layout.
