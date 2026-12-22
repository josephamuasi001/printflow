"""Where document files live on disk.

Layout under ``<data dir>\\documents\\``::

    originals\\ab\\<document id hex>   the uploaded bytes exactly as received.
                                       Marked read-only; never overwritten,
                                       converted in place or renamed.
    incoming\\<random>.part            uploads still arriving or being
                                       checked. Emptied at every startup.

    prepared\\ab\\<id>.pdf              print-ready PDF made by PrintFlow (M2),
                                       read-only; never in ``originals``.
    previews\\ab\\<id>\\<n>.png         page previews (M2); replaced when a
                                       document is prepared again.
    work\\<random>\\                     preparation in progress. Emptied at
                                       every startup.
    portal\\<item id hex>               a file in a customer's portal request
                                       that is not submitted yet (M3). Moved
                                       into ``originals`` at submission;
                                       deleted when the draft expires.
    working\\<id hex>\\<order>-line<n>.docx
                                       staff's editable copy of an Office or
                                       RTF original (Portal P3), opened in
                                       Word/Excel/PowerPoint by the desktop
                                       app. Made once and never overwritten
                                       (it holds staff's edits); the original
                                       is only ever read.

File names on disk contain only random ids (working copies: the order number
and line): the name a file had when it was uploaded (which may contain a
customer's name) is kept in the database only.
The folder ``ab`` is the last two hex digits of the id (the random part of a
UUIDv7), which spreads files over 256 folders.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import stat
import uuid
from pathlib import Path

logger = logging.getLogger("printflow.documents")

ORIGINALS = "originals"
INCOMING = "incoming"
PREPARED = "prepared"
PREVIEWS = "previews"
WORK = "work"
PORTAL = "portal"
WORKING = "working"

# A working copy's name: the order number, the line and the type's extension
# (the desktop app checks the same form before opening it).
_WORKING_NAME = re.compile(r"PF-[0-9]{4}-[A-Z]{4}-[0-9]{6}(-line[0-9]{1,4})?\.(doc|docx|xls|xlsx|ppt|pptx|rtf)")

_STORAGE_KEY = re.compile(r"originals/[0-9a-f]{2}/[0-9a-f]{32}|prepared/[0-9a-f]{2}/[0-9a-f]{32}\.pdf")

# Uploads are refused when the disk would be left with less free space than
# this, so a full disk never stops the database, its write-ahead log or its
# backups from working. A technical safety margin, not a business limit.
MIN_FREE_BYTES_AFTER_UPLOAD = 1024 * 1024 * 1024  # 1 GiB
# Customer portal uploads stop earlier (owner's decision, Phase 7 M3): staff
# uploads keep working when customers can no longer upload.
PORTAL_MIN_FREE_BYTES = 5 * 1024 * 1024 * 1024  # 5 GiB


class StorageError(RuntimeError):
    """A document file is not where (or what) the database says."""


class DiskFullError(Exception):
    """Not enough free disk space for this upload."""


def originals_dir(documents_dir: Path) -> Path:
    return documents_dir / ORIGINALS


def incoming_dir(documents_dir: Path) -> Path:
    return documents_dir / INCOMING


def ensure_folders(documents_dir: Path) -> None:
    originals_dir(documents_dir).mkdir(parents=True, exist_ok=True)
    incoming_dir(documents_dir).mkdir(parents=True, exist_ok=True)


def storage_key_for(document_id: uuid.UUID) -> str:
    digits = document_id.hex
    return f"{ORIGINALS}/{digits[-2:]}/{digits}"


def path_of(documents_dir: Path, storage_key: str) -> Path:
    """The file for ``storage_key``. Only keys in the exact expected form are
    accepted, so a damaged or edited database row can never point outside
    the documents folder (e.g. "../../Windows/...")."""
    if not _STORAGE_KEY.fullmatch(storage_key):
        raise StorageError("invalid storage key")
    return documents_dir.joinpath(*storage_key.split("/"))


def new_incoming_path(documents_dir: Path) -> Path:
    ensure_folders(documents_dir)
    return incoming_dir(documents_dir) / f"{secrets.token_hex(16)}.part"


def check_free_space(documents_dir: Path, needed_bytes: int, *, keep_free: int | None = None) -> None:
    """``keep_free``: the floor to keep (default: MIN_FREE_BYTES_AFTER_UPLOAD)."""
    ensure_folders(documents_dir)
    floor = MIN_FREE_BYTES_AFTER_UPLOAD if keep_free is None else keep_free
    free = shutil.disk_usage(documents_dir).free
    if free - needed_bytes < floor:
        raise DiskFullError()


def _make_writable(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    except FileNotFoundError:
        pass


def discard(path: Path) -> None:
    """Delete a temporary or never-recorded file; quietly if already gone."""
    _make_writable(path)
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def store_original(documents_dir: Path, received: Path, document_id: uuid.UUID) -> str:
    """Move a checked upload into ``originals`` and make it read-only.

    ``os.replace`` within one folder tree on one disk is a rename: the file
    appears complete or not at all. The target must not exist; an original
    is never overwritten.
    """
    key = storage_key_for(document_id)
    target = path_of(documents_dir, key)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise StorageError("a stored original already uses this id")
    os.replace(received, target)
    # Windows: sets the read-only attribute, so ordinary programs (and
    # PrintFlow itself) cannot change the original by accident.
    os.chmod(target, stat.S_IREAD)
    return key


def clean_incoming(documents_dir: Path) -> int:
    """Startup: delete uploads left behind by a crash or power cut.

    Only plain files directly inside ``incoming`` are touched. Returns how
    many were deleted. Never touches ``originals``.
    """
    folder = incoming_dir(documents_dir)
    if not folder.is_dir():
        ensure_folders(documents_dir)
        return 0
    removed = 0
    for entry in folder.iterdir():
        if entry.is_file() and not entry.is_symlink():
            try:
                discard(entry)
                removed += 1
            except OSError:
                logger.warning("Could not delete an abandoned upload in the incoming folder")
    ensure_folders(documents_dir)
    if removed:
        logger.info("Deleted %d abandoned upload(s) from the incoming folder", removed)
    return removed


# --- Phase 7 M2: prepared PDFs, previews, work folders ------------------------------------------


def prepared_key_for(document_id: uuid.UUID) -> str:
    digits = document_id.hex
    return f"{PREPARED}/{digits[-2:]}/{digits}.pdf"


def previews_dir(documents_dir: Path, document_id: uuid.UUID) -> Path:
    digits = document_id.hex
    return documents_dir / PREVIEWS / digits[-2:] / digits


def preview_path(documents_dir: Path, document_id: uuid.UUID, page: int) -> Path:
    return previews_dir(documents_dir, document_id) / f"{int(page)}.png"


def new_work_dir(documents_dir: Path) -> Path:
    folder = documents_dir / WORK / secrets.token_hex(16)
    folder.mkdir(parents=True)
    return folder


def remove_tree(folder: Path) -> None:
    def _retry_writable(function, path, _excinfo):  # type: ignore[no-untyped-def]
        _make_writable(Path(path))
        function(path)

    if folder.exists():
        shutil.rmtree(folder, onexc=_retry_writable)


def store_prepared(documents_dir: Path, made: Path, document_id: uuid.UUID) -> str:
    """Move a prepared PDF into ``prepared`` (read-only, never overwritten)."""
    key = prepared_key_for(document_id)
    target = path_of(documents_dir, key)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise StorageError("a prepared file already uses this id")
    os.replace(made, target)
    os.chmod(target, stat.S_IREAD)
    return key


def replace_previews(documents_dir: Path, made: Path, document_id: uuid.UUID) -> None:
    target = previews_dir(documents_dir, document_id)
    remove_tree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(made, target)


def clean_work(documents_dir: Path) -> None:
    """Startup: delete preparation work left by a crash."""
    remove_tree(documents_dir / WORK)


# --- Portal P3: staff's working copies of Office files -----------------------------------------


def working_dir(documents_dir: Path, document_id: uuid.UUID) -> Path:
    return documents_dir / WORKING / document_id.hex


def existing_working_copy(documents_dir: Path, document_id: uuid.UUID) -> Path | None:
    """The working copy made earlier for this document, if any (whatever
    line it was named after then: staff's edits are in that file)."""
    folder = working_dir(documents_dir, document_id)
    if not folder.is_dir():
        return None
    for entry in sorted(folder.iterdir()):
        if entry.is_file() and not entry.is_symlink() and _WORKING_NAME.fullmatch(entry.name):
            return entry
    return None


def make_working_copy(source: Path, documents_dir: Path, document_id: uuid.UUID, name: str) -> Path:
    """Copy an original into its working folder as an ordinary, writable
    file. Never overwrites: an existing file with this name is an error."""
    if not _WORKING_NAME.fullmatch(name):
        raise StorageError("invalid working copy name")
    folder = working_dir(documents_dir, document_id)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    try:
        with source.open("rb") as reader, target.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
    except FileExistsError:
        raise StorageError("a working copy already uses this name") from None
    except BaseException:
        discard(target)
        raise
    return target


# --- Phase 7 M3: customer portal drafts -------------------------------------------------------


def portal_draft_path(documents_dir: Path, item_id: uuid.UUID) -> Path:
    folder = documents_dir / PORTAL
    folder.mkdir(parents=True, exist_ok=True)
    return folder / item_id.hex


PORTAL_THUMBNAILS = "portal-thumbnails"


def portal_thumbnail_path(documents_dir: Path, item_id: uuid.UUID) -> Path:
    """D1: the small first-page picture of a customer's draft file."""
    folder = documents_dir / PORTAL_THUMBNAILS
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{item_id.hex}.png"


def clean_portal_drafts(documents_dir: Path, keep: set[uuid.UUID]) -> int:
    """Delete draft files whose item no longer exists (``keep``: the ids of
    items in drafts). Only plain files named by an id hex are touched."""
    folder = documents_dir / PORTAL
    if not folder.is_dir():
        return 0
    wanted = {item_id.hex for item_id in keep}
    removed = 0
    for entry in folder.iterdir():
        if entry.is_file() and not entry.is_symlink() and re.fullmatch(r"[0-9a-f]{32}", entry.name):
            if entry.name not in wanted:
                try:
                    discard(entry)
                    removed += 1
                except OSError:
                    logger.warning("Could not delete an abandoned portal file")
    thumbs = documents_dir / PORTAL_THUMBNAILS
    if thumbs.is_dir():
        for entry in thumbs.iterdir():
            if entry.is_file() and not entry.is_symlink() and re.fullmatch(r"[0-9a-f]{32}\.png", entry.name):
                if entry.name[:32] not in wanted:
                    try:
                        discard(entry)
                    except OSError:
                        logger.warning("Could not delete an old portal picture")
    return removed
