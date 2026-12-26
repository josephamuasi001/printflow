"""The admin money check (A-series).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-26

Owner's decision: money recorded by staff stays "awaiting admin check" until
the Owner/Admin has counted the cash and checked Mobile Money and bank
transfers against the statement. The cashier hands over and types no count.

- money_check_start
      one row: when the check began. Payments from before it count as
      checked (the old shifts were counted under the old rule).
- money_handovers
      a person's hand-over: their open cash shift (if any) with the float,
      the cash kept and the cash expected in the drawer, and the Mobile Money
      and bank transfers recorded since their last hand-over.
- money_handover_payments
      which payments a hand-over holds; each payment once, only the
      person's own.
- money_self_checks
      payments recorded by an Owner/Admin, checked when recorded.
- money_checks
      the admin's check of a hand-over, once: cash counted, difference,
      Mobile Money / bank not found, a note for any difference. The checker
      is never the person whose money it is.
- money_check_items
      each Mobile Money / bank transfer of a hand-over: found or not.

Payments: a new trigger refuses cash into a shift that was handed over
(owner's decision: no more cash until the admin has checked). No existing
table is changed and no row is rewritten. The downgrade refuses once a
hand-over or self-check exists; from then on the way back is a restore from
the pre-migration backup.
"""

from datetime import UTC, datetime
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: Union[str, Sequence[str], None] = "0020"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)
AMOUNT = "BETWEEN 0 AND 99999999999"
TABLES = (
    "money_check_items",
    "money_checks",
    "money_self_checks",
    "money_handover_payments",
    "money_handovers",
    "money_check_start",
)


def _fixed(table: str) -> tuple[tuple[str, str], tuple[str, str]]:
    words = table.replace("_", " ")
    return (
        (
            f"trg_{table}_no_update",
            f"""
        CREATE TRIGGER trg_{table}_no_update
        BEFORE UPDATE ON {table}
        BEGIN
            SELECT RAISE(ABORT, '{words} are permanent history and never change');
        END
""",
        ),
        (
            f"trg_{table}_no_delete",
            f"""
        CREATE TRIGGER trg_{table}_no_delete
        BEFORE DELETE ON {table}
        BEGIN
            SELECT RAISE(ABORT, '{words} are permanent history');
        END
""",
        ),
    )


_VALID = (
    (
        "trg_money_handovers_valid",
        """
        CREATE TRIGGER trg_money_handovers_valid
        BEFORE INSERT ON money_handovers
        WHEN NEW.cash_shift_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM cash_shifts
                WHERE cash_shifts.id = NEW.cash_shift_id
                  AND cash_shifts.employee_id = NEW.employee_id
                  AND cash_shifts.closed_at IS NULL
                  AND cash_shifts.opening_float_pesewas = NEW.opening_float_pesewas)
        BEGIN
            SELECT RAISE(ABORT, 'a hand-over holds an open cash shift of the same person');
        END
""",
    ),
    (
        "trg_money_handover_payments_valid",
        """
        CREATE TRIGGER trg_money_handover_payments_valid
        BEFORE INSERT ON money_handover_payments
        WHEN NOT EXISTS (
                SELECT 1 FROM payments JOIN money_handovers ON money_handovers.id = NEW.handover_id
                WHERE payments.id = NEW.payment_id AND payments.employee_id = money_handovers.employee_id)
          OR EXISTS (SELECT 1 FROM money_self_checks WHERE money_self_checks.payment_id = NEW.payment_id)
        BEGIN
            SELECT RAISE(ABORT, 'a hand-over holds only the person''s own payments that are not checked yet');
        END
""",
    ),
    (
        "trg_money_self_checks_valid",
        """
        CREATE TRIGGER trg_money_self_checks_valid
        BEFORE INSERT ON money_self_checks
        WHEN EXISTS (SELECT 1 FROM money_handover_payments WHERE money_handover_payments.payment_id = NEW.payment_id)
        BEGIN
            SELECT RAISE(ABORT, 'a handed-over payment is checked by the Owner/Admin');
        END
""",
    ),
    (
        "trg_money_checks_valid",
        """
        CREATE TRIGGER trg_money_checks_valid
        BEFORE INSERT ON money_checks
        WHEN NOT EXISTS (
                SELECT 1 FROM money_handovers h
                WHERE h.id = NEW.handover_id
                  AND h.employee_id <> NEW.checked_by_employee_id
                  AND (h.cash_shift_id IS NULL) = (NEW.counted_cash_pesewas IS NULL)
                  AND (NEW.counted_cash_pesewas IS NULL
                       OR NEW.cash_difference_pesewas = NEW.counted_cash_pesewas - h.expected_cash_pesewas))
        BEGIN
            SELECT RAISE(ABORT, 'a check counts the cash of a hand-over (when it has a shift), by someone else');
        END
""",
    ),
    (
        "trg_money_check_items_valid",
        """
        CREATE TRIGGER trg_money_check_items_valid
        BEFORE INSERT ON money_check_items
        WHEN NOT EXISTS (
                SELECT 1 FROM money_checks c
                JOIN money_handover_payments l ON l.handover_id = c.handover_id
                JOIN payments p ON p.id = l.payment_id
                WHERE c.id = NEW.check_id AND l.payment_id = NEW.payment_id AND p.method <> 'cash')
        BEGIN
            SELECT RAISE(ABORT, 'a check item is a Mobile Money or bank payment of that hand-over');
        END
""",
    ),
)

