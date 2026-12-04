"""CLI entrypoint for launching the Discord Beat Feedback bot."""

from __future__ import annotations

import asyncio
import logging
import sys

from beat_feedback.bot import BeatFeedbackBot
from beat_feedback.config import BotConfig, configure_logging

logger = logging.getLogger(__name__)


async def _run_bot(config: BotConfig) -> None:
    bot = BeatFeedbackBot(config)
    async with bot:
        await bot.start(config.discord_token)


def main() -> None:
    """Load configuration, configure logging, and run the bot event loop."""
    try:
        config = BotConfig.from_env()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    configure_logging(config.log_level)
    logger.info(
        "Starting BeatFeedbackBot (db=%s, guild_id=%s, recap_interval=%ss)",
        config.database_path,
        config.guild_id or "global",
        config.weekly_recap_check_seconds,
    )

    try:
        asyncio.run(_run_bot(config))
    except KeyboardInterrupt:
        logger.info("Shutdown requested via keyboard interrupt.")


if __name__ == "__main__":
    main()
