"""Where document files live on disk.

Layout under ``<data dir>\\documents\\``::

    originals\\ab\\<document id hex>   the uploaded bytes exactly as received.
                                       Marked read-only; never overwritten,
                                       converted in place or renamed.
    incoming\\<random>.part            uploads still arriving or being
                                       checked. Emptied at every startup.

Prepared (converted) PDFs get their own folder in Phase 7 M2, so an
original can never be replaced by a converted file.

File names on disk contain only random ids: the name a file had when it was
uploaded (which may contain a customer's name) is kept in the database only.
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

_STORAGE_KEY = re.compile(r"originals/[0-9a-f]{2}/[0-9a-f]{32}")

# Uploads are refused when the disk would be left with less free space than
# this, so a full disk never stops the database, its write-ahead log or its
# backups from working. A technical safety margin, not a business limit (the
# portal's own floor is an open owner's decision).
MIN_FREE_BYTES_AFTER_UPLOAD = 1024 * 1024 * 1024  # 1 GiB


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


def check_free_space(documents_dir: Path, needed_bytes: int) -> None:
    ensure_folders(documents_dir)
    free = shutil.disk_usage(documents_dir).free
    if free - needed_bytes < MIN_FREE_BYTES_AFTER_UPLOAD:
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
