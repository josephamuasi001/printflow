"""Online orders print like Wi-Fi and phone orders (owner's correction).

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-28

The owner's correction to W3: an online order must not wait for its payment
before printing. It is printed, paid and checked exactly like a Wi-Fi or phone
order: every print is recorded with its price, printed-but-unpaid orders show
on the dashboard and the staff report, and the day's money is handed over and
checked by the Owner/Admin (A-series).

- Drops trg_print_attempts_online_paid and trg_print_attempts_online_paid_send
  (added by 0019). Nothing else changes: orders.online, the MoMo transaction ID
  the customer types, and the triggers that keep the online mark fixed stay.

No row is changed. The downgrade puts the two triggers back as 0019 made them.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0022"
down_revision: Union[str, Sequence[str], None] = "0021"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TRIGGERS = ("trg_print_attempts_online_paid", "trg_print_attempts_online_paid_send")

# As 0019 made them (for the downgrade only).
_UNPAID_ONLINE = """EXISTS (
                SELECT 1 FROM orders
                WHERE orders.id = NEW.order_id
                  AND orders.online = 1
                  AND (orders.total_pesewas IS NULL
                       OR COALESCE((SELECT SUM(payments.applied_pesewas) FROM payments
                                    WHERE payments.order_id = orders.id), 0) < orders.total_pesewas))"""
_PRINT_PAID_INSERT = f"""
        CREATE TRIGGER trg_print_attempts_online_paid
        BEFORE INSERT ON print_attempts
        WHEN NEW.submitted_at IS NOT NULL AND {_UNPAID_ONLINE}
        BEGIN
            SELECT RAISE(ABORT, 'an online order must be fully paid before printing');
        END
"""
_PRINT_PAID_SEND = f"""
        CREATE TRIGGER trg_print_attempts_online_paid_send
        BEFORE UPDATE OF submitted_at ON print_attempts
        WHEN OLD.submitted_at IS NULL AND NEW.submitted_at IS NOT NULL AND {_UNPAID_ONLINE}
        BEGIN
            SELECT RAISE(ABORT, 'an online order must be fully paid before printing');
        END
"""


def upgrade() -> None:
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")


def downgrade() -> None:
    # Developer tool only.
    op.execute(_PRINT_PAID_INSERT)
    op.execute(_PRINT_PAID_SEND)
