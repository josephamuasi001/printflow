"""The print watch (V-series, migration 0020): every print on this PC's queues.

Owner's request: nobody can print outside PrintFlow without it being noted.
PrintFlow watches the Windows print queues and keeps one row per print job
it saw: its own prints (matched to their print attempt) and every other print
("outside"), with the file name, pages, copies, colour, paper and an
estimated price. The rows are never changed or deleted. The Owner/Admin can
explain an outside print once (``outside_print_explanations``), and the watch
notes when it was not watching or was interfered with (``print_watch_events``).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType

PRINT_WATCH_TRIGGERS = {
    "watched_prints": frozenset({"trg_watched_prints_no_update", "trg_watched_prints_no_delete"}),
    "outside_print_explanations": frozenset(
        {"trg_outside_print_explanations_no_update", "trg_outside_print_explanations_no_delete", "trg_outside_print_explanations_outside_only"}
    ),
    "print_watch_events": frozenset({"trg_print_watch_events_no_update", "trg_print_watch_events_no_delete"}),
}

KIND_PRINTFLOW = "printflow"
KIND_OUTSIDE = "outside"
SOURCE_WATCH = "watch"  # seen in the queue while PrintFlow was running
SOURCE_WINDOWS_LOG = "windows_log"  # read later from Windows' own print log (V3)
OUTCOME_PRINTED = "printed"
OUTCOME_CANCELLED = "cancelled"
COLOURS = ("black_white", "colour", "mixed", "unknown")
# Where the colour came from: the job's print settings, the printer driver's
# own settings, the printed pages themselves, or nowhere.
COLOUR_SOURCES = ("settings", "driver", "pages", "none")
EXPLANATIONS = ("shop_use", "test_page", "order", "other")
EVENT_WATCH_STARTED = "watch_started"
EVENT_WATCH_STOPPED = "watch_stopped"
EVENT_GAP = "gap"  # nothing was watching between started_at and ended_at
EVENT_WINDOWS_LOG_OFF = "windows_log_off"
EVENT_WINDOWS_LOG_CLEARED = "windows_log_cleared"
EVENT_KEEP_JOBS_OFF = "keep_jobs_off"
EVENT_SPOOLER_UNREACHABLE = "spooler_unreachable"
EVENT_SETUP_DONE = "setup_done"
EVENT_KINDS = (
    EVENT_WATCH_STARTED,
    EVENT_WATCH_STOPPED,
    EVENT_GAP,
    EVENT_WINDOWS_LOG_OFF,
    EVENT_WINDOWS_LOG_CLEARED,
    EVENT_KEEP_JOBS_OFF,
    EVENT_SPOOLER_UNREACHABLE,
    EVENT_SETUP_DONE,
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class WatchedPrint(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "watched_prints"
    __table_args__ = (
        CheckConstraint(_in("kind", (KIND_PRINTFLOW, KIND_OUTSIDE)), name="kind_valid"),
        CheckConstraint(_in("source", (SOURCE_WATCH, SOURCE_WINDOWS_LOG)), name="source_valid"),
        CheckConstraint(_in("outcome", (OUTCOME_PRINTED, OUTCOME_CANCELLED)), name="outcome_valid"),
        CheckConstraint(
            "(kind = 'printflow') = (print_attempt_id IS NOT NULL)", name="printflow_has_attempt"
        ),
        CheckConstraint("length(trim(printer_name)) BETWEEN 1 AND 200", name="printer_name_length"),
        CheckConstraint("job_id >= 0", name="job_id_positive"),
        CheckConstraint("windows_user IS NULL OR length(windows_user) <= 200", name="windows_user_length"),
        CheckConstraint("machine IS NULL OR length(machine) <= 200", name="machine_length"),
        CheckConstraint("document_name IS NULL OR length(document_name) <= 255", name="document_name_length"),
        CheckConstraint("pages IS NULL OR pages BETWEEN 0 AND 1000000", name="pages_range"),
        CheckConstraint("copies IS NULL OR copies BETWEEN 1 AND 10000", name="copies_range"),
        CheckConstraint("sides IS NULL OR sides IN ('single', 'double')", name="sides_valid"),
        CheckConstraint("paper IS NULL OR length(paper) <= 60", name="paper_length"),
        CheckConstraint(
            "(width_mm IS NULL AND height_mm IS NULL) OR (width_mm BETWEEN 10 AND 5000 AND height_mm BETWEEN 10 AND 5000)",
            name="paper_size_range",
        ),
        CheckConstraint(_in("colour", COLOURS), name="colour_valid"),
        CheckConstraint(_in("colour_source", COLOUR_SOURCES), name="colour_source_valid"),
        CheckConstraint(
            "colour_pages IS NULL OR (colour_pages >= 0 AND (pages IS NULL OR colour_pages <= pages))",
            name="colour_pages_range",
        ),
        CheckConstraint("estimate_pesewas IS NULL OR estimate_pesewas BETWEEN 0 AND 99999999999", name="estimate_range"),
        CheckConstraint("estimate_note IS NULL OR length(estimate_note) <= 200", name="estimate_note_length"),
        Index("ux_watched_prints_attempt", "print_attempt_id", unique=True, sqlite_where=text("print_attempt_id IS NOT NULL")),
        Index("ux_watched_prints_log_record", "windows_log_record", unique=True, sqlite_where=text("windows_log_record IS NOT NULL")),
        Index("ix_watched_prints_kind_recorded", "kind", "recorded_at"),
        Index("ix_watched_prints_printer_job", "printer_name", "job_id"),
    )

    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    source: Mapped[str] = mapped_column(String(12), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    print_attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("print_attempts.id", ondelete="RESTRICT"), nullable=True
    )
    outcome: Mapped[str] = mapped_column(String(10), nullable=False)
    printer_name: Mapped[str] = mapped_column(String(200), nullable=False)
    job_id: Mapped[int] = mapped_column(Integer, nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    windows_user: Mapped[str | None] = mapped_column(String(200), nullable=True)
    machine: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # A customer's file name: shown to the Owner/Admin only, never logged.
    document_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)  # pages of one copy
    copies: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sides: Mapped[str | None] = mapped_column(String(6), nullable=True)
    paper: Mapped[str | None] = mapped_column(String(60), nullable=True)
    width_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    colour: Mapped[str] = mapped_column(String(12), nullable=False)
    colour_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    colour_source: Mapped[str] = mapped_column(String(8), nullable=False)
    # Whoever was signed in to PrintFlow at that moment (may be nobody).
    signed_in_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    # What it would have cost at the counter (the current price list); null
    # with a note when it cannot be priced.
    estimate_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    estimate_note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), nullable=True
    )
    price_list_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("price_list_versions.id", ondelete="RESTRICT"), nullable=True
    )
    # V3: the Windows log's record number, so a print read from the log is
    # recorded once.
    windows_log_record: Mapped[int | None] = mapped_column(Integer, nullable=True)


class OutsidePrintExplanation(UUIDPrimaryKeyMixin, Base):
    """The Owner/Admin's explanation of one outside print (once, never changed)."""

    __tablename__ = "outside_print_explanations"
    __table_args__ = (
        CheckConstraint(_in("reason", EXPLANATIONS), name="reason_valid"),
        CheckConstraint("(reason = 'order') = (order_id IS NOT NULL)", name="order_for_order_reason"),
        CheckConstraint("note IS NULL OR length(trim(note)) BETWEEN 3 AND 500", name="note_length"),
        CheckConstraint("reason <> 'other' OR note IS NOT NULL", name="other_has_note"),
    )

    watched_print_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("watched_prints.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    explained_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    reason: Mapped[str] = mapped_column(String(10), nullable=False)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)


class PrintWatchEvent(UUIDPrimaryKeyMixin, Base):
    """Started/stopped, gaps nobody was watching, and interference."""

    __tablename__ = "print_watch_events"
    __table_args__ = (
        CheckConstraint(_in("kind", EVENT_KINDS), name="kind_valid"),
        CheckConstraint("printer_name IS NULL OR length(printer_name) <= 200", name="printer_name_length"),
        CheckConstraint("detail IS NULL OR length(detail) <= 200", name="detail_length"),
        CheckConstraint("kind <> 'gap' OR (started_at IS NOT NULL AND ended_at IS NOT NULL)", name="gap_has_times"),
        Index("ix_print_watch_events_at", "at"),
    )

    at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    printer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    detail: Mapped[str | None] = mapped_column(String(200), nullable=True)
