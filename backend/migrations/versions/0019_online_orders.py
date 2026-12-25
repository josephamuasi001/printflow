"""W-series: online orders (through the Cloudflare tunnel) and MoMo before printing.

Revision ID: 0019
Revises: 0018

- orders.online (0/1): the order came from the online portal (only portal
  orders can be online). Set when the order is made, never changed.
- orders.momo_claim_id / momo_claim_at: the MoMo transaction ID the customer
  typed on the tracking page (W3). Only on online orders; it is a claim:
  staff check the shop's MoMo phone and record the payment themselves.
- portal_submissions.online (0/1): the request was started online. Online
  requests have their own limits, apart from the shop's Wi-Fi portal.
- trg_orders_online_fixed, trg_portal_submissions_online_fixed: the flag
  never changes.
- trg_print_attempts_online_paid (insert) and trg_print_attempts_online_paid_send
  (update): a file of an online order cannot be sent to a printer until the
  order is priced and fully paid (owner's decision).

The columns are added with ALTER TABLE: orders and portal_submissions are not
rebuilt (other tables' triggers refer to orders; a rebuild's rename would
break them). The print triggers read orders and payments: those tables must
never be rebuilt either.

The downgrade refuses once any online request, order or claim exists.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: Union[str, Sequence[str], None] = "0018"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_UNPAID_ONLINE = """EXISTS (
                SELECT 1 FROM orders
                WHERE orders.id = NEW.order_id
                  AND orders.online = 1
                  AND (orders.total_pesewas IS NULL
                       OR COALESCE((SELECT SUM(payments.applied_pesewas) FROM payments
                                    WHERE payments.order_id = orders.id), 0) < orders.total_pesewas))"""

_ORDER_ONLINE_FIXED = """
        CREATE TRIGGER trg_orders_online_fixed
        BEFORE UPDATE OF online ON orders
        WHEN NEW.online IS NOT OLD.online
        BEGIN
            SELECT RAISE(ABORT, 'whether an order came online never changes');
        END
"""
_SUBMISSION_ONLINE_FIXED = """
        CREATE TRIGGER trg_portal_submissions_online_fixed
        BEFORE UPDATE OF online ON portal_submissions
        WHEN NEW.online IS NOT OLD.online
        BEGIN
            SELECT RAISE(ABORT, 'whether a request came online never changes');
        END
"""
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
_TRIGGERS = (
    "trg_orders_online_fixed",
    "trg_portal_submissions_online_fixed",
    "trg_print_attempts_online_paid",
    "trg_print_attempts_online_paid_send",
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE orders ADD COLUMN online BOOLEAN NOT NULL DEFAULT 0 "
        "CONSTRAINT ck_orders_online_valid CHECK (online IN (0, 1) AND (online = 0 OR source = 'portal'))"
    )
    op.execute(
        "ALTER TABLE orders ADD COLUMN momo_claim_id VARCHAR(40) "
        "CONSTRAINT ck_orders_momo_claim_valid CHECK (momo_claim_id IS NULL OR "
        "(online = 1 AND length(momo_claim_id) BETWEEN 4 AND 40))"
    )
    op.execute(
        "ALTER TABLE orders ADD COLUMN momo_claim_at VARCHAR(26) "
        "CONSTRAINT ck_orders_momo_claim_together CHECK ((momo_claim_at IS NULL) = (momo_claim_id IS NULL))"
    )
    op.execute(
        "ALTER TABLE portal_submissions ADD COLUMN online BOOLEAN NOT NULL DEFAULT 0 "
        "CONSTRAINT ck_portal_submissions_online_valid CHECK (online IN (0, 1))"
    )
    for statement in (_ORDER_ONLINE_FIXED, _SUBMISSION_ONLINE_FIXED, _PRINT_PAID_INSERT, _PRINT_PAID_SEND):
        op.execute(statement)


def downgrade() -> None:
    # Developer tool only. Once online requests exist the way back is a
    # restore from the pre-migration backup, never a downgrade.
    bind = op.get_bind()
    used = bind.execute(
        sa.text(
            "SELECT (SELECT count(*) FROM orders WHERE online = 1 OR momo_claim_id IS NOT NULL) "
            "+ (SELECT count(*) FROM portal_submissions WHERE online = 1)"
        )
    ).scalar()
    if used:
        raise RuntimeError("online requests or orders exist; refusing to downgrade (restore the backup)")
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.execute("ALTER TABLE portal_submissions DROP COLUMN online")
    op.execute("ALTER TABLE orders DROP COLUMN momo_claim_at")
    op.execute("ALTER TABLE orders DROP COLUMN momo_claim_id")
    op.execute("ALTER TABLE orders DROP COLUMN online")
