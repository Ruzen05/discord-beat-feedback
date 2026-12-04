"""Typed runtime configuration loaded from environment variables and `.env`."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
DEFAULT_DATABASE_PATH = Path("data/beat_feedback.db")
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_WEEKLY_RECAP_CHECK_SECONDS = 300


@dataclass(frozen=True, slots=True)
class BotConfig:
    """Immutable configuration for the Beat Feedback Discord bot."""

    discord_token: str = field(repr=False)
    database_path: Path = DEFAULT_DATABASE_PATH
    guild_id: int | None = None
    log_level: str = DEFAULT_LOG_LEVEL
    weekly_recap_check_seconds: int = DEFAULT_WEEKLY_RECAP_CHECK_SECONDS

    @classmethod
    def from_env(
        cls,
        env_file: str | Path | None = None,
        *,
        load_dotenv_file: bool = True,
    ) -> BotConfig:
        """Load and validate configuration from environment variables and optional `.env`.

        Args:
            env_file: Explicit path to a `.env` file. When ``None``, python-dotenv searches
                from the current working directory.
            load_dotenv_file: Whether to invoke ``load_dotenv`` prior to reading ``os.environ``.

        Raises:
            ValueError: If required values are missing or any setting has an invalid format.
        """
        if load_dotenv_file:
            load_dotenv(dotenv_path=env_file, override=False)

        discord_token = os.getenv("DISCORD_TOKEN", "").strip()
        if not discord_token:
            raise ValueError("DISCORD_TOKEN environment variable is required and cannot be blank.")

        raw_db_path = os.getenv("DATABASE_PATH", str(DEFAULT_DATABASE_PATH)).strip()
        if not raw_db_path:
            raise ValueError("DATABASE_PATH cannot be blank when specified.")
        database_path = Path(raw_db_path)

        raw_guild_id = os.getenv("GUILD_ID", "").strip()
        guild_id: int | None = None
        if raw_guild_id:
            try:
                guild_id = int(raw_guild_id)
            except ValueError as exc:
                raise ValueError(f"GUILD_ID must be an integer, got {raw_guild_id!r}.") from exc
            if guild_id <= 0:
                raise ValueError(f"GUILD_ID must be a positive integer, got {guild_id}.")

        log_level = os.getenv("LOG_LEVEL", DEFAULT_LOG_LEVEL).strip().upper()
        if log_level not in VALID_LOG_LEVELS:
            allowed = ", ".join(sorted(VALID_LOG_LEVELS))
            raise ValueError(f"LOG_LEVEL must be one of [{allowed}], got {log_level!r}.")

        raw_check_seconds = os.getenv(
            "WEEKLY_RECAP_CHECK_SECONDS",
            str(DEFAULT_WEEKLY_RECAP_CHECK_SECONDS),
        ).strip()
        try:
            weekly_recap_check_seconds = int(raw_check_seconds)
        except ValueError as exc:
            raise ValueError(
                f"WEEKLY_RECAP_CHECK_SECONDS must be an integer, got {raw_check_seconds!r}."
            ) from exc
        if weekly_recap_check_seconds < 10:
            raise ValueError(
                "WEEKLY_RECAP_CHECK_SECONDS must be at least 10 seconds to prevent tight polling."
            )

        return cls(
            discord_token=discord_token,
            database_path=database_path,
            guild_id=guild_id,
            log_level=log_level,
            weekly_recap_check_seconds=weekly_recap_check_seconds,
        )


def configure_logging(level: str = DEFAULT_LOG_LEVEL) -> None:
    """Configure root logging formatting and verbosity."""
    normalized = level.strip().upper()
    if normalized not in VALID_LOG_LEVELS:
        raise ValueError(f"Unsupported log level: {level!r}")

    logging.basicConfig(
        level=getattr(logging, normalized),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,
    )
    # Keep third-party HTTP/gateway logs reasonably quiet unless debugging.
    if normalized != "DEBUG":
        logging.getLogger("discord.http").setLevel(logging.WARNING)
        logging.getLogger("discord.gateway").setLevel(logging.INFO)
