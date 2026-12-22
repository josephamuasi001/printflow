"""Unpaid orders can be deleted: hidden, with who, when and why (C2).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-21

- orders.deleted_at / deleted_by_employee_id / delete_reason
      an order the shop did not want (cancelled, or never started) is
      DELETED by marking it: it leaves the orders list, the dashboard, the
      reports and the bell, but nothing is erased. Its history, lines and
      files stay; the audit log records who, when, the number and the reason.
      All three are set together or not at all.

Rules kept by the database (the services check them first, with plain
messages):

- trg_orders_delete_only_unpaid
      an order with any payment can never be marked deleted, so the money
      received always adds up.
- trg_orders_deletion_final
      once deleted, who, when and why never change and it cannot be undone.
- trg_payments_not_on_deleted_order
      a deleted order cannot take a payment.

orders is rebuilt (batch mode) so the new foreign key and check are named
like every other. orders had no triggers before this migration, so nothing
is dropped by the rebuild. Startup checks that all three triggers exist.

The downgrade refuses once any order is deleted: from then on the way back
is a restore from the pre-migration backup.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: Union[str, Sequence[str], None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)

_ONLY_UNPAID = """
        CREATE TRIGGER trg_orders_delete_only_unpaid
        BEFORE UPDATE OF deleted_at ON orders
        WHEN OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL
          AND EXISTS (SELECT 1 FROM payments WHERE payments.order_id = NEW.id)
        BEGIN
            SELECT RAISE(ABORT, 'an order with a payment cannot be deleted');
        END
"""
_FINAL = """
        CREATE TRIGGER trg_orders_deletion_final
        BEFORE UPDATE ON orders
        WHEN OLD.deleted_at IS NOT NULL AND (
                NEW.deleted_at IS NOT OLD.deleted_at
                OR NEW.deleted_by_employee_id IS NOT OLD.deleted_by_employee_id
                OR NEW.delete_reason IS NOT OLD.delete_reason)
        BEGIN
            SELECT RAISE(ABORT, 'a deleted order stays deleted');
        END
"""
_NO_PAYMENT = """
        CREATE TRIGGER trg_payments_not_on_deleted_order
        BEFORE INSERT ON payments
        WHEN (SELECT deleted_at FROM orders WHERE orders.id = NEW.order_id) IS NOT NULL
        BEGIN
            SELECT RAISE(ABORT, 'a deleted order cannot take a payment');
        END
"""


def upgrade() -> None:
    with op.batch_alter_table("orders", recreate="always") as batch:
        batch.add_column(sa.Column("deleted_at", TIMESTAMP, nullable=True))
        batch.add_column(sa.Column("deleted_by_employee_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("delete_reason", sa.Text(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_orders_deleted_by_employee_id_employees"),
            "employees",
            ["deleted_by_employee_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_check_constraint(
            op.f("ck_orders_deletion_recorded"),
            "(deleted_at IS NULL) = (deleted_by_employee_id IS NULL) AND (deleted_at IS NULL) = (delete_reason IS NULL)",
        )
        batch.create_index(op.f("ix_orders_deleted_by_employee_id"), ["deleted_by_employee_id"], unique=False)
    for statement in (_ONLY_UNPAID, _FINAL, _NO_PAYMENT):
        op.execute(statement)


def downgrade() -> None:
    # Developer tool only. Once an order is deleted the way back is a restore
    # from the pre-migration backup, never a downgrade.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT count(*) FROM orders WHERE deleted_at IS NOT NULL")).scalar():
        raise RuntimeError("deleted orders exist; refusing to downgrade (restore the pre-migration backup instead)")
    for name in ("trg_payments_not_on_deleted_order", "trg_orders_deletion_final", "trg_orders_delete_only_unpaid"):
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    with op.batch_alter_table("orders", recreate="always") as batch:
        batch.drop_index(op.f("ix_orders_deleted_by_employee_id"))
        batch.drop_constraint(op.f("ck_orders_deletion_recorded"), type_="check")
        batch.drop_constraint(op.f("fk_orders_deleted_by_employee_id_employees"), type_="foreignkey")
        batch.drop_column("delete_reason")
        batch.drop_column("deleted_by_employee_id")
        batch.drop_column("deleted_at")
