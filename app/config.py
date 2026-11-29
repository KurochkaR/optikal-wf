"""Anwendungskonfiguration via Pydantic Settings / Umgebungsvariablen."""
from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Konfiguration für Datenbank, Pfade und KI-Provider."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str | None = Field(default=None, alias="DATABASE_URL")
    workflow_data_dir: Path = Field(default=BASE / "runtime", alias="WORKFLOW_DATA_DIR")
    input_file: Path = Field(default=BASE / "data" / "input.json", alias="INPUT_FILE")
    ai_provider: str = Field(default="mock", alias="AI_PROVIDER")
    db_echo: bool = Field(default=False, alias="DB_ECHO")
    db_pool_size: int = Field(default=5, ge=1, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=10, ge=0, alias="DB_MAX_OVERFLOW")


def get_settings() -> Settings:
    return Settings()
