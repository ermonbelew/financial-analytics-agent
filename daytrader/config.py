"""
Configuration loader for the Day Trade Agent.

Reads Alpaca credentials and settings from environment variables, falling back
to a local .env file. Keeps secrets out of source code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Project root = parent of this file's directory (daytrader/ -> project root)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / ".env"


def _load_dotenv(path: Path = ENV_PATH) -> None:
    """
    Minimal .env loader so the project works even before python-dotenv is
    installed. Only sets variables that aren't already in the environment.
    """
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _as_bool(value: str | None, default: bool = True) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


@dataclass(frozen=True)
class Settings:
    """Resolved configuration for the agent."""

    api_key: str
    secret_key: str
    paper: bool

    @property
    def mode(self) -> str:
        return "PAPER" if self.paper else "LIVE"

    def validate(self) -> None:
        """Raise a clear error if credentials are missing or look like placeholders."""
        problems = []
        if not self.api_key or self.api_key.startswith("your_"):
            problems.append("ALPACA_API_KEY is missing or still set to the placeholder.")
        if not self.secret_key or self.secret_key.startswith("your_"):
            problems.append("ALPACA_SECRET_KEY is missing or still set to the placeholder.")
        if problems:
            raise RuntimeError(
                "Configuration error:\n  - "
                + "\n  - ".join(problems)
                + f"\n\nFix this by copying .env.example to .env and pasting your Alpaca "
                f"paper-trading keys.\nExpected .env location: {ENV_PATH}"
            )


def load_settings() -> Settings:
    """Load and return validated settings."""
    _load_dotenv()
    settings = Settings(
        api_key=os.environ.get("ALPACA_API_KEY", ""),
        secret_key=os.environ.get("ALPACA_SECRET_KEY", ""),
        paper=_as_bool(os.environ.get("ALPACA_PAPER"), default=True),
    )
    return settings
