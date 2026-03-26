"""
Application configuration loaded from environment variables / .env file.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Resolve project root and load .env (no-op if already set by Docker)
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_PROJECT_ROOT / ".env")


def _require(key: str) -> str:
    """Return the value of *key* or raise a descriptive error."""
    value = os.getenv(key)
    if not value:
        raise EnvironmentError(f"Required environment variable '{key}' is not set.")
    return value


def _opt(key: str, default: str = "") -> str:
    return os.getenv(key, default)


@dataclass(frozen=True)
class Config:
    """Immutable application settings resolved at import time."""

    # ------------------------------------------------------------------ paths
    project_root: Path = field(default_factory=lambda: _PROJECT_ROOT)
    data_dir: Path = field(default_factory=lambda: _PROJECT_ROOT / "data")
    sessions_dir: Path = field(default_factory=lambda: _PROJECT_ROOT / "data" / "sessions")
    db_path: Path = field(default_factory=lambda: _PROJECT_ROOT / "data" / "ppas.db")

    # ------------------------------------------------------------ discord
    discord_webhook_url: str = field(default_factory=lambda: _require("DISCORD_WEBHOOK_URL"))

    # ----------------------------------------------------------------- api
    api_host: str = field(default_factory=lambda: _opt("API_HOST", "0.0.0.0"))
    api_port: int = field(default_factory=lambda: int(_opt("API_PORT", "8000")))
    api_secret_token: str = field(default_factory=lambda: _require("API_SECRET_TOKEN"))

    # --------------------------------------------------------- credentials
    rakuten_email: str = field(default_factory=lambda: _opt("RAKUTEN_EMAIL"))
    rakuten_password: str = field(default_factory=lambda: _opt("RAKUTEN_PASSWORD"))

    # --------------------------------------------------------------- browser
    headless: bool = field(default_factory=lambda: _opt("HEADLESS", "true").lower() == "true")
    browser_timeout_ms: int = field(
        default_factory=lambda: int(_opt("BROWSER_TIMEOUT_MS", "30000"))
    )

    def __post_init__(self) -> None:
        # Ensure data directories exist at startup
        self.sessions_dir.mkdir(parents=True, exist_ok=True)


# Module-level singleton – import this everywhere
settings = Config()
