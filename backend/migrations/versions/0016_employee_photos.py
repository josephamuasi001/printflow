"""Employee profile pictures, set by the Owner/Admin (I2).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-24

- employee_photos (employee_id primary key -> employees.id)
      one 256 x 256 PNG per employee who has a picture, drawn by PrintFlow
      from what the admin uploaded (the upload itself is never stored), its
      SHA-256 (also used by the screens to know when it changed), and who
      set it and when. Removing a picture deletes its row; the employee and
      the audit log entries about the change stay.

A new table only: no existing table is rebuilt, so no trigger is touched.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: Union[str, Sequence[str], None] = "0015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)


def upgrade() -> None:
    op.create_table(
        "employee_photos",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("png", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.Column("updated_by_employee_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("length(png) BETWEEN 1 AND 300000", name=op.f("ck_employee_photos_png_size")),
        sa.CheckConstraint("length(sha256) = 64", name=op.f("ck_employee_photos_sha256_length")),
        sa.ForeignKeyConstraint(
            ["employee_id"], ["employees.id"], name=op.f("fk_employee_photos_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_employee_photos_updated_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("employee_id", name=op.f("pk_employee_photos")),
    )
    op.create_index(
        op.f("ix_employee_photos_updated_by_employee_id"), "employee_photos", ["updated_by_employee_id"], unique=False
    )


def downgrade() -> None:
    # Developer tool only: every picture is lost (the employees and the audit log stay).
    op.drop_index(op.f("ix_employee_photos_updated_by_employee_id"), table_name="employee_photos")
    op.drop_table("employee_photos")
