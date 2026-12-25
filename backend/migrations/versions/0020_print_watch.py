"""The print watch: every print on this PC's queues (V-series).

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-25

Owner's request: nobody can print outside PrintFlow without it being noted.

- watched_prints
      one row per print job PrintFlow saw in a Windows print queue: its own
      prints (kind 'printflow', linked to their print attempt, each attempt
      once) and every other print (kind 'outside') with the file name,
      Windows user and PC, pages, copies, sides, paper, colour (and where
      the colour came from), who was signed in to PrintFlow, and the
      estimated price from the price list in use. Never changed or deleted.
- outside_print_explanations
      the Owner/Admin's explanation of an outside print (shop's own use, a
      test page, part of an order, other): once per print, never changed
      or deleted, and only for outside prints.
- print_watch_events
      when the watch started and stopped, the gaps nobody was watching, and
      interference (Windows' print log turned off or cleared, "keep printed
      documents" switched off, the print service unreachable). Never changed
      or deleted.

New tables only: no existing table or trigger is touched. The downgrade
refuses once anything was recorded; from then on the way back is a restore
from the pre-migration backup.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: Union[str, Sequence[str], None] = "0019"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)

EVENT_KINDS = (
    "watch_started",
    "watch_stopped",
    "gap",
    "windows_log_off",
    "windows_log_cleared",
    "keep_jobs_off",
    "spooler_unreachable",
    "setup_done",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _fixed(table: str) -> tuple[tuple[str, str], tuple[str, str]]:
    return (
        (
            f"trg_{table}_no_update",
            f"""
        CREATE TRIGGER trg_{table}_no_update
        BEFORE UPDATE ON {table}
        BEGIN
            SELECT RAISE(ABORT, '{table.replace("_", " ")} are permanent history and never change');
        END
""",
        ),
        (
            f"trg_{table}_no_delete",
            f"""
        CREATE TRIGGER trg_{table}_no_delete
        BEFORE DELETE ON {table}
        BEGIN
            SELECT RAISE(ABORT, '{table.replace("_", " ")} are permanent history');
        END
""",
        ),
    )


_OUTSIDE_ONLY = (
    "trg_outside_print_explanations_outside_only",
    """
        CREATE TRIGGER trg_outside_print_explanations_outside_only
        BEFORE INSERT ON outside_print_explanations
        WHEN NOT EXISTS (SELECT 1 FROM watched_prints
                         WHERE watched_prints.id = NEW.watched_print_id AND watched_prints.kind = 'outside')
        BEGIN
            SELECT RAISE(ABORT, 'only an outside print can be explained');
        END
