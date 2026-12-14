"""Helpers for database tests: throwaway copies of the migration scripts with
extra test-only revisions (e.g. one that fails on purpose).

The real backend/migrations folder is never modified by tests.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from alembic.script import ScriptDirectory

from backend.app.db.migrations import MIGRATIONS_DIR, alembic_config

# The newest real revision. Test-only revisions build on top of it, so these
# helpers keep working as real migrations are added.
HEAD = ScriptDirectory.from_config(alembic_config()).get_current_head()
assert HEAD is not None
TEST_REVISION = "t001"


def migrations_copy(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    """Copy the real migrations to tmp_path and add extra revision files.

    ``extra`` maps file name -> Python source of a revision module.
    """
    target = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, target, ignore=shutil.ignore_patterns("__pycache__"))
    for name, source in (extra or {}).items():
        (target / "versions" / name).write_text(source, encoding="utf-8")
    return target


def revision_source(revision: str, down_revision: str, upgrade_body: str, downgrade_body: str = "pass") -> str:
    def indent(body: str) -> str:
        return "\n".join("    " + line for line in body.strip().splitlines())

    return (
        "from alembic import op\n"
        "import sqlalchemy as sa\n"
        f"revision = {revision!r}\n"
        f"down_revision = {down_revision!r}\n"
        "branch_labels = None\n"
        "depends_on = None\n\n"
        f"def upgrade():\n{indent(upgrade_body)}\n\n"
        f"def downgrade():\n{indent(downgrade_body)}\n"
    )


HARMLESS_0002 = revision_source(
    TEST_REVISION,
    HEAD,
    "op.create_table('test_notes', sa.Column('id', sa.Integer, primary_key=True))",
    "op.drop_table('test_notes')",
)

FAILING_0002 = revision_source(
    TEST_REVISION,
    HEAD,
    "op.create_table('half_done', sa.Column('id', sa.Integer, primary_key=True))\n"
    "op.execute(\"INSERT INTO half_done (id) VALUES (1)\")\n"
    "raise RuntimeError('simulated migration failure')",
)

ORPHAN_FK_0002 = revision_source(
    TEST_REVISION,
    HEAD,
    "op.create_table('owner', sa.Column('id', sa.Integer, primary_key=True))\n"
    "op.create_table('pet', sa.Column('id', sa.Integer, primary_key=True),\n"
    "                sa.Column('owner_id', sa.Integer, sa.ForeignKey('owner.id'), nullable=False))\n"
    "op.execute('INSERT INTO pet (id, owner_id) VALUES (1, 999)')  # owner 999 does not exist",
)


def raw_query(database_path: Path, sql: str) -> list[tuple[object, ...]]:
    """Read the file directly, read-only, bypassing the app."""
    connection = sqlite3.connect(f"file:{database_path.as_posix()}?mode=ro", uri=True)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def table_names(database_path: Path) -> set[str]:
    return {row[0] for row in raw_query(database_path, "SELECT name FROM sqlite_master WHERE type='table'")}


def revision_of(database_path: Path) -> str | None:
    if "alembic_version" not in table_names(database_path):
        return None
    rows = raw_query(database_path, "SELECT version_num FROM alembic_version")
    return str(rows[0][0]) if rows else None
