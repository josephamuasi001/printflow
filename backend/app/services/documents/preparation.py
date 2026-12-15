"""The preparation queue (Phase 7 M2): one document at a time, in the background.

Work to do (oldest first, removed documents skipped):

- ``pending_conversion`` (JPG, PNG, TXT): make the prepared PDF and previews;
  success -> ``ready``, failure -> ``conversion_failed``.
- ``ready`` PDFs without previews: make previews and a separately stored
  prepared copy. A failure leaves the PDF ``ready`` and records the error, so
  it is not retried endlessly.
- Office and RTF files stay ``needs_preparation``: there is no converter.

For each document: the original is first verified against its fingerprint
(a changed or missing original is never converted), then converted in the
separate checking process (isolation.run_preparation) inside a private work
folder. A PDF is copied unchanged after rechecking its fingerprint. Results
are moved into ``prepared`` / ``previews``, the prepared PDF's SHA-256 is
computed, and the row is updated and audited in one transaction. The original
is only ever read.

``PreparationWorker`` runs this in one background thread started by
backend/app/__main__.py; uploads wake it up. Tests call ``prepare_next``.
"""

from __future__ import annotations

import logging
import shutil
import threading
import uuid
from pathlib import Path

from sqlalchemy import or_, select

from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models import document as doc
from backend.app.models.document import Document
from backend.app.services import audit
from backend.app.services.documents import isolation, records, storage

logger = logging.getLogger("printflow.documents")

IDLE_WAIT_SECONDS = 30.0


def _next(database: Database) -> Document | None:
    with database.read() as session:
        return session.scalars(
            select(Document)
            .where(
                Document.removed_at.is_(None),
                or_(
                    Document.status == doc.PENDING_CONVERSION,
                    (Document.status == doc.READY)
                    & Document.preview_pages.is_(None)
                    & Document.preparation_error.is_(None),
                ),
            )
            .order_by(Document.created_at, Document.id)
            .limit(1)
        ).first()


def _finish(
    database: Database,
    document_id: uuid.UUID,
    *,
    status: str | None,
    error: str | None,
    page_count: int | None = None,
    preview_pages: int | None = None,
    prepared: tuple[str, str, int] | None = None,
) -> None:
    with database.transaction() as session:
        row = session.get(Document, document_id, populate_existing=True)
        if row is None:
            return
        if status is not None:
            row.status = status
        row.preparation_error = error
        if preview_pages is not None:
            row.preview_pages = preview_pages
        if page_count is not None:
            row.page_count = page_count
        if prepared is not None:
            row.prepared_key, row.prepared_sha256, row.prepared_size_bytes = prepared
            row.prepared_at = clock.utc_now()
        audit.record(
            session,
            action="document.prepared" if error is None else "document.preparation_failed",
            outcome="success" if error is None else "failure",
            target_type="document",
            target_id=document_id,
            details={"status": row.status, "reason": error, "page_count": row.page_count},
        )


def prepare_next(database: Database, documents_dir: Path) -> uuid.UUID | None:
    """Prepare the next waiting document. Returns its id, or None if none waits."""
    document = _next(database)
    if document is None:
        return None
    converting = document.status == doc.PENDING_CONVERSION
    failed_status = doc.CONVERSION_FAILED if converting else None

    integrity = records._check_file(documents_dir, document)
    if not integrity.ok:
        logger.error("Document %s was not prepared: original %s", document.id, integrity.state)
        _finish(database, document.id, status=failed_status, error=f"original_{integrity.state}")
        return document.id

    encoding = str(records.DocumentView(document, None, None).analysis.get("encoding", ""))
    work = storage.new_work_dir(documents_dir)
    try:
        return _convert(database, documents_dir, document, encoding, work, converting, failed_status)
    except Exception:
        # Never retry the same document in a loop: record the failure.
        logger.exception("Document %s preparation failed unexpectedly", document.id)
        _finish(database, document.id, status=failed_status, error="conversion_error")
        return document.id
    finally:
        storage.remove_tree(work)


def _convert(
    database: Database,
    documents_dir: Path,
    document: Document,
    encoding: str,
    work: Path,
    converting: bool,
    failed_status: str | None,
) -> uuid.UUID:
    source = storage.path_of(documents_dir, document.storage_key)
    result = isolation.run_preparation(source, document.detected_type, encoding, work)
    if not result["ok"]:
        logger.warning("Document %s could not be prepared (%s)", document.id, result["code"])
        _finish(database, document.id, status=failed_status, error=str(result["code"])[:40])
        return document.id
    prepared = None
    if converting or document.detected_type == doc.PDF:
        made = work / "prepared.pdf"
        if converting:
            size, digest = records.fingerprint(made)
        else:
            shutil.copyfile(source, made)
            size, digest = records.fingerprint(made)
            if size != document.size_bytes or digest != document.sha256:
                _finish(database, document.id, status=None, error="original_changed")
                return document.id
        # A file left by a run interrupted before it was recorded (the row has
        # no prepared_key, so nothing refers to it).
        storage.discard(storage.path_of(documents_dir, storage.prepared_key_for(document.id)))
        key = storage.store_prepared(documents_dir, made, document.id)
        prepared = (key, digest, size)
    if result["preview_pages"]:
        storage.replace_previews(documents_dir, work / "previews", document.id)
    _finish(
        database,
        document.id,
        status=doc.READY if converting else None,
        error=None,
        page_count=result["page_count"],
        preview_pages=result["preview_pages"],
        prepared=prepared,
    )
    return document.id


class PreparationWorker:
    """One background thread working through the queue."""

    def __init__(self, database: Database, documents_dir: Path) -> None:
        self._database = database
        self._documents_dir = documents_dir
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="document-preparation", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        # Do not hold up shutdown for a long conversion: the thread is a
        # daemon, its checking process ends with PrintFlow (Tauri job object)
        # and an interrupted document is simply prepared again next time.
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                done = prepare_next(self._database, self._documents_dir)
            except Exception:
                logger.exception("Document preparation failed unexpectedly")
                done = None  # e.g. the database is busy: wait before trying again
            if done is None:
                self._wake.wait(IDLE_WAIT_SECONDS)
                self._wake.clear()
