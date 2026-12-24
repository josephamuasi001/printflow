"""Cash shifts, Mobile Money transaction IDs and printer counter readings (T4).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-24

Owner's decisions (anti-theft):

- payments.transaction_id
      a Mobile Money payment records the transaction ID from the MoMo
      message, and the same ID can never be used twice (per method).
      Optional for bank transfers, never for cash. Payments recorded before
      0.7.0 keep no ID: they are not rewritten.
- cash_shifts, payments.cash_shift_id
      cash is taken in a SHIFT: the person counts the drawer when they start
      (the float) and when they close. Expected = float + the cash they
      took in the shift; the difference (counted - expected) is kept for the
      owner. One open shift per person. A closed shift never changes.
- printer_counter_readings
      optional: the page counter shown by a printer, read by staff, to
      compare with the pages PrintFlow sent to it. Never changed or deleted.

Rules kept by the database (the services check them first, with plain
messages):

- trg_payments_record_needs (new payments only)
      Mobile Money needs its transaction ID; cash needs an open shift of
      the person taking it; other methods take no shift.
- ux_payments_transaction_id (unique, where set)
- trg_cash_shifts_no_delete, trg_cash_shifts_fixed
- trg_printer_counters_no_update, trg_printer_counters_no_delete

payments is NOT rebuilt: other tables' triggers refer to it (a rebuild's
rename would break them) and it has its own. Its two columns are added with
ALTER TABLE, which leaves every row and trigger as it is. cash_shift_id has
no foreign key (SQLite cannot add a named one in place); the insert trigger
checks more than a foreign key would: the shift exists, belongs to the
person taking the cash, and is open.

The downgrade refuses once any shift, MoMo ID or reading exists; from then
on the way back is a restore from the pre-migration backup.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: Union[str, Sequence[str], None] = "0017"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)

_PAYMENT_NEEDS = """
        CREATE TRIGGER trg_payments_record_needs
        BEFORE INSERT ON payments
        WHEN (NEW.method = 'mobile_money' AND NEW.transaction_id IS NULL)
          OR (NEW.method = 'cash' AND (NEW.cash_shift_id IS NULL OR NOT EXISTS (
                SELECT 1 FROM cash_shifts
                WHERE cash_shifts.id = NEW.cash_shift_id
                  AND cash_shifts.employee_id = NEW.employee_id
                  AND cash_shifts.closed_at IS NULL)))
          OR (NEW.method <> 'cash' AND NEW.cash_shift_id IS NOT NULL)
        BEGIN
            SELECT RAISE(ABORT, 'Mobile Money needs its transaction ID and cash needs an open shift of the person taking it');
        END
"""
_SHIFT_NO_DELETE = """
        CREATE TRIGGER trg_cash_shifts_no_delete
        BEFORE DELETE ON cash_shifts
        BEGIN
            SELECT RAISE(ABORT, 'cash shifts are permanent history');
        END
"""
_SHIFT_FIXED = """
        CREATE TRIGGER trg_cash_shifts_fixed
        BEFORE UPDATE ON cash_shifts
        WHEN NEW.id IS NOT OLD.id
          OR NEW.employee_id IS NOT OLD.employee_id
          OR NEW.opened_at IS NOT OLD.opened_at
          OR NEW.opening_float_pesewas IS NOT OLD.opening_float_pesewas
          OR OLD.closed_at IS NOT NULL
          OR NEW.closed_at IS NULL
        BEGIN
            SELECT RAISE(ABORT, 'a cash shift can only be closed, once');
        END
"""
_COUNTER_NO_UPDATE = """
        CREATE TRIGGER trg_printer_counters_no_update
        BEFORE UPDATE ON printer_counter_readings
        BEGIN
            SELECT RAISE(ABORT, 'printer counter readings are immutable');
        END
"""
_COUNTER_NO_DELETE = """
        CREATE TRIGGER trg_printer_counters_no_delete
        BEFORE DELETE ON printer_counter_readings
        BEGIN
            SELECT RAISE(ABORT, 'printer counter readings are permanent history');
        END
