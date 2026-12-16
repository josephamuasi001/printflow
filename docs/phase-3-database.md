# PrintFlow – Phase 3: Database Architecture

**Status:** complete (2026-12-14)

Phase 3 gives the backend a crash-safe SQLite database, safe automatic
migrations with verified backups, and the conventions every future table will
follow. It creates one table, `app_metadata`. Business tables (customers,
orders and so on) are added in their own phases. Their draft design is in
section 10.

---

## 1. Where data lives

Everything is under `%LOCALAPPDATA%\com.printflow.app\`, which is Tauri's
`app_local_data_dir()`:

```
data\printflow.db           the database (+ -wal / -shm while running)
backups\pre-migration\      verified backups made before migrations (+ .json manifests)
logs\backend.log            Python backend log (rotating, 5 MB × 6)
logs\desktop.log            Tauri shell log
EBWebView\                  WebView2's own cache (managed by Tauri, not PrintFlow)
```

Later phases add `documents\` (Phase 7) and `data\quarantine-<time>\` (used by
the recovery procedure).

**Why Local and not Roaming AppData:** on networked or domain PCs, Windows can
copy the Roaming folder between machines at log-on and log-off. That is wrong
for a live database and for large document files.

Only the backend process opens the database. The frontend never reads SQLite;
it calls the API.

## 2. SQLite connection settings

These are applied to **every** connection and then read back. A connection
that does not report exactly these values is refused
(`DatabaseConfigurationError`).

| Setting | Value | Why |
|---|---|---|
| `journal_mode` | `WAL` | Survives the process being killed (the Job Object kills the backend when PrintFlow crashes); readers don't block the writer |
| `synchronous` | `FULL` | Committed data survives a sudden **power cut**, not just an app crash |
| `foreign_keys` | `ON` | SQLite ignores relationships between tables unless this is on |
| `busy_timeout` | 5000 ms | Wait briefly instead of failing when the database is momentarily busy |

**Transactions.** Python's `sqlite3` driver normally manages transactions
itself and commits before `CREATE TABLE`. That broke atomic migrations in
testing. So the driver's handling is switched off and SQLAlchemy sends `BEGIN`
itself (`backend/app/db/engine.py`).

```python
with database.transaction() as session:   # BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on error
    ...
with database.read() as session:          # read-only; trying to save raises ReadOnlySessionError
    ...