""",
)

_TRIGGERS = (
    *_fixed("watched_prints"),
    *_fixed("outside_print_explanations"),
    _OUTSIDE_ONLY,
    *_fixed("print_watch_events"),
)


def upgrade() -> None:
    t = "watched_prints"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("recorded_at", TIMESTAMP, nullable=False),
        sa.Column("source", sa.String(length=12), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("print_attempt_id", sa.Uuid(), nullable=True),
        sa.Column("outcome", sa.String(length=10), nullable=False),
        sa.Column("printer_name", sa.String(length=200), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("submitted_at", TIMESTAMP, nullable=True),
        sa.Column("windows_user", sa.String(length=200), nullable=True),
        sa.Column("machine", sa.String(length=200), nullable=True),
        sa.Column("document_name", sa.String(length=255), nullable=True),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("copies", sa.Integer(), nullable=True),
        sa.Column("sides", sa.String(length=6), nullable=True),
        sa.Column("paper", sa.String(length=60), nullable=True),
        sa.Column("width_mm", sa.Integer(), nullable=True),
        sa.Column("height_mm", sa.Integer(), nullable=True),
        sa.Column("colour", sa.String(length=12), nullable=False),
        sa.Column("colour_pages", sa.Integer(), nullable=True),
        sa.Column("colour_source", sa.String(length=8), nullable=False),
        sa.Column("signed_in_employee_id", sa.Uuid(), nullable=True),
        sa.Column("estimate_pesewas", sa.Integer(), nullable=True),
        sa.Column("estimate_note", sa.String(length=200), nullable=True),
        sa.Column("service_id", sa.Uuid(), nullable=True),
        sa.Column("price_list_version_id", sa.Uuid(), nullable=True),
        sa.Column("windows_log_record", sa.Integer(), nullable=True),
        sa.CheckConstraint(_in("kind", ("printflow", "outside")), name=op.f(f"ck_{t}_kind_valid")),
        sa.CheckConstraint(_in("source", ("watch", "windows_log")), name=op.f(f"ck_{t}_source_valid")),
        sa.CheckConstraint(_in("outcome", ("printed", "cancelled")), name=op.f(f"ck_{t}_outcome_valid")),
        sa.CheckConstraint("(kind = 'printflow') = (print_attempt_id IS NOT NULL)", name=op.f(f"ck_{t}_printflow_has_attempt")),
        sa.CheckConstraint("length(trim(printer_name)) BETWEEN 1 AND 200", name=op.f(f"ck_{t}_printer_name_length")),
        sa.CheckConstraint("job_id >= 0", name=op.f(f"ck_{t}_job_id_positive")),
        sa.CheckConstraint("windows_user IS NULL OR length(windows_user) <= 200", name=op.f(f"ck_{t}_windows_user_length")),
        sa.CheckConstraint("machine IS NULL OR length(machine) <= 200", name=op.f(f"ck_{t}_machine_length")),
        sa.CheckConstraint("document_name IS NULL OR length(document_name) <= 255", name=op.f(f"ck_{t}_document_name_length")),
        sa.CheckConstraint("pages IS NULL OR pages BETWEEN 0 AND 1000000", name=op.f(f"ck_{t}_pages_range")),
        sa.CheckConstraint("copies IS NULL OR copies BETWEEN 1 AND 10000", name=op.f(f"ck_{t}_copies_range")),
        sa.CheckConstraint("sides IS NULL OR sides IN ('single', 'double')", name=op.f(f"ck_{t}_sides_valid")),
        sa.CheckConstraint("paper IS NULL OR length(paper) <= 60", name=op.f(f"ck_{t}_paper_length")),
        sa.CheckConstraint(
            "(width_mm IS NULL AND height_mm IS NULL) OR (width_mm BETWEEN 10 AND 5000 AND height_mm BETWEEN 10 AND 5000)",
            name=op.f(f"ck_{t}_paper_size_range"),
        ),
        sa.CheckConstraint(_in("colour", ("black_white", "colour", "mixed", "unknown")), name=op.f(f"ck_{t}_colour_valid")),
        sa.CheckConstraint(
            _in("colour_source", ("settings", "driver", "pages", "none")), name=op.f(f"ck_{t}_colour_source_valid")
        ),
        sa.CheckConstraint(
            "colour_pages IS NULL OR (colour_pages >= 0 AND (pages IS NULL OR colour_pages <= pages))",
            name=op.f(f"ck_{t}_colour_pages_range"),
        ),
        sa.CheckConstraint(
            "estimate_pesewas IS NULL OR estimate_pesewas BETWEEN 0 AND 99999999999", name=op.f(f"ck_{t}_estimate_range")
        ),
        sa.CheckConstraint("estimate_note IS NULL OR length(estimate_note) <= 200", name=op.f(f"ck_{t}_estimate_note_length")),
        sa.ForeignKeyConstraint(
            ["print_attempt_id"], ["print_attempts.id"], name=op.f(f"fk_{t}_print_attempt_id_print_attempts"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["signed_in_employee_id"], ["employees.id"], name=op.f(f"fk_{t}_signed_in_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["service_id"], ["services.id"], name=op.f(f"fk_{t}_service_id_services"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["price_list_version_id"],
            ["price_list_versions.id"],
            name=op.f(f"fk_{t}_price_list_version_id_price_list_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
    )
    op.create_index(op.f(f"ix_{t}_signed_in_employee_id"), t, ["signed_in_employee_id"])
    op.create_index("ix_watched_prints_kind_recorded", t, ["kind", "recorded_at"])
    op.create_index("ix_watched_prints_printer_job", t, ["printer_name", "job_id"])
    op.create_index(
        "ux_watched_prints_attempt", t, ["print_attempt_id"], unique=True, sqlite_where=sa.text("print_attempt_id IS NOT NULL")
    )
    op.create_index(
        "ux_watched_prints_log_record",
        t,
        ["windows_log_record"],
        unique=True,
        sqlite_where=sa.text("windows_log_record IS NOT NULL"),
    )

    e = "outside_print_explanations"
    op.create_table(
        e,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("watched_print_id", sa.Uuid(), nullable=False),
        sa.Column("explained_at", TIMESTAMP, nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(length=10), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.CheckConstraint(_in("reason", ("shop_use", "test_page", "order", "other")), name=op.f(f"ck_{e}_reason_valid")),
        sa.CheckConstraint("(reason = 'order') = (order_id IS NOT NULL)", name=op.f(f"ck_{e}_order_for_order_reason")),
        sa.CheckConstraint("note IS NULL OR length(trim(note)) BETWEEN 3 AND 500", name=op.f(f"ck_{e}_note_length")),
        sa.CheckConstraint("reason <> 'other' OR note IS NOT NULL", name=op.f(f"ck_{e}_other_has_note")),
        sa.ForeignKeyConstraint(
            ["watched_print_id"], ["watched_prints.id"], name=op.f(f"fk_{e}_watched_print_id_watched_prints"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"], name=op.f(f"fk_{e}_employee_id_employees"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], name=op.f(f"fk_{e}_order_id_orders"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{e}")),
        sa.UniqueConstraint("watched_print_id", name=op.f(f"uq_{e}_watched_print_id")),
    )
    op.create_index(op.f(f"ix_{e}_employee_id"), e, ["employee_id"])
    op.create_index(op.f(f"ix_{e}_order_id"), e, ["order_id"])

    w = "print_watch_events"
    op.create_table(
        w,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("at", TIMESTAMP, nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("printer_name", sa.String(length=200), nullable=True),
        sa.Column("started_at", TIMESTAMP, nullable=True),
        sa.Column("ended_at", TIMESTAMP, nullable=True),
        sa.Column("detail", sa.String(length=200), nullable=True),
        sa.CheckConstraint(_in("kind", EVENT_KINDS), name=op.f(f"ck_{w}_kind_valid")),
        sa.CheckConstraint("printer_name IS NULL OR length(printer_name) <= 200", name=op.f(f"ck_{w}_printer_name_length")),
        sa.CheckConstraint("detail IS NULL OR length(detail) <= 200", name=op.f(f"ck_{w}_detail_length")),
        sa.CheckConstraint("kind <> 'gap' OR (started_at IS NOT NULL AND ended_at IS NOT NULL)", name=op.f(f"ck_{w}_gap_has_times")),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{w}")),
    )
    op.create_index("ix_print_watch_events_at", w, ["at"])

    for _name, sql in _TRIGGERS:
        op.execute(sql)


def downgrade() -> None:
    # Developer tool only. Once anything was recorded the way back is a
    # restore from the pre-migration backup, never a downgrade.
    used = op.get_bind().execute(
        sa.text(
            "SELECT (SELECT count(*) FROM watched_prints) + (SELECT count(*) FROM outside_print_explanations) "
            "+ (SELECT count(*) FROM print_watch_events)"
        )
    ).scalar()
    if used:
        raise RuntimeError("the print watch has recorded prints or events; refusing to downgrade (restore the backup)")
    for name, _sql in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index("ix_print_watch_events_at", table_name="print_watch_events")
    op.drop_table("print_watch_events")
    op.drop_index(op.f("ix_outside_print_explanations_order_id"), table_name="outside_print_explanations")
    op.drop_index(op.f("ix_outside_print_explanations_employee_id"), table_name="outside_print_explanations")
    op.drop_table("outside_print_explanations")
    for index in ("ux_watched_prints_log_record", "ux_watched_prints_attempt", "ix_watched_prints_printer_job", "ix_watched_prints_kind_recorded"):
        op.drop_index(index, table_name="watched_prints")
    op.drop_index(op.f("ix_watched_prints_signed_in_employee_id"), table_name="watched_prints")
    op.drop_table("watched_prints")
