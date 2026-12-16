# PrintFlow – Phase 4: Authentication, Roles and Dashboard

**Status:** Milestones 1–4 implemented (2026-12-14), awaiting review.

Phase 4 adds employee accounts, sign-in, roles and permissions, a permanent
audit log, owner recovery, and the signed-in dashboard. All security
decisions are made by the FastAPI backend. React only shows screens.

| Milestone | Content |
|---|---|
| M1 | Authentication backend: employees, sessions, audit log, password hashing, owner setup, sign-in |
| M2 | Change own password, employee management API, last-admin safeguard, owner recovery (code and local command) |
| M3 | React sign-in screens: first-run setup, sign-in, forced password change, recovery, inactivity lock |
| M4 | Dashboard with a role-filtered sidebar, Employees and My account screens, placeholders for later phases |

---

## 1. Roles and permissions

There are three roles. Which role has which permission is defined in **one
place only**: `ROLE_PERMISSIONS` in `backend/app/auth/roles.py`. Nothing else
in the backend checks role names.

| Permission | Owner/Admin | Cashier/Front desk | Operator |
|---|:-:|:-:|:-:|
| `employees.manage` | ✔ | | |
| `settings.manage` | ✔ | | |
| `pricing.manage` | ✔ | | |
| `reports.view` | ✔ | | |
| `backups.manage` | ✔ | | |
| `audit.view` | ✔ | | |
| `customers.view`, `customers.manage` | ✔ | ✔ | |
| `orders.manage` | ✔ | ✔ | |
| `orders.view_all`, `orders.cancel` *(Phase 5)* | ✔ | ✔ | |
| `payments.record`, `receipts.issue` | ✔ | ✔ | |
| `pricing.view` *(Phase 6)* | ✔ | ✔ | |
| `orders.adjust` *(Phase 6)* | ✔ | ✔ | |
| `orders.adjust_unlimited` *(Phase 6)* | ✔ | | |
| `orders.view` | ✔ | ✔ | ✔ |
| `orders.update_status` *(Phase 5)* | ✔ | ✔ | ✔ |
| `documents.view` *(Phase 7)* | ✔ | ✔ | ✔ |
| `documents.manage` | ✔ | | ✔ |
| `portal.review` *(Phase 7 M3)* | ✔ | ✔ | |
| `portal.manage` *(Phase 7 M3)* | ✔ | | |
| `print_queue.manage`, `printing.run` | ✔ | | ✔ |

Permissions for later phases are declared now so the whole map can be
reviewed at once. Phase 5 added `orders.view_all`, `orders.update_status` and
`orders.cancel`; what they allow is explained in
[phase-5-customers-orders.md](phase-5-customers-orders.md). Operators see open
orders only, and customer names without phone numbers. Phase 6 added
`pricing.view`: see the service catalogue and the current published prices,
calculate prices and see the cashier discount limit. Changing services,
prices and pricing settings stays `pricing.manage` (Owner/Admin only).
Phase 6 Milestone 2 added `orders.adjust` (discounts on orders: percentages
only, up to the cashier limit, 10 % by default) and `orders.adjust_unlimited`
(Owner/Admin: any amount, fixed amounts and surcharges). Anything above a
cashier's limit is done by an Owner/Admin signed in on their own account;
there is no "approve with the admin password on the cashier's screen"
(decision 13, Phase 6 M4), so admin passwords are only ever typed on the
sign-in screen. Operators see no prices on orders.

**A role change applies immediately.** Permissions are read from the
database on every request, so a demoted employee loses access on their very
next action, without signing in again.

## 2. How a request is checked

Every request passes two independent checks:

1. **The per-launch API token** (Phase 2): proves the request comes from
   this PrintFlow window. It is checked for every route except `/health`.
2. **The employee session** (`X-PrintFlow-Session` header): proves who is
   signed in.

Every API route declares its access rule explicitly: `public()`,
`authenticated()`, or `require(Permission.X)`. A test
(`test_auth_permissions.py`) walks all routes and fails if a route has no rule
or a rule different from this table:

