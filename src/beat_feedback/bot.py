"""Core Discord bot class with lifecycle management, persistent views, and error handling."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from beat_feedback.config import BotConfig
from beat_feedback.db import DatabaseManager, FeedbackRepository
from beat_feedback.services.feedback import FeedbackError, FeedbackService
from beat_feedback.services.validation import SubmissionValidationError
from beat_feedback.ui.views import SubmissionActionView

logger = logging.getLogger(__name__)


def build_bot_intents() -> discord.Intents:
    """Return minimal intents required for slash commands and thread critique detection."""
    intents = discord.Intents.default()
    intents.guilds = True
    intents.message_content = True
    return intents


class BeatFeedbackBot(commands.Bot):
    """Discord bot managing beat submissions, structured critiques, and weekly recaps."""

    def __init__(self, config: BotConfig) -> None:
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=build_bot_intents(),
            help_command=None,
        )
        self.config = config
        self.db = DatabaseManager(config.database_path)
        self.repository = FeedbackRepository(self.db)
        self.feedback_service = FeedbackService(self.repository)
        self.tree.on_error = self.on_app_command_error

    async def setup_hook(self) -> None:
        """Initialize SQLite migrations, register persistent views, load cogs, and sync tree."""
        await self.db.connect()
        applied = await self.db.apply_migrations()
        if applied:
            logger.info("Applied database migrations: %s", ", ".join(applied))

        SubmissionActionView.register(self, self.feedback_service)
        await self.load_extension("beat_feedback.cogs.feedback")

        if self.config.guild_id is not None:
            guild = discord.Object(id=self.config.guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            logger.info(
                "Synced %d slash commands to guild %s",
                len(synced),
                self.config.guild_id,
            )
        else:
            synced = await self.tree.sync()
            logger.info("Synced %d global slash commands", len(synced))

    async def on_ready(self) -> None:
        user_label = f"{self.user} (ID: {self.user.id})" if self.user else "Unknown"
        logger.info(
            "BeatFeedbackBot connected as %s across %d guilds", user_label, len(self.guilds)
        )

    async def close(self) -> None:
        """Ensure graceful shutdown of gateway connections and SQLite handle."""
        try:
            await super().close()
        finally:
            await self.db.close()

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        """Global slash command error handler mapping domain errors to clean messages."""
        original = error.original if isinstance(error, app_commands.CommandInvokeError) else error

        if isinstance(original, (FeedbackError, SubmissionValidationError)):
            message = f"⚠️ {original}"
        elif isinstance(original, app_commands.MissingPermissions):
            missing = ", ".join(original.missing_permissions)
            message = f"⛔ You need `{missing}` permission to run this command."
        elif isinstance(original, app_commands.NoPrivateMessage):
            message = "This command can only be used inside a Discord server."
        elif isinstance(original, app_commands.CommandOnCooldown):
            message = f"⏳ Slow down — try again in {original.retry_after:.1f}s."
        elif isinstance(original, app_commands.CheckFailure):
            message = "⛔ You do not meet the requirements to run this command."
        else:
            logger.exception("Unhandled slash command error: %s", original)
            message = (
                "❌ Something went wrong while processing that command. "
                "Please try again or contact a server admin."
            )

        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            logger.debug("Failed sending error response to interaction %s", interaction.id)