```

- **Write transactions use `BEGIN IMMEDIATE`.** They take the write lock at the
  start, so two requests that each read and then write wait their turn instead
  of failing with "database is locked".
- **Route handlers commit explicitly** inside the handler, never in a FastAPI
  `yield` dependency. A `yield` dependency's cleanup can run after the
  response has been sent, so a failed commit there would tell the user
  "saved" when nothing was saved.

## 3. Data conventions

All of these live in `backend/app/db/` (`types.py`, `mixins.py`, `base.py`,
`clock.py`).

### IDs

UUIDv7 generated in Python (`new_id()` → `uuid.uuid7()`), stored by
SQLAlchemy's `Uuid` type as 32 hex characters. The API shows the standard
`0193b6e2-…` form.

v7 IDs are time-ordered, which keeps the primary-key index efficient. They
are unique across computers, so future multi-PC sync will not need new IDs.
Friendly numbers that staff see (e.g. `ORD-2026-0001`) will be a separate
column, designed in Phase 5.

### Timestamps

| Rule | Detail |
|---|---|
| Column type | `UTCDateTime` |
| Writing | Requires a **timezone-aware** datetime. A naive one raises an error, which catches bugs. Any timezone is converted to UTC |
| Stored as | Fixed-width text, e.g. `2026-12-14 12:30:00.000000`. Text order equals time order, so sorting and date ranges work |
| Read back as | Aware UTC `datetime` |
| Source of "now" | Always `clock.utc_now()`. Tests replace it to control time |
| API format | ISO 8601 with `Z` |
| Display | The frontend converts to local time. Ghana is UTC+0, but nothing relies on that |

`TimestampMixin` provides `created_at` and `updated_at` (both `NOT NULL`):

- `updated_at` is refreshed automatically on every ORM change and every
  `update()` statement.
- **Rule:** never change business tables with raw SQL. A data migration must
  set `updated_at` itself.

### Money

Whole **pesewas** in a `Pesewas` column (an integer: GH₵1.50 is stored as
`150`).

- Only Python `int` is accepted. `float`, `bool`, `Decimal` and strings are
  rejected.
- Converting typed input such as `"1.50"` to `150` will be one explicit
  function using `Decimal`, added in Phase 6 together with its rounding rule.
- Use `CHECK (... >= 0)` wherever negative amounts make no sense.
- API fields carry the unit in their name, e.g. `amount_pesewas`.

### Archiving instead of deleting

`ArchivableMixin` adds `archived_at` (`NULL` = active), with `archive()`,
`unarchive()` and the `active()` query filter.

- Business records are never hard-deleted by the app.
- Foreign keys use `ON DELETE RESTRICT`, so the database refuses to delete
  rows that other rows still point to.
- Queries filter explicitly with `select(X).where(X.active())`. There are no
  hidden automatic filters.
- Uniqueness that should apply only to active rows uses a partial index
  (`… WHERE archived_at IS NULL`).

### Constraint names

`NAMING_CONVENTION` (`base.py`) gives every primary key, foreign key, unique
constraint, check and index a predictable name (`pk_<table>`,
`fk_<table>_<column>_<other table>`, …). Alembic's SQLite table rebuilds need
these names to recreate constraints.

## 4. Startup sequence

`backend/app/db/startup.py`, run by `__main__.py` **before** the port is bound:

| # | Step | Failure |
|---|---|---|
| 1 | Read configuration | exit 2 |
| 2 | Open the database; apply and verify the connection settings | exit 6 |
| 3 | `PRAGMA quick_check` | exit 6 |
| 4 | Compare the database revision with the app's latest. States: **empty**, **current**, **pending**, **newer** (exit 6), **unversioned** (tables but no migration record; exit 6) | exit 6 |
| 5 | If pending on an existing database: verified backup (section 6) | exit 5 |
| 6 | Apply migrations (section 5); create the installation identity if missing; checkpoint | exit 4 |
| 7 | Readiness: latest revision, settings, `SELECT 1`, installation ID valid, protection triggers present | exit 6 |
| 8 | Bind the port, start the API, print `PRINTFLOW_READY` | exit 3 |

Each step is logged with its duration in `backend.log`. Tauri waits up to
**120 s** for the handshake and shows a specific message for each exit code.
`/api/v1/health` reports `"database": "ok"`, or returns **503** if the
database stops answering.

## 5. Migrations

- **Runtime** (`backend/app/db/migrations.py`):
  1. A dedicated connection sets `foreign_keys = OFF` **before** `BEGIN`
     (SQLite ignores it inside a transaction).
  2. `BEGIN IMMEDIATE` starts **one** transaction for all pending migrations,
     and Alembic runs them inside it.
  3. `PRAGMA foreign_key_check` must be clean, and `app_metadata`'s protection
     triggers must still exist.
  4. `COMMIT`; any failure → `ROLLBACK`, leaving the database exactly as
     before.
  5. The connection is thrown away, so a connection with foreign keys off is
     never reused.
- The database is **never** downgraded automatically. A database at an unknown
  (newer) revision is refused, untouched.

### Writing a new migration (developers)

Always work against a scratch database, never the real one:

```powershell
.\.venv\Scripts\Activate.ps1
alembic -c backend/alembic.ini -x db=C:\temp\pf-dev.db upgrade head
# change/add models, import them in backend/app/models/__init__.py, then:
alembic -c backend/alembic.ini -x db=C:\temp\pf-dev.db revision --autogenerate --rev-id 0002 -m "add employees"
# review the generated file in backend/migrations/versions/, then:
alembic -c backend/alembic.ini -x db=C:\temp\pf-dev.db upgrade head
alembic -c backend/alembic.ini -x db=C:\temp\pf-dev.db check
python -m pytest
```

**Migration rules:**
1. Number revisions sequentially (`--rev-id 0002`, `0003`, …).
2. Migrations must not import application models; each migration is a frozen
   snapshot.
3. Raw-SQL data changes must also set `updated_at`.
4. **If a migration rebuilds `app_metadata`** (any batch operation on it),
   recreate both protection triggers in the same migration. SQLite drops a
   table's triggers when the table is rebuilt; otherwise the migration is
   rolled back.
5. `test_models_match_migrations` (`alembic check`) fails if models and
   migrations disagree.

## 6. Backups before migrations

`backend/app/db/backup.py`. A backup is made only when migrations are pending
on an existing database.

1. **Free space:** at least 2 × (database + WAL) + 50 MB must be free,
   otherwise exit 5.
2. **Copy:** SQLite's **online backup API**
   (`sqlite3.Connection.backup`), never a file copy.
   - A plain copy of `printflow.db` misses data still in `printflow.db-wal`.
     In testing, a plain copy had *no tables at all*.
   - Output goes to `printflow-<UTC time>-<from>-to-<to>.db.partial`.
3. **Make it self-contained:** switch the copy to `journal_mode=DELETE`, so it
   is a single file with no `-wal` or `-shm`.
4. **Verify**, opened **read-only**:
   - full `integrity_check`;
   - `foreign_key_check`;
   - revision equals the live database's;
   - every table's row count equals the live database's.
5. **Finish:** rename `.partial` → `.db` (atomic), then write a `.json`
   manifest with:
   - SHA-256 checksum;
   - revisions;
   - row counts;
   - app and SQLite versions.

Any failure deletes the `.partial` file and stops startup with exit 5; no
migration runs. Backups are never deleted automatically. The shop must monitor
disk usage and keep external copies of important backups.

## 7. WAL handling

| Situation | What happens |
|---|---|
| Running | Committed data may sit in `printflow.db-wal`; SQLite checkpoints automatically |
| Normal close | Backend gets end-of-input → `PRAGMA wal_checkpoint(TRUNCATE)` → all connections closed. Only `printflow.db` remains |
| Crash / Job Object kill | `-wal` stays. On the next open SQLite replays committed transactions and discards unfinished ones; step 3 then checks integrity |
| During a migration | An interrupted migration was never committed, so it is rolled back on the next open and simply runs again |
| Backup | Online backup API only, converted to a single file |

**Never:**
- delete or copy a `-wal` file on its own;
- copy `printflow.db` while PrintFlow runs;
- put the database on a network drive.

## 8. Installation identity

`app_metadata` rows `installation_id` (UUIDv7) and `database_created_at` are
written **once**, on first initialisation, with
`INSERT … ON CONFLICT DO NOTHING`.

**Protection:**
- SQLite triggers abort any `UPDATE` or `DELETE` of these rows, even from raw
  SQL or a code bug.
- Readiness (step 7) fails if the triggers are missing.
- A migration that drops them is rolled back.

**Behaviour:**

| Situation | Installation ID |
|---|---|
| Normal restart | Unchanged (read, never regenerated) |
| Migration, including table rebuilds | Unchanged (rows are copied; triggers must be recreated) |
| Restoring this PC's own backup | Unchanged: the backup holds the same ID |
| Moving the database to a replacement PC | The new PC takes over the ID, which is correct for "replaces that PC" |
| Database deleted | A fresh database gets a **new** ID, which is correct: a new installation |
| Two PCs running copies of one database | Not supported in Version 1. Version 2 sync will need a "restore as a separate installation" option that issues a new ID |

## 9. Recovery procedure

Use this when PrintFlow reports that **the database could not be opened
safely** (exit 6), or after deliberate damage to the database.

If the backend is unavailable, the startup screen offers **Restore from local
backup**. This mode verifies a selected backup, preserves the current database
files in quarantine, and restarts the backend. It cannot authenticate an
employee while the database is unavailable; anyone with access to the Windows
account can use local recovery.

If the recovery screen cannot run, use the manual steps below.

A failed **migration** (exit 4) does **not** need this: it was rolled back and
the database is unchanged. Install a fixed PrintFlow version, or the previous
one, and start again.

1. **Close PrintFlow completely.** Check Task Manager: no `printflow.exe` and no
   PrintFlow `python.exe`.
2. Open `%LOCALAPPDATA%\com.printflow.app\data\`.
3. Create `quarantine-<date-time>\` and **move** `printflow.db`,
   `printflow.db-wal` and `printflow.db-shm` into it.
   - Never delete them: the `-wal` file may hold committed data, and they may
     be needed for later analysis.
4. Choose a backup under `backups\daily\`, `backups\manual\`,
   `backups\pre-migration\`, or `backups\before-restore\`, and open its `.json`
   manifest.
5. Check the backup's checksum matches the manifest:
   ```powershell
   (Get-FileHash .\printflow-....db -Algorithm SHA256).Hash.ToLower()
   ```
6. **Copy** (do not move) the backup to `data\printflow.db`. Keep the original
   in `backups\`.
7. Start PrintFlow.
   - The integrity check runs.
   - If the backup is older than the app, its migrations are re-applied, with
     a new verified backup first.
   - The installation ID is the backup's, which is the same installation.

**Data loss:** anything recorded after the backup was taken is not in the
backup. PrintFlow creates a daily backup on the first start of each UTC day
and provides manual backups and an in-app restore flow. Copy important backups
to an external drive; local backups do not protect against disk loss.

## 10. Draft data model for Version 1 (for review: not created yet)

Each table is created by a migration in its own phase. All tables use UUIDv7
`id`, `created_at` / `updated_at` and, for business records, `archived_at`.
**Items marked ❓ are business questions for you; nothing here is decided.**

```
employees ──< audit_log
    │
    ├──< orders >── customers
    │      │
    │      ├──< order_items >── services ──< price_rules
    │      │        │
    │      │        └──< documents
    │      ├──< print_jobs >── documents
    │      └──< payments
    │             └── receipts
