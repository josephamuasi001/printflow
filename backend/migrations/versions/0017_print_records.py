"""Every print job records what it was for; reprints are marked (T2).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-24

Owner's decision (anti-theft): free reprints are allowed but always
recorded, who, which file, how many pages and why, and counted apart from
paid work. New columns on print_attempts:

- order_line_id, pages, copies
      set when the attempt is made: the order line the file was printed for,
      the pages per copy of this job (K4: the pages of this part) and the
      copies. NULL on attempts made before 0.7.0.
- reprint_reason
      set when the attempt is made, required by the service when the same
      file (or the same part of it) was already sent to a printer.
- print_kind, line_value_pesewas
      set when the attempt is reported sent to the printer (outcome
      'submitted'): 'order' for the first time the file (or part) went to a
      printer, 'reprint' after that. For 'order', line_value_pesewas is the
      line's price at that moment (NULL when the line had no price yet).
      Reprints are free and have no value. NULL on attempts made before
      0.7.0 and on attempts never sent.

Rules kept by the database:

- trg_print_attempts_record_fixed
      the line, pages, copies and reprint reason never change after the
      attempt is made; the kind and value are written only together with the
      move to 'submitted' and never change afterwards.
- the existing triggers (trg_print_attempts_no_delete, and
      trg_print_attempts_state as 0014 left it, settings fixed included)
      are recreated EXACTLY: rebuilding the table (batch mode, so the new
      foreign key and checks are named like every other) drops a table's
      triggers in SQLite, so their SQL is read from the database first and
      run again afterwards. Startup checks all three exist.

Existing attempts are not rewritten: their new columns stay NULL ("before
0.7.0"). The downgrade refuses once any attempt has a kind; from then on the
way back is a restore from the pre-migration backup.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: Union[str, Sequence[str], None] = "0016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_RECORD_FIXED = """
        CREATE TRIGGER trg_print_attempts_record_fixed
        BEFORE UPDATE ON print_attempts
        WHEN NEW.order_line_id IS NOT OLD.order_line_id
          OR NEW.pages IS NOT OLD.pages
          OR NEW.copies IS NOT OLD.copies
          OR NEW.reprint_reason IS NOT OLD.reprint_reason
          OR ((NEW.print_kind IS NOT OLD.print_kind OR NEW.line_value_pesewas IS NOT OLD.line_value_pesewas)
              AND NOT (OLD.outcome = 'pending' AND NEW.outcome = 'submitted' AND OLD.print_kind IS NULL))
        BEGIN
            SELECT RAISE(ABORT, 'a print record cannot change');
        END
"""


_KEPT = ("trg_print_attempts_no_delete", "trg_print_attempts_state")


def _saved_triggers(names: Sequence[str]) -> list[str]:
    """The exact SQL of these print_attempts triggers, to run again after a rebuild."""
    rows = op.get_bind().execute(
        sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'print_attempts'")
    ).all()
    found = {name: sql for name, sql in rows}
    missing = [name for name in names if name not in found]
    if missing:
        raise RuntimeError(f"print_attempts triggers missing before the rebuild: {missing}")
    for name in names:
        op.execute(f"DROP TRIGGER {name}")
    return [found[name] for name in names]


def upgrade() -> None:
    kept = _saved_triggers(_KEPT)
    with op.batch_alter_table("print_attempts", recreate="always") as batch:
        batch.add_column(sa.Column("order_line_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("pages", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("copies", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("reprint_reason", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("print_kind", sa.String(length=8), nullable=True))
        batch.add_column(sa.Column("line_value_pesewas", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_print_attempts_order_line_id_order_lines"),
            "order_lines",
            ["order_line_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_check_constraint(op.f("ck_print_attempts_pages_positive"), "pages IS NULL OR pages >= 1")
        batch.create_check_constraint(
            op.f("ck_print_attempts_copies_range"), "copies IS NULL OR copies BETWEEN 1 AND 10000"
        )
        batch.create_check_constraint(
            op.f("ck_print_attempts_reprint_reason_length"),
            "reprint_reason IS NULL OR length(trim(reprint_reason)) BETWEEN 3 AND 500",
        )
        batch.create_check_constraint(
            op.f("ck_print_attempts_print_kind_valid"),
            "print_kind IS NULL OR (print_kind IN ('order', 'reprint') AND submitted_at IS NOT NULL)",
        )
        batch.create_check_constraint(
            op.f("ck_print_attempts_value_for_order_prints"),
            "line_value_pesewas IS NULL OR (line_value_pesewas >= 0 AND print_kind = 'order')",
        )
        batch.create_index(op.f("ix_print_attempts_order_line_id"), ["order_line_id"], unique=False)
    for statement in (*kept, _RECORD_FIXED):
        op.execute(statement)


def downgrade() -> None:
    # Developer tool only. Once a print is recorded the way back is a restore
    # from the pre-migration backup, never a downgrade.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT count(*) FROM print_attempts WHERE print_kind IS NOT NULL")).scalar():
        raise RuntimeError("print records exist; refusing to downgrade (restore the pre-migration backup instead)")
    op.execute("DROP TRIGGER IF EXISTS trg_print_attempts_record_fixed")
    kept = _saved_triggers(_KEPT)
    with op.batch_alter_table("print_attempts", recreate="always") as batch:
        batch.drop_index(op.f("ix_print_attempts_order_line_id"))
        for name in (
            "ck_print_attempts_value_for_order_prints",
            "ck_print_attempts_print_kind_valid",
            "ck_print_attempts_reprint_reason_length",
            "ck_print_attempts_copies_range",
            "ck_print_attempts_pages_positive",
        ):
            batch.drop_constraint(op.f(name), type_="check")
        batch.drop_constraint(op.f("fk_print_attempts_order_line_id_order_lines"), type_="foreignkey")
        for column in ("line_value_pesewas", "print_kind", "reprint_reason", "copies", "pages", "order_line_id"):
            batch.drop_column(column)
    for statement in kept:
        op.execute(statement)
