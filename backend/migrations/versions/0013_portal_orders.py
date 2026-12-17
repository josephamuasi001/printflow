"""Portal submissions become real orders (Phase 12 M2).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-16

- orders.source                    'desk' (made by staff) or 'portal' (sent
                                   by a customer from the shop's Wi-Fi).
- orders.created_by_employee_id    now empty for portal orders only.
- orders.accepted_at / accepted_by_employee_id
                                   when a staff member accepted a portal
                                   order (no new status: owner's decision).
- orders.payment_choice / payment_choice_at
                                   how the customer said they will pay a
                                   portal order (cash or Mobile Money) and
                                   when; payments themselves are still only
                                   recorded by staff (Phase 9 payments).
- order_events.employee_id         empty only for the "created" event of a
                                   portal order; new event type "accepted".
- portal_submissions.status        new status 'ordered': the order was
                                   created when the customer sent it.
- print_attempts.requested_settings / settings_confirmed_at
                                   the customer's print settings and when
                                   staff confirmed the printer matched them.

orders, order_events and portal_submissions are rebuilt (SQLite cannot
change a column's NOT NULL or a CHECK in place). A rebuild drops the table's
triggers, so they are dropped first and created again afterwards; the
portal item triggers are recreated too because they read portal_submissions.
print_attempts only gains columns (plain ADD COLUMN, triggers untouched).

The downgrade refuses once any portal order, acceptance or 'ordered' request
exists: from then on the way back is a restore from the pre-migration backup.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: Union[str, Sequence[str], None] = "0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)

OLD_EVENT_TYPES = "'created', 'edited', 'line_added', 'line_changed', 'line_removed', 'status_changed', 'cancelled'"
NEW_EVENT_TYPES = OLD_EVENT_TYPES + ", 'accepted'"
OLD_STATUSES = "'draft', 'submitted', 'under_review', 'accepted', 'rejected', 'expired'"
NEW_STATUSES = OLD_STATUSES + ", 'ordered'"

_EVENTS_NO_UPDATE = """
        CREATE TRIGGER trg_order_events_no_update
        BEFORE UPDATE ON order_events
        BEGIN
            SELECT RAISE(ABORT, 'order_events is append-only: history cannot be changed');
        END
"""
_EVENTS_NO_DELETE = """
        CREATE TRIGGER trg_order_events_no_delete
        BEFORE DELETE ON order_events
        BEGIN
            SELECT RAISE(ABORT, 'order_events is append-only: history cannot be deleted');
        END
"""
_SUBMISSIONS_NO_DELETE = """
        CREATE TRIGGER trg_portal_submissions_no_delete
        BEFORE DELETE ON portal_submissions
        BEGIN
            SELECT RAISE(ABORT, 'portal requests are never deleted');
        END
"""
_SUBMISSIONS_FIXED = """
        CREATE TRIGGER trg_portal_submissions_fixed
        BEFORE UPDATE ON portal_submissions
        WHEN NEW.id IS NOT OLD.id
          OR NEW.reference IS NOT OLD.reference
          OR NEW.token_hash IS NOT OLD.token_hash
          OR NEW.created_at IS NOT OLD.created_at
          OR (OLD.status <> 'draft' AND (
                NEW.customer_name IS NOT OLD.customer_name
                OR NEW.phone IS NOT OLD.phone
                OR NEW.customer_note IS NOT OLD.customer_note
                OR NEW.submitted_at IS NOT OLD.submitted_at
                OR NEW.estimate_pesewas IS NOT OLD.estimate_pesewas
                OR NEW.price_list_version_id IS NOT OLD.price_list_version_id))
          OR (OLD.status IN ({final}) AND (
                NEW.status IS NOT OLD.status
                OR NEW.order_id IS NOT OLD.order_id
                OR NEW.decided_at IS NOT OLD.decided_at
                OR NEW.decided_by_employee_id IS NOT OLD.decided_by_employee_id
                OR NEW.rejection_message IS NOT OLD.rejection_message))
        BEGIN
            SELECT RAISE(ABORT, 'a submitted portal request cannot change and a decision is final');
        END
"""
_ITEMS_UPDATE = """
        CREATE TRIGGER trg_portal_items_draft_only_update
        BEFORE UPDATE ON portal_submission_items
        WHEN (SELECT status FROM portal_submissions WHERE id = OLD.submission_id) <> 'draft'
        BEGIN
            SELECT RAISE(ABORT, 'the files of a submitted portal request cannot change');
        END
