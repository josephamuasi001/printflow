"""P5: Word, Excel, PowerPoint and RTF files are counted before the customer sends.

When a customer adds one of these files to their request, the shop PC's
Microsoft Office converts a COPY of it to PDF (office.py, the same safe
conversion as R2: macros off, time limit, its own Office instance closed) and
the PDF's pages are counted like any PDF (in the separate checking process).
The file is then priced with the customer's choices, so the price is known
before they press Send.

- One file at a time, by the background preparation worker (which also
  converts the files of open orders); at most COUNT_LIMIT files per request.
- The customer's original is never changed; the PDF made here only counts the
  pages and is thrown away. After sending, the order keeps the original and
  its own converted PDF (R2), so staff have both and can still edit before
  printing.
- If Office is missing or the conversion fails, the file is priced by the
  shop as before (P2); the customer sees why.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from sqlalchemy import select

from backend.app.db.session import Database
from backend.app.models import portal as portal_model
from backend.app.models.portal import PortalSubmission, PortalSubmissionItem
from backend.app.services.documents import isolation, office, records, storage

logger = logging.getLogger("printflow.portal")

COUNTING = "counting_pages"
COUNT_LIMIT = 10  # owner's decision (P5)


def countable(detected_type: str) -> bool:
    return office.ENABLED and detected_type in office.APP_FOR_TYPE


def _next(database: Database) -> PortalSubmissionItem | None:
    with database.read() as session:
        return session.scalar(
            select(PortalSubmissionItem)
            .join(PortalSubmission, PortalSubmission.id == PortalSubmissionItem.submission_id)
            .where(
                PortalSubmission.status == portal_model.DRAFT,
                PortalSubmissionItem.unpriced_reason == COUNTING,
                PortalSubmissionItem.page_count.is_(None),
            )
            .order_by(PortalSubmissionItem.created_at, PortalSubmissionItem.id)
            .limit(1)
        )


def count_next(database: Database, documents_dir: Path) -> uuid.UUID | None:
    """Count the pages of the next waiting draft file. Returns its id, or None."""
    from backend.app.services.portal import requests as portal_requests  # requests imports this module

    item = _next(database)
    if item is None:
        return None
    work = storage.new_work_dir(documents_dir)
    pages: int | None = None
    try:
        source = storage.portal_draft_path(documents_dir, item.id)
        made = office.convert(source, item.detected_type, work / "office")
        if made["ok"]:
            checked = work / "checked"
            checked.mkdir()
            result = isolation.run_preparation(made["pdf"], "pdf", "", checked)
            count = result.get("page_count")
            if result.get("ok") and isinstance(count, int) and 1 <= count <= records.MAX_PAGE_COUNT:
                pages = count
                # D1: the first page as a small picture, from the PDF Office made.
                isolation.run_thumbnail(made["pdf"], "pdf", storage.portal_thumbnail_path(documents_dir, item.id))
        else:
            logger.info("A customer's draft file was not counted by Office (%s)", made.get("code"))
    except Exception:
        logger.exception("Counting a customer's draft file failed unexpectedly")
    finally:
        storage.remove_tree(work)
    portal_requests.finish_counting(database, item.id, pages)
    return item.id
