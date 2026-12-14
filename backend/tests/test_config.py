from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.core.config import APP_IDENTIFIER, Settings


def test_defaults_are_production_and_local_appdata(tmp_path: Path) -> None:
    settings = Settings.from_env({"LOCALAPPDATA": str(tmp_path), "APPDATA": str(tmp_path / "Roaming")})
    assert settings.environment == "production"
    assert settings.log_level == "INFO"
    # Local, not Roaming, AppData (approved in Phase 3).
    assert settings.data_dir == tmp_path / APP_IDENTIFIER


def test_derived_paths(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    assert settings.log_dir == tmp_path / "logs"
    assert settings.database_dir == tmp_path / "data"
    assert settings.database_path == tmp_path / "data" / "printflow.db"
    assert settings.backup_dir == tmp_path / "backups"


def test_values_from_environment(tmp_path: Path) -> None:
    settings = Settings.from_env(
        {
            "PRINTFLOW_DATA_DIR": str(tmp_path),
            "PRINTFLOW_ENV": "development",
            "PRINTFLOW_LOG_LEVEL": "debug",
        }
    )
    assert settings.data_dir == tmp_path
    assert settings.environment == "development"
    assert settings.log_level == "DEBUG"


@pytest.mark.parametrize(
    "env",
    [
        {"PRINTFLOW_ENV": "prod"},
        {"PRINTFLOW_LOG_LEVEL": "LOUD"},
        {"PRINTFLOW_DATA_DIR": "relative\\path"},
    ],
)
def test_invalid_values_fail_loudly(tmp_path: Path, env: dict[str, str]) -> None:
    full_env = {"PRINTFLOW_DATA_DIR": str(tmp_path), **env}
    with pytest.raises(ValidationError):
        Settings.from_env(full_env)


def test_settings_are_immutable(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    with pytest.raises(ValidationError):
        settings.environment = "development"  # type: ignore[misc]