| Route | Access |
|---|---|
| `GET /health`, `GET /api/v1/health` | public |
| `GET /api/v1/auth/setup-status` | public |
| `POST /api/v1/auth/setup` | public, refused (409) once an account exists |
| `POST /api/v1/auth/login` | public |
| `POST /api/v1/auth/recover` | public (needs the recovery code) |
| `POST /api/v1/auth/logout` | signed in (allowed while a password change is pending) |
| `GET /api/v1/auth/me` | signed in (allowed while a password change is pending) |
| `POST /api/v1/auth/session/heartbeat` | signed in (allowed while a password change is pending) |
| `POST /api/v1/auth/password` | signed in (allowed while a password change is pending) |
| `GET/POST /api/v1/employees`, `PATCH /api/v1/employees/{id}` | `employees.manage` |
| `POST /api/v1/employees/{id}/reset-password`, `/deactivate`, `/reactivate`, `/unlock` | `employees.manage` |
| Customer and order routes (Phase 5) | see [phase-5-customers-orders.md](phase-5-customers-orders.md), section 4 |

"Public" means no employee session is needed; the API token is still
required (except for `/health`).

While an employee must change a temporary password, every other route
answers `403 password_change_required`.

## 3. Sessions

| Rule | Value |
|---|---|
| Idle limit | 15 minutes without a request |
| Absolute limit | 12 hours after sign-in, never extended |
| Token | 64 random hex characters, kept by the app in memory only |
| Stored in the database | only the SHA-256 of the token |

- **Order of checks:** the idle limit is checked *before* the session's
  `last_seen_at` is refreshed, so an expired session cannot be revived by a
  late request.
- **Sessions end immediately** on sign-out, password change (the employee's
  *other* sessions), password reset by an admin, deactivation and owner
  recovery. The reason is stored on the session row.
- **Closing or reloading the window signs the employee out**, because the
  token exists only in the window's memory. It is never written to
  localStorage, sessionStorage or cookies.

### Inactivity lock in the app

- While someone is using the screen (mouse, keyboard, scroll, touch), the app
  sends a heartbeat at most every 30 seconds, so a long form without API
  calls does not time out.
- A warning appears in the last minute, with a "Stay signed in" button.
- The app locks at the **earlier** of its own 15-minute timer and the
  backend's idle deadline. It may lock up to about 90 seconds early, never
  late.
- After a lock, the sign-in screen shows the reason and the username.

## 4. Sign-in failures and lockout

- **5 consecutive wrong passwords lock the account for 15 minutes.** The
  counter resets when the lock starts and after a successful sign-in.
- **Responses never reveal whether a username exists.** Unknown username,
  wrong password, locked account and deactivated account all return the same
  "Incorrect username or password." message, and all of them run one full
  password-hash computation, so they also take the same time.
- An admin can unlock an account early from the Employees screen.

## 5. Passwords

| Rule | Value |
|---|---|
| Length | 10–128 characters |
| Rejected | common passwords; repeated or sequential characters; the words "password" or "printflow"; the username, or any part of the full name with 4 or more letters |
| Rotation | none forced |

**Common-password list:** `backend/app/auth/wordlists/common-passwords.txt`
holds 9,126 entries. They come from SecLists
`100k-most-used-passwords-NCSC.txt`, pinned commit
`e013ffa2901c3695bcea229802468c733c836a69`, filtered to 10 or more
characters. Its source, checksums and licence are recorded in the folder's
`README.md`. The list is bundled with the app; nothing is downloaded.

### Hashing (scrypt)

- Parameters: N = 2¹⁷, r = 8, p = 1, with an explicit memory limit of about
  144 MiB. That is the 128 MiB scrypt needs plus a margin.
- **At most 2 hash computations run at the same time.** Further requests
  wait up to 10 seconds, then get `503 busy`. Memory use therefore stays
  bounded even when many sign-ins arrive together.
- Hashing never runs on the server's event loop, so other requests stay
  responsive.
