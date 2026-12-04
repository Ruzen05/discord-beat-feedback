"""Shared pytest fixtures for database, service, and mocked Discord tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from beat_feedback.config import BotConfig
from beat_feedback.db import DatabaseManager, FeedbackRepository
from beat_feedback.services.feedback import FeedbackService


@pytest.fixture
async def db_manager(tmp_path: Path) -> AsyncIterator[DatabaseManager]:
    """Provide an isolated, migrated SQLite DatabaseManager for each test."""
    db_path = tmp_path / "test_beat_feedback.db"
    manager = DatabaseManager(db_path)
    await manager.connect()
    await manager.apply_migrations()
    try:
        yield manager
    finally:
        await manager.close()


@pytest.fixture
def repo(db_manager: DatabaseManager) -> FeedbackRepository:
    """Provide a FeedbackRepository backed by the temporary SQLite database."""
    return FeedbackRepository(db_manager)


@pytest.fixture
def service(repo: FeedbackRepository) -> FeedbackService:
    """Provide a FeedbackService instance wired to the temporary repository."""
    return FeedbackService(repo)


@pytest.fixture
def bot_config(tmp_path: Path) -> BotConfig:
    """Provide a valid BotConfig pointing at a temporary database path."""
    return BotConfig(
        discord_token="test-token-not-real",
        database_path=tmp_path / "bot.db",
        guild_id=999000111,
        log_level="INFO",
        weekly_recap_check_seconds=120,
    )
