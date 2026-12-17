"""documents: one uploaded file (Phase 7).

The file's bytes live on disk under ``documents\\originals\\`` (see
backend/app/services/documents/storage.py), named only by the document's id.
This row records what the file is and where it is:

- ``original_name``   the name the file had when uploaded. Shown to staff;
                      never written to logs, the audit log or file paths.
- ``detected_type``   what the CONTENT is (pdf, jpeg, png, docx, xlsx, pptx,
                      doc, xls, ppt, rtf, txt), decided by inspecting the
                      bytes, never by trusting the name or the browser.
- ``size_bytes``, ``sha256``  the exact size and SHA-256 fingerprint of the
                      bytes received; the integrity check compares the file
                      on disk with them.
- ``storage_key``     where the original is, relative to the documents
                      folder ("originals/ab/<id hex>").
- ``status``          ``ready``               a valid PDF (Phase 8 also prepares a separate print copy)
                      ``pending_conversion``  an image or text file that
                                              PrintFlow will turn into a PDF
                                              itself (Phase 7 M2)
                      ``needs_preparation``   Word, Excel, PowerPoint or RTF:
                                              kept safely, but staff prepare
                                              the PDF (no converter installed,
                                              owner's decision)
                      ``conversion_failed``   automatic preparation failed
                                              (staff may retry or prepare
                                              the file themselves)
- ``page_count``      known for PDFs; empty until known for other types.
- ``analysis``        JSON facts found while checking the file, e.g. page
                      sizes in mm, image size in pixels, text encoding.
- ``prepared_*``      the print-ready PDF made by PrintFlow (Phase 7 M2) for
                      images and text files; Phase 8 also stores PDFs as
                      unchanged copies separate from the original, each with
                      its own fingerprint. Empty for unprepared Office files.
                      Once recorded it never changes (trigger).
- ``preview_pages``   how many PNG page previews exist (the first pages).
- ``preparation_error``  why automatic preparation failed (an error code).
- ``source``          ``staff`` (uploaded in PrintFlow) or ``portal``
                      (customer upload portal, Phase 7 M3). A staff upload
                      always belongs to an order and records who uploaded it.
                      A portal document has ``submission_id`` (its request)
                      and gets its order once staff accept the request.
- ``order_line_id``   the line of its own order that says how the file is
                      printed (Phase 12 M5, migration 0014). Required for
                      new staff uploads; a portal file gets the line made
                      from it. Files older than 0014 stay unlinked (nothing
                      is guessed) until staff choose a line. A link can be
                      moved to another active line of the same order, never
                      cleared, and never changes once the file is removed
                      (triggers).

Documents are never deleted: staff REMOVE one (who, when, why) and it
disappears from the order. The file stays on disk until a retention rule is
decided (owner's decision pending). Two triggers (migration 0007) refuse
DELETE and any change to the facts above; like the other protected tables,
they are not absolute protection against someone with direct access to the
database file.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime, UUIDType

DOCUMENT_TRIGGERS: frozenset[str] = frozenset(
    {
        "trg_documents_no_delete",
        "trg_documents_facts_fixed",
        # Phase 12 M5 (migration 0014): a link only to a line of the same order.
        "trg_documents_line_same_order_insert",
        "trg_documents_line_same_order_update",
    }
)

# Detected types (what the content is).
PDF = "pdf"
JPEG = "jpeg"
PNG = "png"
DOCX = "docx"
XLSX = "xlsx"
PPTX = "pptx"
DOC = "doc"
XLS = "xls"
PPT = "ppt"
RTF = "rtf"
TXT = "txt"
DOCUMENT_TYPES = (PDF, JPEG, PNG, DOCX, XLSX, PPTX, DOC, XLS, PPT, RTF, TXT)

TYPE_LABELS = {
    PDF: "PDF",
    JPEG: "JPEG image",
    PNG: "PNG image",
    DOCX: "Word document",
    XLSX: "Excel workbook",
    PPTX: "PowerPoint presentation",
    DOC: "Word 97-2003 document",
    XLS: "Excel 97-2003 workbook",
    PPT: "PowerPoint 97-2003 presentation",
    RTF: "Rich Text document",
    TXT: "Text file",
}

# Statuses.
READY = "ready"
PENDING_CONVERSION = "pending_conversion"
NEEDS_PREPARATION = "needs_preparation"
CONVERSION_FAILED = "conversion_failed"
DOCUMENT_STATUSES = (READY, PENDING_CONVERSION, NEEDS_PREPARATION, CONVERSION_FAILED)

STATUS_LABELS = {
    READY: "Ready",
    PENDING_CONVERSION: "Waiting for conversion",
    NEEDS_PREPARATION: "Staff must prepare",
    CONVERSION_FAILED: "Preparation failed",
}

SOURCE_STAFF = "staff"
SOURCE_PORTAL = "portal"

# 100 MB per file (owner's decision, Phase 7 plan).
MAX_FILE_BYTES = 100 * 1024 * 1024

ORIGINAL_NAME_MAX_LENGTH = 255
REMOVAL_REASON_MIN_LENGTH = 3
REMOVAL_REASON_MAX_LENGTH = 500
STORAGE_KEY_MAX_LENGTH = 80


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


class Document(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(f"detected_type IN ({_in(DOCUMENT_TYPES)})", name="detected_type_valid"),
        CheckConstraint(f"status IN ({_in(DOCUMENT_STATUSES)})", name="status_valid"),
        CheckConstraint("source IN ('staff', 'portal')", name="source_valid"),
        CheckConstraint(
            "source <> 'staff' OR (order_id IS NOT NULL AND uploaded_by_employee_id IS NOT NULL)",
            name="staff_upload_has_order_and_employee",
        ),
        CheckConstraint(f"size_bytes BETWEEN 1 AND {MAX_FILE_BYTES}", name="size_range"),
        CheckConstraint("length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'", name="sha256_is_hex"),
        CheckConstraint(
            "length(trim(original_name)) >= 1 AND length(original_name) <= 255", name="original_name_given"
        ),
        CheckConstraint("page_count IS NULL OR page_count >= 1", name="page_count_positive"),
        CheckConstraint("analysis IS NULL OR json_valid(analysis)", name="analysis_is_json"),
        CheckConstraint(
            "(removed_at IS NULL AND removed_by_employee_id IS NULL AND removal_reason IS NULL) OR "
            "(removed_at IS NOT NULL AND removed_by_employee_id IS NOT NULL AND length(trim(removal_reason)) >= 3)",
            name="removal_fields_together",
        ),
    )

    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    original_name: Mapped[str] = mapped_column(String(ORIGINAL_NAME_MAX_LENGTH), nullable=False)
    detected_type: Mapped[str] = mapped_column(String(10), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(STORAGE_KEY_MAX_LENGTH), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    analysis: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    removed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    removed_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    removal_reason: Mapped[str | None] = mapped_column(String(REMOVAL_REASON_MAX_LENGTH), nullable=True)
    # Phase 7 M2 (migration 0008)
    prepared_key: Mapped[str | None] = mapped_column(String(STORAGE_KEY_MAX_LENGTH), nullable=True)
    prepared_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prepared_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prepared_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    preview_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preparation_error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Phase 7 M3 (migration 0009): the portal request it came from (set once).
    submission_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("portal_submissions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    order_line_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("order_lines.id", ondelete="RESTRICT"), nullable=True, index=True
    )

    @property
    def is_removed(self) -> bool:
        return self.removed_at is not None