- The hash format records its parameters (`scrypt$17$8$1$…`). Older,
  cheaper hashes are upgraded automatically at the next successful sign-in.

## 6. First-run setup and owner recovery

**First run:** while no employee exists, PrintFlow shows "Set up PrintFlow"
and creates the first Owner/Admin. The **recovery code** (format
`XXXXX-XXXXX-XXXXX-XXXXX`) is shown **once**. The app requires the person to
confirm they wrote it down. There is deliberately no copy button, because the
Windows clipboard is shared with every other program.

**Forgotten owner password, with the recovery code:** on the sign-in screen,
choose "Owner forgot the password? Use the recovery code". The old code stops
working, a new code is shown once, all the owner's sessions end, and any lock
or deactivation is cleared.

**Forgotten password and lost code: the local command.** Run it on the shop
PC, from the PrintFlow folder, as the Windows user PrintFlow runs under:

```powershell
.venv\Scripts\python.exe -m backend.app.tools.recover_owner
# options: --username NAME   --new-recovery-code   --data-dir PATH
```

- It asks for the new password twice (never shown) and for `YES` to confirm.
- Exit codes: 0 done, 1 cancelled or invalid input, 2 database problem.
- It refuses to run unless the database is at the current schema and passes
  `quick_check`.

**Who can use it:** anyone who can read and write
`%LOCALAPPDATA%\com.printflow.app`. That access already means full control
of the database file, so the command grants nothing new. It only makes the
recovery safe, with proper hashing, session revocation and an audit entry.
Protect the Windows account with its own password.

The Windows package includes the backend executable. Run
`printflow-backend.exe --recover-owner` from the app's resource folder to use
this command without installing Python.

## 7. Employee management (Owner/Admin)

The **Employees** screen uses the M2 API. Each change runs in one database
transaction that:

- re-checks the acting admin (another admin may have demoted them a moment
  earlier);
- applies the change;
- ends sessions where needed;
- writes the audit entry.

| Action | What happens |
|---|---|
| Add employee | The admin chooses a temporary password and gives it in person. The employee must choose their own at first sign-in. Usernames cannot be changed later. |
| Edit name and role | A role change applies to the employee's next request. |
| Reset password | Sets a new temporary password, ends all the employee's sessions, clears any lock, and forces a password change. |
| Deactivate | Ends all sessions at once; the employee cannot sign in. Records are kept (nothing is ever deleted). Requires confirmation in the app. |
| Reactivate | The employee can sign in again with their existing password. Reset it if it may be known to others. |
| Unlock | Clears a lockout early. |

**Safeguards (enforced by the backend):**

- **At least one active Owner/Admin always remains.** Demoting or
  deactivating the last one is refused (`409 last_admin`). The count happens
  inside the write transaction, so two admins demoting each other at the
  same moment cannot both succeed.
- An admin cannot deactivate their own account, and resets their own
  password through **My account** (with the current password), not through
  the reset action.
- If an admin removes their own admin role, the app warns first. After
  saving, the sidebar immediately loses the administration sections.

## 8. Audit log

`audit_log` records security-relevant actions **permanently** (business
decision: kept forever). Each entry is written in the **same transaction** as
the action it describes, so there is never an action without its entry, or
the reverse.

**Actions recorded:**

- `auth.setup_owner`
- `auth.login` (success or failure)
- `auth.account_locked`
- `auth.logout`
- `auth.session_ended`
- `auth.password_change`
- `auth.permission_denied`
- `auth.owner_recovered` (method `recovery_code` or `local_command`)
- `employee.created`, `employee.updated`, `employee.password_reset`,
  `employee.deactivated`, `employee.reactivated`, `employee.unlocked`

**Never recorded:** passwords, password hashes, session tokens, recovery
codes, or the username someone *typed* at a failed sign-in. The audit service
rejects detail keys that could hold such values.

### Append-only protection and its limits