"""
_TRIGGERS = (
    "trg_payments_record_needs",
    "trg_cash_shifts_no_delete",
    "trg_cash_shifts_fixed",
    "trg_printer_counters_no_update",
    "trg_printer_counters_no_delete",
)


def upgrade() -> None:
    op.create_table(
        "cash_shifts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("opened_at", TIMESTAMP, nullable=False),
        sa.Column("opening_float_pesewas", sa.Integer(), nullable=False),
        sa.Column("closed_at", TIMESTAMP, nullable=True),
        sa.Column("closed_by_employee_id", sa.Uuid(), nullable=True),
        sa.Column("expected_pesewas", sa.Integer(), nullable=True),
        sa.Column("counted_pesewas", sa.Integer(), nullable=True),
        sa.Column("difference_pesewas", sa.Integer(), nullable=True),
        sa.Column("close_note", sa.String(length=500), nullable=True),
        sa.CheckConstraint(
            "opening_float_pesewas BETWEEN 0 AND 999999999", name=op.f("ck_cash_shifts_float_range")
        ),
        sa.CheckConstraint(
            "(closed_at IS NULL AND closed_by_employee_id IS NULL AND expected_pesewas IS NULL "
            "AND counted_pesewas IS NULL AND difference_pesewas IS NULL AND close_note IS NULL) OR "
            "(closed_at IS NOT NULL AND closed_by_employee_id IS NOT NULL AND expected_pesewas IS NOT NULL "
            "AND counted_pesewas IS NOT NULL AND difference_pesewas IS NOT NULL)",
            name=op.f("ck_cash_shifts_closed_together"),
        ),
        sa.CheckConstraint(
            "counted_pesewas IS NULL OR (counted_pesewas BETWEEN 0 AND 999999999 "
            "AND difference_pesewas = counted_pesewas - expected_pesewas)",
            name=op.f("ck_cash_shifts_difference_adds_up"),
        ),
        sa.CheckConstraint(
            "close_note IS NULL OR length(trim(close_note)) BETWEEN 3 AND 500", name=op.f("ck_cash_shifts_note_length")
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"], ["employees.id"], name=op.f("fk_cash_shifts_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["closed_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_cash_shifts_closed_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cash_shifts")),
    )
    op.create_index(op.f("ix_cash_shifts_employee_id"), "cash_shifts", ["employee_id"])
    op.create_index(op.f("ix_cash_shifts_opened_at"), "cash_shifts", ["opened_at"])
    op.create_index(
        "ux_cash_shifts_one_open", "cash_shifts", ["employee_id"], unique=True, sqlite_where=sa.text("closed_at IS NULL")
    )

    op.create_table(
        "printer_counter_readings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("printer_name", sa.String(length=200), nullable=False),
        sa.Column("reading", sa.Integer(), nullable=False),
        sa.Column("taken_at", TIMESTAMP, nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.CheckConstraint(
            "length(trim(printer_name)) BETWEEN 1 AND 200", name=op.f("ck_printer_counter_readings_printer_name_length")
        ),
        sa.CheckConstraint(
            "reading BETWEEN 0 AND 999999999999", name=op.f("ck_printer_counter_readings_reading_range")
        ),
        sa.CheckConstraint(
            "note IS NULL OR length(trim(note)) BETWEEN 1 AND 500", name=op.f("ck_printer_counter_readings_note_length")
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employees.id"],
            name=op.f("fk_printer_counter_readings_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_printer_counter_readings")),
    )
    op.create_index(op.f("ix_printer_counter_readings_employee_id"), "printer_counter_readings", ["employee_id"])
    op.create_index("ix_printer_counter_readings_printer_taken", "printer_counter_readings", ["printer_name", "taken_at"])

    op.execute(
        "ALTER TABLE payments ADD COLUMN transaction_id VARCHAR(40) "
        "CONSTRAINT ck_payments_transaction_id_valid CHECK (transaction_id IS NULL OR "
        "(length(transaction_id) BETWEEN 4 AND 40 AND method <> 'cash'))"
    )
    op.execute("ALTER TABLE payments ADD COLUMN cash_shift_id CHAR(32)")
    op.create_index(op.f("ix_payments_cash_shift_id"), "payments", ["cash_shift_id"])
    op.create_index(
        "ux_payments_transaction_id",
        "payments",
        ["method", "transaction_id"],
        unique=True,
        sqlite_where=sa.text("transaction_id IS NOT NULL"),
    )
    for statement in (_PAYMENT_NEEDS, _SHIFT_NO_DELETE, _SHIFT_FIXED, _COUNTER_NO_UPDATE, _COUNTER_NO_DELETE):
        op.execute(statement)


def downgrade() -> None:
    # Developer tool only. Once shifts, MoMo IDs or readings exist the way
    # back is a restore from the pre-migration backup, never a downgrade.
    bind = op.get_bind()
    used = bind.execute(
        sa.text(
            "SELECT (SELECT count(*) FROM cash_shifts) + (SELECT count(*) FROM printer_counter_readings) "
            "+ (SELECT count(*) FROM payments WHERE transaction_id IS NOT NULL OR cash_shift_id IS NOT NULL)"
        )
    ).scalar()
    if used:
        raise RuntimeError("shifts, MoMo IDs or counter readings exist; refusing to downgrade (restore the backup)")
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index("ux_payments_transaction_id", table_name="payments")
    op.drop_index(op.f("ix_payments_cash_shift_id"), table_name="payments")
    op.execute("ALTER TABLE payments DROP COLUMN cash_shift_id")
    op.execute("ALTER TABLE payments DROP COLUMN transaction_id")
    op.drop_index("ix_printer_counter_readings_printer_taken", table_name="printer_counter_readings")
    op.drop_index(op.f("ix_printer_counter_readings_employee_id"), table_name="printer_counter_readings")
    op.drop_table("printer_counter_readings")
    op.drop_index("ux_cash_shifts_one_open", table_name="cash_shifts")
    op.drop_index(op.f("ix_cash_shifts_opened_at"), table_name="cash_shifts")
    op.drop_index(op.f("ix_cash_shifts_employee_id"), table_name="cash_shifts")
    op.drop_table("cash_shifts")
