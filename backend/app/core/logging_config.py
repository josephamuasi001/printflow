"""Logging setup.

All log output goes to stderr and to a rotating file in <data_dir>/logs.
stdout is reserved for the single startup handshake line that Tauri reads, so
nothing in this module ever writes to stdout.
"""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE_NAME = "backend.log"
MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB per file
LOG_BACKUP_COUNT = 5  # keep backend.log + backend.log.1..5 (30 MB max)
LOG_FORMAT = "%(asctime)s %(levelname)-8s [%(name)s] %(message)s"

REDACTED = "[REDACTED]"

# Shapes of secrets that are created while the app runs, so they cannot be
# listed in advance like the API token:
# - 64 hex characters: session tokens and their SHA-256 hashes (and the API
#   token). Record ids are 32 hex characters, so they are not affected.
# - scrypt$...: stored password and recovery-code hashes.
# - XXXXX-XXXXX-XXXXX-XXXXX: the owner recovery code.
SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])"),
    re.compile(r"scrypt\$[^\s'\",)]+"),
    re.compile(r"(?<![0-9A-Za-z])[0-9A-Z]{5}(?:-[0-9A-Z]{5}){3}(?![0-9A-Za-z])"),
)


class SecretRedactionFilter(logging.Filter):
    """Replace secrets in log records before they are written.

    The code never logs secrets on purpose. This filter is a second line of
    defence in case a future change (or a third-party library) accidentally
    includes one in a message or exception. It removes the exact values it
    was given (the API token) and anything shaped like a session token,
    token hash, password hash or recovery code (``SECRET_PATTERNS``).
    Passwords themselves have no recognisable shape; they are kept out of
    logs by never being logged (they travel as pydantic ``SecretStr``).
    """

    def __init__(self, secrets: list[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s]

    def _redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        for pattern in SECRET_PATTERNS:
            text = pattern.sub(REDACTED, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = self._redact(message)
        if redacted != message:
            # Freeze the cleaned message so formatters can't rebuild the
            # original from record.args.
            record.msg = redacted
            record.args = None
        if record.exc_info and not record.exc_text:
            # Format the traceback now so it can be redacted too.
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = self._redact(record.exc_text)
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
    # SQLAlchemy can log SQL statements WITH their parameters (token hashes,
    # password hashes) if its loggers reach INFO. Never let them, whatever
    # PRINTFLOW_LOG_LEVEL is.
    for name in ("sqlalchemy.engine", "sqlalchemy.pool", "sqlalchemy.orm"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # httpx/httpcore log every request's full URL, query string included (e.g.
    # a customer search by phone number) at INFO/DEBUG. PrintFlow makes no
    # outgoing HTTP requests today; this keeps it that way if one is added.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return log_file
