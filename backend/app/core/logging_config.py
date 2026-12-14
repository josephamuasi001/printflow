"""Logging setup.

All log output goes to stderr and to a rotating file in <data_dir>/logs.
stdout is reserved for the single startup handshake line that Tauri reads, so
nothing in this module ever writes to stdout.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE_NAME = "backend.log"
MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB per file
LOG_BACKUP_COUNT = 5  # keep backend.log + backend.log.1..5 (30 MB max)
LOG_FORMAT = "%(asctime)s %(levelname)-8s [%(name)s] %(message)s"

REDACTED = "[REDACTED]"


class SecretRedactionFilter(logging.Filter):
    """Replace known secrets in log records before they are written.

    The code never logs the token on purpose. This filter is a second line of
    defence in case a future change (or a third-party library) accidentally
    includes it in a message or exception.
    """

    def __init__(self, secrets: list[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        message = record.getMessage()
        redacted = message
        for secret in self._secrets:
            redacted = redacted.replace(secret, REDACTED)
        if redacted != message:
            # Freeze the cleaned message so formatters can't rebuild the
            # original from record.args.
            record.msg = redacted
            record.args = None
        if record.exc_info and not record.exc_text:
            # Format the traceback now so it can be redacted too.
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            for secret in self._secrets:
                record.exc_text = record.exc_text.replace(secret, REDACTED)
            record.exc_info = None
        return True


def setup_logging(log_dir: Path, level: str, secrets: list[str]) -> Path:
    """Configure the root logger. Returns the path of the log file."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILE_NAME

    formatter = logging.Formatter(LOG_FORMAT)
    redaction = SecretRedactionFilter(secrets)

    file_handler = RotatingFileHandler(
        log_file, maxBytes=MAX_LOG_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8"
    )
    stderr_handler = logging.StreamHandler(sys.stderr)

    root = logging.getLogger()
    # Remove handlers from any earlier call (tests call this more than once).
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    for handler in (file_handler, stderr_handler):
        handler.setFormatter(formatter)
        handler.addFilter(redaction)
        root.addHandler(handler)
    root.setLevel(level)

    # Uvicorn's access log would duplicate our request log. It is disabled in
    # __main__ as well; silencing the logger here makes that certain.
    logging.getLogger("uvicorn.access").disabled = True
    return log_file