# Owner's decision: after a hand-over, no more cash until the admin has checked.
_NO_CASH_AFTER_HANDOVER = (
    "trg_payments_not_into_handed_over_shift",
    """
        CREATE TRIGGER trg_payments_not_into_handed_over_shift
        BEFORE INSERT ON payments
        WHEN NEW.cash_shift_id IS NOT NULL
         AND EXISTS (SELECT 1 FROM money_handovers WHERE money_handovers.cash_shift_id = NEW.cash_shift_id)
        BEGIN
            SELECT RAISE(ABORT, 'this cash shift was handed over; cash waits for the admin check');
        END
""",
)

_TRIGGERS = (*[t for table in reversed(TABLES) for t in _fixed(table)], *_VALID, _NO_CASH_AFTER_HANDOVER)


def upgrade() -> None:
    s = "money_check_start"
    op.create_table(
        s,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("started_at", TIMESTAMP, nullable=False),
        sa.CheckConstraint("id = 1", name=op.f(f"ck_{s}_single_row")),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{s}")),
    )

    h = "money_handovers"
    op.create_table(
        h,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("handed_at", TIMESTAMP, nullable=False),
        sa.Column("handed_by_employee_id", sa.Uuid(), nullable=False),
        sa.Column("cash_shift_id", sa.Uuid(), nullable=True),
        sa.Column("opening_float_pesewas", sa.Integer(), nullable=False),
        sa.Column("cash_pesewas", sa.Integer(), nullable=False),
        sa.Column("expected_cash_pesewas", sa.Integer(), nullable=False),
        sa.Column("momo_pesewas", sa.Integer(), nullable=False),
        sa.Column("bank_pesewas", sa.Integer(), nullable=False),
        sa.Column("payments", sa.Integer(), nullable=False),
        sa.CheckConstraint(f"opening_float_pesewas {AMOUNT}", name=op.f(f"ck_{h}_float_range")),
        sa.CheckConstraint(f"cash_pesewas {AMOUNT}", name=op.f(f"ck_{h}_cash_range")),
        sa.CheckConstraint(f"momo_pesewas {AMOUNT}", name=op.f(f"ck_{h}_momo_range")),
        sa.CheckConstraint(f"bank_pesewas {AMOUNT}", name=op.f(f"ck_{h}_bank_range")),
        sa.CheckConstraint("payments >= 0", name=op.f(f"ck_{h}_payments_positive")),
        sa.CheckConstraint(
            "expected_cash_pesewas = opening_float_pesewas + cash_pesewas", name=op.f(f"ck_{h}_expected_adds_up")
        ),
        sa.CheckConstraint(
            "cash_shift_id IS NOT NULL OR (opening_float_pesewas = 0 AND cash_pesewas = 0)",
            name=op.f(f"ck_{h}_cash_needs_shift"),
        ),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"], name=op.f(f"fk_{h}_employee_id_employees"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["handed_by_employee_id"], ["employees.id"], name=op.f(f"fk_{h}_handed_by_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["cash_shift_id"], ["cash_shifts.id"], name=op.f(f"fk_{h}_cash_shift_id_cash_shifts"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{h}")),
        sa.UniqueConstraint("cash_shift_id", name=op.f(f"uq_{h}_cash_shift_id")),
    )
    op.create_index(op.f(f"ix_{h}_employee_id"), h, ["employee_id"])
    op.create_index(op.f(f"ix_{h}_handed_at"), h, ["handed_at"])

    p = "money_handover_payments"
    op.create_table(
        p,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("handover_id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["handover_id"], ["money_handovers.id"], name=op.f(f"fk_{p}_handover_id_money_handovers"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], name=op.f(f"fk_{p}_payment_id_payments"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{p}")),
        sa.UniqueConstraint("payment_id", name=op.f(f"uq_{p}_payment_id")),
    )
    op.create_index(op.f(f"ix_{p}_handover_id"), p, ["handover_id"])

    o = "money_self_checks"
    op.create_table(
        o,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("checked_at", TIMESTAMP, nullable=False),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], name=op.f(f"fk_{o}_payment_id_payments"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{o}")),
        sa.UniqueConstraint("payment_id", name=op.f(f"uq_{o}_payment_id")),
    )

    c = "money_checks"
    op.create_table(
        c,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("handover_id", sa.Uuid(), nullable=False),
        sa.Column("checked_at", TIMESTAMP, nullable=False),
        sa.Column("checked_by_employee_id", sa.Uuid(), nullable=False),
        sa.Column("counted_cash_pesewas", sa.Integer(), nullable=True),
        sa.Column("cash_difference_pesewas", sa.Integer(), nullable=True),
        sa.Column("missing_pesewas", sa.Integer(), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.CheckConstraint(
            "counted_cash_pesewas IS NULL OR counted_cash_pesewas BETWEEN 0 AND 99999999999", name=op.f(f"ck_{c}_counted_range")
        ),
        sa.CheckConstraint(
            "(counted_cash_pesewas IS NULL) = (cash_difference_pesewas IS NULL)", name=op.f(f"ck_{c}_counted_with_difference")
        ),
        sa.CheckConstraint(f"missing_pesewas {AMOUNT}", name=op.f(f"ck_{c}_missing_range")),
        sa.CheckConstraint("note IS NULL OR length(trim(note)) BETWEEN 3 AND 500", name=op.f(f"ck_{c}_note_length")),
        sa.CheckConstraint(
            "note IS NOT NULL OR (missing_pesewas = 0 AND coalesce(cash_difference_pesewas, 0) = 0)",
            name=op.f(f"ck_{c}_difference_needs_note"),
        ),
        sa.ForeignKeyConstraint(
            ["handover_id"], ["money_handovers.id"], name=op.f(f"fk_{c}_handover_id_money_handovers"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["checked_by_employee_id"], ["employees.id"], name=op.f(f"fk_{c}_checked_by_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{c}")),
        sa.UniqueConstraint("handover_id", name=op.f(f"uq_{c}_handover_id")),
    )
    op.create_index(op.f(f"ix_{c}_checked_at"), c, ["checked_at"])

    i = "money_check_items"
    op.create_table(
        i,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("check_id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("found", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["check_id"], ["money_checks.id"], name=op.f(f"fk_{i}_check_id_money_checks"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], name=op.f(f"fk_{i}_payment_id_payments"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{i}")),
        sa.UniqueConstraint("payment_id", name=op.f(f"uq_{i}_payment_id")),
    )
    op.create_index(op.f(f"ix_{i}_check_id"), i, ["check_id"])

    # The check starts now; earlier payments count as checked.
    started = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    op.execute(sa.text("INSERT INTO money_check_start (id, started_at) VALUES (1, :at)").bindparams(at=started))

    for _name, sql in _TRIGGERS:
        op.execute(sql)


def downgrade() -> None:
    # Developer tool only. Once anything was handed over or self-checked the
    # way back is a restore from the pre-migration backup, never a downgrade.
    used = op.get_bind().execute(
        sa.text("SELECT (SELECT count(*) FROM money_handovers) + (SELECT count(*) FROM money_self_checks)")
    ).scalar()
    if used:
        raise RuntimeError("money has been handed over or checked; refusing to downgrade (restore the backup)")
    for name, _sql in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(op.f("ix_money_check_items_check_id"), table_name="money_check_items")
    op.drop_index(op.f("ix_money_checks_checked_at"), table_name="money_checks")
    op.drop_index(op.f("ix_money_handover_payments_handover_id"), table_name="money_handover_payments")
    op.drop_index(op.f("ix_money_handovers_handed_at"), table_name="money_handovers")
    op.drop_index(op.f("ix_money_handovers_employee_id"), table_name="money_handovers")
    for table in TABLES:
        op.drop_table(table)
