"""Employees, employee sessions and the append-only audit log.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-14

- employees          people who sign in; archived (never deleted) when
                     deactivated; usernames stay unique including archived
- employee_sessions  sign-in sessions; only the SHA-256 of each token
- audit_log          security-relevant actions; UPDATE and DELETE are
                     blocked by triggers (append-only)

Foreign keys use ON DELETE RESTRICT: an employee who has sessions or audit
entries can never be deleted, only archived.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)  # backend/app/db/types.py UTCDateTime


def upgrade() -> None:
    op.create_table(
        "employees",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.String(length=32), nullable=False),
        sa.Column("full_name", sa.String(length=100), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("must_change_password", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("password_changed_at", TIMESTAMP, nullable=False),
        sa.Column("failed_login_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_until", TIMESTAMP, nullable=True),
        sa.Column("last_login_at", TIMESTAMP, nullable=True),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.Column("archived_at", TIMESTAMP, nullable=True),
        sa.CheckConstraint(
            "username = lower(username) AND length(username) BETWEEN 3 AND 32 "
            "AND username NOT GLOB '*[^a-z0-9._-]*'",
            name=op.f("ck_employees_username_format"),
        ),
        sa.CheckConstraint("length(trim(full_name)) > 0", name=op.f("ck_employees_full_name_not_blank")),
        sa.CheckConstraint("role IN ('admin', 'cashier', 'operator')", name=op.f("ck_employees_role_valid")),
        sa.CheckConstraint(
            "failed_login_count >= 0", name=op.f("ck_employees_failed_login_count_not_negative")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_employees")),
        sa.UniqueConstraint("username", name=op.f("uq_employees_username")),
    )

    op.create_table(
        "employee_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("last_seen_at", TIMESTAMP, nullable=False),
        sa.Column("expires_at", TIMESTAMP, nullable=False),
        sa.Column("revoked_at", TIMESTAMP, nullable=True),
        sa.Column("revoke_reason", sa.String(length=20), nullable=True),
        sa.CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN "
            "('logout', 'idle_timeout', 'expired', 'password_changed', 'password_reset', 'deactivated')",
            name=op.f("ck_employee_sessions_revoke_reason_valid"),
        ),
        sa.CheckConstraint(
            "(revoked_at IS NULL) = (revoke_reason IS NULL)",
            name=op.f("ck_employee_sessions_revoked_with_reason"),
        ),
        sa.CheckConstraint("length(token_hash) = 64", name=op.f("ck_employee_sessions_token_hash_length")),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employees.id"],
            name=op.f("fk_employee_sessions_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_employee_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_employee_sessions_token_hash")),
    )
    op.create_index(
        op.f("ix_employee_sessions_employee_id"), "employee_sessions", ["employee_id"], unique=False
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", TIMESTAMP, nullable=False),
        sa.Column("actor_employee_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("outcome", sa.String(length=10), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=True),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("details", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "outcome IN ('success', 'failure', 'denied')", name=op.f("ck_audit_log_outcome_valid")
        ),
        sa.CheckConstraint("length(action) > 0", name=op.f("ck_audit_log_action_not_blank")),
        sa.CheckConstraint(
            "details IS NULL OR json_valid(details)", name=op.f("ck_audit_log_details_is_json")
        ),
        sa.ForeignKeyConstraint(
            ["actor_employee_id"],
            ["employees.id"],
            name=op.f("fk_audit_log_actor_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index(op.f("ix_audit_log_occurred_at"), "audit_log", ["occurred_at"], unique=False)
    op.create_index(op.f("ix_audit_log_actor_employee_id"), "audit_log", ["actor_employee_id"], unique=False)

    # Append-only. Not absolute: anyone with direct access to the database
    # file can drop these triggers (see backend/app/models/audit_log.py).
    op.execute(
        """
        CREATE TRIGGER trg_audit_log_no_update
        BEFORE UPDATE ON audit_log
        BEGIN
            SELECT RAISE(ABORT, 'audit_log is append-only: entries cannot be changed');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_log_no_delete
        BEFORE DELETE ON audit_log
        BEGIN
            SELECT RAISE(ABORT, 'audit_log is append-only: entries cannot be deleted');
        END
        """
    )


def downgrade() -> None:
    # Developer tool only (PrintFlow never downgrades at startup). Dropping
    # these tables destroys all employees, sessions and audit history.
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_no_delete")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_no_update")
    op.drop_index(op.f("ix_audit_log_actor_employee_id"), table_name="audit_log")
    op.drop_index(op.f("ix_audit_log_occurred_at"), table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_index(op.f("ix_employee_sessions_employee_id"), table_name="employee_sessions")
    op.drop_table("employee_sessions")
    op.drop_table("employees")
