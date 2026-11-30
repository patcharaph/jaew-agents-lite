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
    media_dir: Path = Path("data/media")
    review_before_send: bool = False
    ai_provider: Literal["mock", "openrouter"] = "mock"

    # Background workers (chat loop + generation loop). Tests turn this off and
    # drive the workers step by step.
    run_workers: bool = True
    worker_poll_seconds: float = 0.5
    lease_seconds: float = 60.0
    max_upload_bytes: int = 10 * 1024 * 1024

    # Layer 2 agents. SPEC.md is read before every run; default is the repo root copy.
    spec_path: Path | None = None
    agents_interval_seconds: float = 0  # 0 = only run from the admin button / CLI

    # Optional HTTP Basic auth for /admin. Unset = open (fine for a local demo bound to 127.0.0.1).
    admin_user: str = "admin"
    admin_password: SecretStr | None = None

    # Optional TTF/OTF font for the text band (use one with Thai glyphs, e.g. Noto Sans Thai,
    # to render Thai text). Falls back to Pillow's built-in font.
    font_path: Path | None = None

    # Mock provider fault injection for demos: none | known | known_once | uncertain
    mock_failure: Literal["none", "known", "known_once", "uncertain"] = "none"

    # Optional live provider (off by default). Model names are configurable placeholders.
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_image_model: str = "google/gemini-2.5-flash-image"
    openrouter_text_model: str = "openai/gpt-4o-mini"
    openrouter_timeout_seconds: float = 90.0

    # Read from the conventional unprefixed name. SecretStr keeps it out of reprs/logs.
    openrouter_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENROUTER_API_KEY", "JAEW_OPENROUTER_API_KEY"),
    )


def get_settings() -> Settings:
    return Settings()
