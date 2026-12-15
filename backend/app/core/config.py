"""Backend settings.

Settings come from environment variables that Tauri sets when it starts the
backend. Everything has a safe default, so the backend can also be started by
hand during development.

The API token is deliberately NOT a setting: it is read from stdin at startup
(see ``backend/app/__main__.py``) so it never appears in the environment, on the
command line, or in any file.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

# Tauri's identifier from src-tauri/tauri.conf.json. Tauri's
# app_local_data_dir() on Windows is %LOCALAPPDATA%\<identifier>, so using the
# same name keeps the backend's default location identical to Tauri's.
#
# Local (not Roaming) AppData: the database, documents and backups are large,
# constantly changing files. Roaming profiles may copy %APPDATA% between
# machines at log-on/log-off, which is wrong for a live SQLite database.
APP_IDENTIFIER = "com.printflow.app"

DATABASE_FILE_NAME = "printflow.db"

# The backend only ever listens on IPv4 loopback in Version 1.
LOOPBACK_HOST = "127.0.0.1"

# Origins the PrintFlow window loads from. Production uses Tauri's custom
# protocol; development uses the Vite dev server (see vite.config.ts).
PRODUCTION_ORIGINS: tuple[str, ...] = ("http://tauri.localhost", "tauri://localhost")
DEVELOPMENT_ORIGINS: tuple[str, ...] = ("http://localhost:1420",)

Environment = Literal["development", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


def default_data_dir(environ: Mapping[str, str] | None = None) -> Path:
    """Return %LOCALAPPDATA%\\com.printflow.app (Tauri's app_local_data_dir())."""
    env = os.environ if environ is None else environ
    local_appdata = env.get("LOCALAPPDATA")
    base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
    return base / APP_IDENTIFIER


class Settings(BaseModel):
    """Validated, immutable backend configuration."""

    model_config = ConfigDict(frozen=True)

    environment: Environment = "production"
    data_dir: Path
    log_level: LogLevel = "INFO"

    @field_validator("data_dir")
    @classmethod
    def _data_dir_must_be_absolute(cls, value: Path) -> Path:
        # A relative path would depend on whatever folder the process happened
        # to start in, which could be the installation directory.
        if not value.is_absolute():
            raise ValueError("data_dir must be an absolute path")
        return value

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def database_dir(self) -> Path:
        return self.data_dir / "data"

    @property
    def database_path(self) -> Path:
        return self.database_dir / DATABASE_FILE_NAME

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def documents_dir(self) -> Path:
        """Uploaded files (Phase 7); layout in backend/app/services/documents/storage.py."""
        return self.data_dir / "documents"

    @property
    def allowed_origins(self) -> list[str]:
        origins = list(PRODUCTION_ORIGINS)
        if self.environment == "development":
            origins.extend(DEVELOPMENT_ORIGINS)
        return origins

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build settings from PRINTFLOW_* environment variables.

        Raises pydantic.ValidationError if a value is invalid, so a typo such as
        PRINTFLOW_ENV=prod fails loudly instead of silently using a default.
        """
        env = os.environ if environ is None else environ
        values: dict[str, object] = {
            "data_dir": env.get("PRINTFLOW_DATA_DIR") or default_data_dir(env),
        }
        if "PRINTFLOW_ENV" in env:
            values["environment"] = env["PRINTFLOW_ENV"]
        if "PRINTFLOW_LOG_LEVEL" in env:
            values["log_level"] = env["PRINTFLOW_LOG_LEVEL"].upper()
        return cls.model_validate(values)
