"""Application settings, loaded from environment variables and an optional `.env` file."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="JAEW_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_path: Path = Path("data/jaew.db")
    review_before_send: bool = False
    ai_provider: Literal["mock", "openrouter"] = "mock"

    # Read from the conventional unprefixed name. SecretStr keeps it out of reprs/logs.
    openrouter_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENROUTER_API_KEY", "JAEW_OPENROUTER_API_KEY"),
    )


def get_settings() -> Settings:
    return Settings()