app_metadata   (exists now)
```

| Table | Phase | Purpose | Open questions ❓ |
|---|---|---|---|
| `employees` | 4 | Staff accounts: name, username, password hash, role, active/archived | Which roles exist (e.g. owner/admin, cashier, operator)? What may each role do? |
| `audit_log` | 4+ | Who did what and when: logins, price changes, payments, refunds, archiving | How long must audit entries be kept? |
| `customers` | 5 | Name, phone, optional email/notes; partial-unique phone among active customers | Is a phone number required? Are walk-in customers recorded anonymously? Do customers have accounts/credit? |
| `orders` | 5 | Friendly number, customer, employee, status, totals in pesewas | Order statuses? Numbering format? Can orders be edited after payment? |
| `order_items` | 5–6 | One line per service: quantity, pages, options, **applied unit price and total frozen at time of sale** | Which options matter (paper size, colour, sides, copies, binding)? |
| `services` | 6 | Catalogue: B/W printing, colour, photocopy, scanning, binding, lamination, typing, research… | Full list of services? |
| `price_rules` | 6 | Configurable prices per service/option, quantity breaks, effective dates | Do prices depend on quantity, paper size or customer type? Any discounts? Are taxes (e.g. VAT/levies) charged and shown? Rounding rule? |
| `documents` | 7 | Uploaded file metadata: stored name, original name, size, SHA-256, page count, customer/order link; files on disk in `documents\` | Maximum file size? Allowed types (PDF only, or Word/images)? How long are documents kept? |
| `print_jobs` | 8 | Queue: document, printer, copies, status, attempts, errors | Which printers? One queue or per printer? |
| `payments` | 9 | Amount, method, reference, employee; supports partial payments | Payment methods (cash, mobile money — which networks?, card)? Partial payments / deposits? Refunds — who may approve? |
| `receipts` | 9 | Receipt number and snapshot of what was printed | Receipt numbering format? Printed, PDF, or both? Business details to show? |

Historical accuracy rule (from the master prompt): `order_items` and `payments`
store the **actual prices applied**, so later price changes never alter past
records.

## 11. Testing

```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest
```

| Area | Covered by |
|---|---|
| Connection settings on every connection; transactions; locking; WAL checkpoint | `backend/tests/test_db_engine.py` |
| Conventions (IDs, UTC, pesewas, archiving, naming) | `test_db_conventions.py` |
| Schema states; atomic upgrades; foreign-key and trigger checks; models vs migrations; installation ID protection | `test_db_migrations.py` |
| Backup with data in WAL; single file; manifest; damaged/incomplete backups rejected | `test_db_backup.py` |
| Steps 2–7 and exit codes 4/5/6, with the database file left untouched | `test_db_startup.py` |
| Real process: restart keeps ID and data; junk or newer database → exit 6 with no handshake | `test_startup.py` |

Test-only migrations (failing ones, broken foreign keys, table rebuilds) are
written into **temporary copies** of `backend/migrations`. The real folder is
never modified by tests.
