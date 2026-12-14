"""Local Owner/Admin recovery: ``python -m backend.app.tools.recover_owner``.

For when the owner has lost both their password and the recovery code.

Who can use it: whoever can read and write PrintFlow's data folder,
%LOCALAPPDATA%\\com.printflow.app, i.e. someone signed in to the Windows
account PrintFlow runs under (or a Windows administrator). Windows file
permissions are the protection here: that access already means full control
of the database file, so this tool grants nothing new. It just does the
recovery safely (hashing, session revocation, audit entry) instead of
someone editing the database by hand.

What it does, after confirmation:
- sets a new password on an Owner/Admin account (typed twice, never shown);
- unlocks it and reactivates it if it was deactivated;
- ends all of that account's sessions;
- optionally (--new-recovery-code) replaces the recovery code and prints the
  new one ONCE;
- writes an ``auth.owner_recovered`` audit entry (method "local_command").

It refuses to run unless the database is already at this version's schema
(start PrintFlow once first), and it never migrates or restores anything.
It can run while PrintFlow is open.

Packaging note: the installed app (Phase 11) has no Python; this tool must
then be exposed through the packaged backend executable.

Exit codes: 0 done, 1 cancelled or invalid input, 2 database problem.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from sqlalchemy import select

from backend.app.auth.roles import Role
from backend.app.core.config import Settings
from backend.app.db.migrations import SchemaState, inspect_schema
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.services import auth as auth_service

EXIT_OK = 0
EXIT_CANCELLED = 1
EXIT_DATABASE = 2
MAX_PASSWORD_TRIES = 3


def _say(text: str = "") -> None:
    print(text, flush=True)


def _database_path(data_dir: str | None) -> Path:
    settings = Settings.from_env() if data_dir is None else Settings(data_dir=Path(data_dir))
    return settings.database_path


def _open_database(path: Path) -> Database | None:
    if not path.is_file():
        _say(f"No PrintFlow database found at {path}.")
        return None
    database = Database(path)
    try:
        with database.engine.connect() as connection:
            rows = [row[0] for row in connection.exec_driver_sql("PRAGMA quick_check")]
        if rows != ["ok"]:
            _say("The database failed its integrity check. Do not continue; see docs/phase-3-database.md.")
            database.engine.dispose()
            return None
        status = inspect_schema(database.engine)
        if status.state is not SchemaState.CURRENT:
            _say(
                f"The database is not ready for this version of PrintFlow ({status.state.value}). "
                "Start PrintFlow once so it can prepare the database, then run this again."
            )
            database.engine.dispose()
            return None
    except Exception as error:  # report, never crash with a traceback full of paths
        _say(f"The database could not be opened: {type(error).__name__}")
        database.engine.dispose()
        return None
    return database


def _admins(database: Database) -> list[Employee]:
    with database.read() as session:
        return list(
            session.scalars(select(Employee).where(Employee.role == Role.ADMIN.value).order_by(Employee.username))
        )


def _ask_password(username: str) -> str | None:
    for _ in range(MAX_PASSWORD_TRIES):
        first = getpass.getpass(f"New password for {username} (not shown): ")
        second = getpass.getpass("Type it again: ")
        if first != second:
            _say("The two passwords did not match.")
            continue
        if not first:
            _say("The password cannot be empty.")
            continue
        return first
    return None


def main(argv: list[str] | None = None) -> int:
    try:
        return _run(argv)
    except (KeyboardInterrupt, EOFError):
        _say()
        _say("Cancelled. Nothing was changed.")
        return EXIT_CANCELLED


def _run(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.app.tools.recover_owner", description=__doc__.split("\n\n")[1])
    parser.add_argument("--data-dir", help="PrintFlow data folder (default: %%LOCALAPPDATA%%\\com.printflow.app)")
    parser.add_argument("--username", help="the Owner/Admin account to recover")
    parser.add_argument(
        "--new-recovery-code", action="store_true", help="also replace the recovery code and show the new one once"
    )
    args = parser.parse_args(argv)

    database = _open_database(_database_path(args.data_dir))
    if database is None:
        return EXIT_DATABASE
    try:
        admins = _admins(database)
        if not admins:
            _say("This database has no Owner/Admin account. Start PrintFlow to run first-time setup instead.")
            return EXIT_CANCELLED
        _say("Owner/Admin accounts:")
        for admin in admins:
            state = "deactivated" if admin.is_archived else "active"
            _say(f"  {admin.username:<32} {admin.full_name} ({state})")

        username = (args.username or input("Username to recover: ")).strip().lower()
        if username not in {admin.username for admin in admins}:
            _say("No Owner/Admin account has that username.")
            return EXIT_CANCELLED

        password = _ask_password(username)
        if password is None:
            _say("Cancelled.")
            return EXIT_CANCELLED

        _say()
        _say(f"This will set a new password for '{username}', unlock and reactivate it,")
        _say("and sign it out everywhere" + (", and replace the recovery code." if args.new_recovery_code else "."))
        if input("Type YES to continue: ").strip() != "YES":
            _say("Cancelled. Nothing was changed.")
            return EXIT_CANCELLED

        try:
            code = auth_service.recover_locally(
                database, username=username, new_password=password, issue_new_code=args.new_recovery_code
            )
        except auth_service.PasswordRejectedError as error:
            _say("That password was not accepted. Nothing was changed:")
            for problem in error.problems:
                _say(f"  - {problem.message}")
            return EXIT_CANCELLED
        except auth_service.NotAnAdminError as error:
            _say(str(error))
            return EXIT_CANCELLED

        _say(f"Done. '{username}' can now sign in with the new password.")
        if code is not None:
            _say()
            _say("NEW RECOVERY CODE (shown only now; the old one no longer works):")
            _say(f"    {code}")
            _say("Write it down and keep it somewhere safe, away from the PC.")
        return EXIT_OK
    finally:
        database.close()


if __name__ == "__main__":
    sys.exit(main())