Two SQLite triggers, `trg_audit_log_no_update` and `trg_audit_log_no_delete`,
reject any `UPDATE` or `DELETE` on `audit_log`. PrintFlow refuses to start if
they are missing.

> **This is not absolute protection.** The triggers stop PrintFlow itself,
> and anyone using ordinary SQL, from changing the log. Someone with direct
> access to the database file can still:
> - drop the triggers and edit rows;
> - replace the whole file with an older copy or a backup;
> - edit the file's bytes directly.
>
> Protecting against that requires controlling access to the PC and to the
> Windows account (Windows file permissions on
> `%LOCALAPPDATA%\com.printflow.app`), and keeping offline backup copies.

The **Audit log** section provides Owner/Admin-only, paginated history with
action, outcome, and UTC date filters. A local restore from the startup
recovery screen is available when the database cannot authenticate staff;
this is protected by access to the Windows account rather than employee
permissions.

## 9. The app (React)

React's job is display only. It never decides whether someone *may* do
something:

- After sign-in, `/auth/me` returns the employee's permission list, and the
  sidebar shows only the sections those permissions allow
  (`src/dashboard/sections.ts`).
- **Hiding a section is a convenience, not the protection.** If a hidden
  section were forced open, its API calls would still be refused with
  `403 forbidden`. The tests check this directly against the backend.
- If any request reports `session_invalid`, the app clears the session and
  returns to sign-in. If it reports `password_change_required`, the app shows
  the password change screen. If the Employees screen gets `forbidden`
  (another admin removed this admin's role), the app reloads the employee's
  permissions and returns to the start page.

**Screens:**

- Sign-in screens: setup, recovery code, sign-in, owner recovery, forced
  password change.
- Signed-in screens: Dashboard (start page), Employees, My account.
- Placeholders for Customers, Orders, Payments & receipts, Documents, Print
  queue, Pricing, Reports, Audit log, Backups and Settings: "This section is
  not built yet." They are replaced phase by phase.

| Role | Sidebar sections |
|---|---|
| Owner/Admin | all of them |
| Cashier/Front desk | Dashboard, Customers, Orders, Payments & receipts, My account |
| Operator | Dashboard, Orders, Documents, Print queue, My account |

**Content Security Policy:** unchanged since Phase 2. There are no inline
styles anywhere, since the CSP blocks them. Icons come from `lucide-react`
1.79.0 (pinned exactly, no dependencies of its own). They are bundled into
the app as plain SVG, never fetched.

The default window size is now 1200×800 (minimum 900×600), to fit the
sidebar.

## 10. Logging

- The log filter redacts anything that looks like a token (64 hex
  characters), a password hash (`scrypt$…`) or a recovery code.
- SQLAlchemy's loggers are pinned to WARNING, so SQL parameters are never
  logged.
- Tests scan the logs and the browser console of complete runs for every
  password and token used, and find none.

## 11. Testing

| What | How |
|---|---|
| Backend (316 tests) | `.venv\Scripts\python.exe -m pytest backend/tests -q` |
| Production-cost hashing only | `-m real_scrypt` (other tests use a cheaper cost through a fixture) |
| Frontend types and build | `npx tsc --noEmit`, `npm run build` |
| End-to-end | Throwaway scripts outside the repository, against a real backend on a scratch data folder: headless Edge with Vite, and with the built app under the production CSP. Results are in each milestone report. |

There is no frontend unit-test framework yet; adding one would be a new
dependency and needs approval.

## 12. Known limitations and later work

- **Audit log protection:** append-only protection is not absolute (section 8).
- **Owner recovery command:** available through the packaged
  `printflow-backend.exe --recover-owner` command; access is controlled by
  Windows account permissions.
- **Password reset by staff:** a forgotten password is reset by an admin.
  There is no self-service reset, by design: offline, single PC.
- **Open business questions** for later phases:
  - Does the front desk upload documents? (Cashiers have no
    `documents.manage`; Phase 7 M1 gave them `documents.view` only. Still
    open.)
  - Which orders count as an operator's "relevant" orders? (Phase 5)