"""
_ITEMS_DELETE = """
        CREATE TRIGGER trg_portal_items_draft_only_delete
        BEFORE DELETE ON portal_submission_items
        WHEN (SELECT status FROM portal_submissions WHERE id = OLD.submission_id) <> 'draft'
        BEGIN
            SELECT RAISE(ABORT, 'the files of a submitted portal request cannot be removed');
        END
"""
_TRIGGERS = (
    "trg_order_events_no_update",
    "trg_order_events_no_delete",
    "trg_portal_items_draft_only_update",
    "trg_portal_items_draft_only_delete",
    "trg_portal_submissions_fixed",
    "trg_portal_submissions_no_delete",
)


def _drop_triggers() -> None:
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER {name}")


def _create_triggers(final_statuses: str) -> None:
    for statement in (
        _EVENTS_NO_UPDATE,
        _EVENTS_NO_DELETE,
        _SUBMISSIONS_NO_DELETE,
        _SUBMISSIONS_FIXED.format(final=final_statuses),
        _ITEMS_UPDATE,
        _ITEMS_DELETE,
    ):
        op.execute(statement)


def upgrade() -> None:
    _drop_triggers()

    with op.batch_alter_table("orders", recreate="always") as batch:
        batch.alter_column("created_by_employee_id", existing_type=sa.Uuid(), nullable=True)
        batch.add_column(sa.Column("source", sa.String(length=10), server_default=sa.text("'desk'"), nullable=False))
        batch.add_column(sa.Column("accepted_at", TIMESTAMP, nullable=True))
        batch.add_column(sa.Column("accepted_by_employee_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("payment_choice", sa.String(length=20), nullable=True))
        batch.add_column(sa.Column("payment_choice_at", TIMESTAMP, nullable=True))
        batch.create_foreign_key(
            op.f("fk_orders_accepted_by_employee_id_employees"),
            "employees",
            ["accepted_by_employee_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_check_constraint(op.f("ck_orders_source_valid"), "source IN ('desk', 'portal')")
        batch.create_check_constraint(
            op.f("ck_orders_desk_order_has_creator"), "source = 'portal' OR created_by_employee_id IS NOT NULL"
        )
        batch.create_check_constraint(
            op.f("ck_orders_acceptance_recorded"), "(accepted_at IS NULL) = (accepted_by_employee_id IS NULL)"
        )
        batch.create_check_constraint(
            op.f("ck_orders_accepted_only_portal"), "accepted_at IS NULL OR source = 'portal'"
        )
        batch.create_check_constraint(
            op.f("ck_orders_payment_choice_valid"),
            "payment_choice IS NULL OR (source = 'portal' AND payment_choice IN ('cash', 'mobile_money'))",
        )
        batch.create_check_constraint(
            op.f("ck_orders_payment_choice_recorded"), "(payment_choice IS NULL) = (payment_choice_at IS NULL)"
        )
        batch.create_index(op.f("ix_orders_accepted_by_employee_id"), ["accepted_by_employee_id"], unique=False)
        batch.create_index("ix_orders_source_status", ["source", "status"], unique=False)

    with op.batch_alter_table("order_events", recreate="always") as batch:
        batch.alter_column("employee_id", existing_type=sa.Uuid(), nullable=True)
        batch.drop_constraint(op.f("ck_order_events_event_type_valid"), type_="check")
        batch.create_check_constraint(op.f("ck_order_events_event_type_valid"), f"event_type IN ({NEW_EVENT_TYPES})")
        batch.create_check_constraint(
            op.f("ck_order_events_employee_recorded"), "employee_id IS NOT NULL OR event_type = 'created'"
        )

    with op.batch_alter_table("portal_submissions", recreate="always") as batch:
        batch.drop_constraint(op.f("ck_portal_submissions_status_valid"), type_="check")
        batch.drop_constraint(op.f("ck_portal_submissions_accepted_has_order"), type_="check")
        batch.create_check_constraint(op.f("ck_portal_submissions_status_valid"), f"status IN ({NEW_STATUSES})")
        batch.create_check_constraint(
            op.f("ck_portal_submissions_order_linked"),
            "(status IN ('accepted', 'ordered')) = (order_id IS NOT NULL)",
        )

    op.add_column("print_attempts", sa.Column("requested_settings", sa.Text(), nullable=True))
    op.add_column("print_attempts", sa.Column("settings_confirmed_at", TIMESTAMP, nullable=True))

    _create_triggers("'accepted', 'rejected', 'expired', 'ordered'")


def downgrade() -> None:
    # Developer tool only. Once a customer has sent an order the way back is
    # a restore from the pre-migration backup, never a downgrade.
    bind = op.get_bind()
    for question in (
        "SELECT count(*) FROM orders WHERE source <> 'desk' OR accepted_at IS NOT NULL",
        "SELECT count(*) FROM order_events WHERE event_type = 'accepted' OR employee_id IS NULL",
        "SELECT count(*) FROM portal_submissions WHERE status = 'ordered'",
        "SELECT count(*) FROM print_attempts WHERE requested_settings IS NOT NULL OR settings_confirmed_at IS NOT NULL",
    ):
        if bind.execute(sa.text(question)).scalar():
            raise RuntimeError("portal orders exist; refusing to downgrade (restore the pre-migration backup instead)")

    _drop_triggers()
    with op.batch_alter_table("print_attempts") as batch:
        batch.drop_column("settings_confirmed_at")
        batch.drop_column("requested_settings")
    # print_attempts may have been rebuilt by drop_column: recreate its triggers if so.
    existing = {row[0] for row in bind.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger'"))}
    if "trg_print_attempts_no_delete" not in existing:
        op.execute(
            """
            CREATE TRIGGER trg_print_attempts_no_delete
            BEFORE DELETE ON print_attempts
            BEGIN
                SELECT RAISE(ABORT, 'print attempts are permanent history');
            END
            """
        )
    if "trg_print_attempts_state" not in existing:
        op.execute(
            """
            CREATE TRIGGER trg_print_attempts_state
            BEFORE UPDATE ON print_attempts
            WHEN NEW.id IS NOT OLD.id
              OR NEW.document_id IS NOT OLD.document_id
              OR NEW.order_id IS NOT OLD.order_id
              OR NEW.employee_id IS NOT OLD.employee_id
              OR NEW.created_at IS NOT OLD.created_at
              OR OLD.outcome IN ('printed', 'cancelled', 'failed')
              OR (OLD.outcome = 'pending' AND NEW.outcome NOT IN ('submitted', 'cancelled', 'failed'))
              OR (OLD.outcome = 'submitted' AND NEW.outcome NOT IN ('printed', 'cancelled', 'failed'))
              OR (OLD.outcome = NEW.outcome)
            BEGIN
                SELECT RAISE(ABORT, 'print attempt identity and final outcome cannot change');
            END
            """
        )

    with op.batch_alter_table("portal_submissions", recreate="always") as batch:
        batch.drop_constraint(op.f("ck_portal_submissions_order_linked"), type_="check")
        batch.drop_constraint(op.f("ck_portal_submissions_status_valid"), type_="check")
        batch.create_check_constraint(op.f("ck_portal_submissions_status_valid"), f"status IN ({OLD_STATUSES})")
        batch.create_check_constraint(
            op.f("ck_portal_submissions_accepted_has_order"), "(status = 'accepted') = (order_id IS NOT NULL)"
        )

    with op.batch_alter_table("order_events", recreate="always") as batch:
        batch.drop_constraint(op.f("ck_order_events_employee_recorded"), type_="check")
        batch.drop_constraint(op.f("ck_order_events_event_type_valid"), type_="check")
        batch.create_check_constraint(op.f("ck_order_events_event_type_valid"), f"event_type IN ({OLD_EVENT_TYPES})")
        batch.alter_column("employee_id", existing_type=sa.Uuid(), nullable=False)

    with op.batch_alter_table("orders", recreate="always") as batch:
        batch.drop_index("ix_orders_source_status")
        batch.drop_index(op.f("ix_orders_accepted_by_employee_id"))
        for name in (
            "payment_choice_recorded",
            "payment_choice_valid",
            "accepted_only_portal",
            "acceptance_recorded",
            "desk_order_has_creator",
            "source_valid",
        ):
            batch.drop_constraint(op.f(f"ck_orders_{name}"), type_="check")
        batch.drop_column("payment_choice_at")
        batch.drop_column("payment_choice")
        batch.drop_column("accepted_by_employee_id")
        batch.drop_column("accepted_at")
        batch.drop_column("source")
        batch.alter_column("created_by_employee_id", existing_type=sa.Uuid(), nullable=False)

    _create_triggers("'accepted', 'rejected', 'expired'")
