"""Slash commands, thread critique listener, and automated weekly recap task."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Literal

import discord
from discord import app_commands
from discord.ext import commands, tasks

from beat_feedback.services.feedback import (
    FeedbackError,
    FeedbackService,
    GuildConfigurationError,
)
from beat_feedback.services.validation import CANONICAL_GENRES
from beat_feedback.ui.views import (
    SubmissionActionView,
    build_leaderboard_embed,
    build_reviewer_leaderboard_embed,
    build_submission_embed,
    build_track_stats_embed,
    build_weekly_recap_embeds,
)

if TYPE_CHECKING:
    from beat_feedback.bot import BeatFeedbackBot

logger = logging.getLogger(__name__)

WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


async def _genre_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    del interaction
    needle = current.strip().lower()
    matches = [g for g in CANONICAL_GENRES if needle in g] if needle else list(CANONICAL_GENRES)
    return [app_commands.Choice(name=genre, value=genre) for genre in matches[:25]]


class FeedbackCog(commands.Cog):
    """Beat submission, feedback scoring, leaderboards, and weekly recap cog."""

    def __init__(self, bot: BeatFeedbackBot) -> None:
        self.bot = bot
        self.service: FeedbackService = bot.feedback_service
        self.weekly_recap_loop.change_interval(seconds=bot.config.weekly_recap_check_seconds)

    async def cog_load(self) -> None:
        if not self.weekly_recap_loop.is_running():
            self.weekly_recap_loop.start()

    async def cog_unload(self) -> None:
        if self.weekly_recap_loop.is_running():
            self.weekly_recap_loop.cancel()

    async def _resolve_sendable_channel(
        self,
        guild: discord.Guild,
        channel_id: int | None,
        *,
        fallback_channel: discord.abc.GuildChannel | discord.Thread | None = None,
    ) -> discord.TextChannel | discord.Thread:
        if channel_id is not None:
            channel = guild.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except discord.HTTPException as exc:
                    raise GuildConfigurationError(
                        f"Configured channel <#{channel_id}> could not be accessed. "
                        "Run `/feedback-setup` to update it."
                    ) from exc
            if isinstance(channel, (discord.TextChannel, discord.Thread)):
                return channel
            raise GuildConfigurationError(
                f"Configured channel <#{channel_id}> is not a text channel."
            )

        if isinstance(fallback_channel, discord.TextChannel):
            return fallback_channel

        raise GuildConfigurationError(
            "Please run `/submit` in a standard text channel or configure a showcase channel "
            "using `/feedback-setup`."
        )

    @app_commands.command(
        name="submit",
        description="Submit a beat (audio file or music link) for community feedback.",
    )
    @app_commands.guild_only()
    @app_commands.describe(
        title="Track title (2-100 characters)",
        genre="Genre tag (e.g. trap, lo-fi, house, boom-bap)",
        bpm="Optional tempo in BPM (40-260)",
        audio_file="Upload an audio file (.mp3, .wav, .flac, .ogg, .m4a, .aac)",
        track_url="Or link a track on SoundCloud, YouTube, Spotify, Bandcamp, or Audius",
        notes="Optional mix notes or specific questions for reviewers",
    )
    @app_commands.autocomplete(genre=_genre_autocomplete)
    async def submit(
        self,
        interaction: discord.Interaction,
        title: str,
        genre: str,
        bpm: app_commands.Range[int, 40, 260] | None = None,
        audio_file: discord.Attachment | None = None,
        track_url: str | None = None,
        notes: str | None = None,
    ) -> None:
        if interaction.guild is None or interaction.guild_id is None:
            await interaction.response.send_message(
                "This command can only be used inside a Discord server.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        settings = await self.service.get_guild_settings(interaction.guild_id)
        target_channel = await self._resolve_sendable_channel(
            interaction.guild,
            settings.showcase_channel_id,
            fallback_channel=interaction.channel,
        )

        creation = await self.service.create_submission(
            guild_id=interaction.guild_id,
            user_id=interaction.user.id,
            title=title,
            genre=genre,
            bpm=bpm,
            notes=notes,
            attachment_url=audio_file.url if audio_file else None,
            attachment_filename=audio_file.filename if audio_file else None,
            attachment_size=audio_file.size if audio_file else None,
            attachment_content_type=audio_file.content_type if audio_file else None,
            track_url=track_url,
            channel_id=target_channel.id,
        )

        submission = creation.submission
        details = await self.service.get_track_details(submission.id)
        embed = build_submission_embed(
            details.entry,
            author_name=interaction.user.display_name,
            author_avatar_url=interaction.user.display_avatar.url,
        )
        view = SubmissionActionView(
            submission_id=submission.id,
            upvote_count=0,
            service=self.service,
        )

        try:
            posted_message = await target_channel.send(embed=embed, view=view)
            thread_name = f"🎧 Feedback: {submission.title}"[:100]
            thread = await posted_message.create_thread(
                name=thread_name,
                auto_archive_duration=1440,
            )
            await thread.send(
                f"Welcome to the feedback thread for **{submission.title}** "
                f"by {interaction.user.mention}!\n"
                f"Share constructive notes (>= {settings.min_critique_chars} chars) below or "
                f"click **Leave Critique** on the showcase card to earn reviewer points."
            )
        except discord.HTTPException as exc:
            await self.service.rollback_submission(submission.id)
            raise FeedbackError(
                f"Could not post submission in {target_channel.mention}. "
                "Please verify the bot has Send Messages and Create Public Threads permissions."
            ) from exc

        await self.service.attach_discord_message(
            submission.id,
            channel_id=target_channel.id,
            message_id=posted_message.id,
            thread_id=thread.id,
        )

        remaining = max(0, creation.weekly_limit - creation.used_this_week)
        await interaction.followup.send(
            (
                f"✅ Submitted **#{submission.id} {submission.title}** (`{submission.genre}`)!\n"
                f"• Showcase: {posted_message.jump_url}\n"
                f"• Feedback Thread: {thread.mention}\n"
                f"• Weekly quota: **{creation.used_this_week}/{creation.weekly_limit}** used "
                f"({remaining} remaining this ISO week)."
            ),
            ephemeral=True,
        )

    @app_commands.command(
        name="leaderboard",
        description="View ranked tracks (weekly or all-time) or top feedback reviewers.",
    )
    @app_commands.guild_only()
    @app_commands.describe(
        period="Leaderboard category",
        genre="Optional genre filter (applies to track leaderboards)",
        limit="Number of entries to show (1-20)",
    )
    @app_commands.choices(
        period=[
            app_commands.Choice(name="This Week (Tracks)", value="week"),
            app_commands.Choice(name="All Time (Tracks)", value="all_time"),
            app_commands.Choice(name="Top Reviewers (This Week)", value="reviewers"),
        ]
    )
    @app_commands.autocomplete(genre=_genre_autocomplete)
    async def leaderboard(
        self,
        interaction: discord.Interaction,
        period: Literal["week", "all_time", "reviewers"] = "week",
        genre: str | None = None,
        limit: app_commands.Range[int, 1, 20] = 10,
    ) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message(
                "This command can only be used inside a Discord server.",
                ephemeral=True,
            )
            return

        if period == "reviewers":
            reviewers = await self.service.get_reviewer_leaderboard(
                interaction.guild_id,
                limit=limit,
            )
            embed = build_reviewer_leaderboard_embed(
                reviewers,
                title="🎧 Top Feedback Reviewers",
                subtitle="Ranked by reputation points earned from constructive critiques.",
            )
            await interaction.response.send_message(embed=embed)
            return

        entries = await self.service.get_track_leaderboard(
            interaction.guild_id,
            period=period,
            genre=genre,
            limit=limit,
        )
        period_label = "This Week" if period == "week" else "All Time"
        genre_label = (
            f" • Genre: `{entries[0].submission.genre}`"
            if genre and entries
            else (f" • Genre: `{genre}`" if genre else "")
        )
        embed = build_leaderboard_embed(
            entries,
            title=f"🏆 Beat Leaderboard — {period_label}",
            subtitle=f"Top community tracks ranked by weighted score{genre_label}.",
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(
        name="track",
        description="Inspect detailed live stats, ratings, and critiques for a track by ID.",
    )
    @app_commands.guild_only()
    @app_commands.describe(submission_id="Track submission ID (e.g. 42)")
    async def track(
        self,
        interaction: discord.Interaction,
        submission_id: app_commands.Range[int, 1, 10_000_000],
    ) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message(
                "This command can only be used inside a Discord server.",
                ephemeral=True,
            )
            return

        details = await self.service.get_track_details(
            submission_id,
            guild_id=interaction.guild_id,
        )
        embed = build_track_stats_embed(details)
        view = SubmissionActionView(
            submission_id=submission_id,
            upvote_count=details.entry.upvotes,
            service=self.service,
        )
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(
        name="my-beats",
        description="View your submitted tracks and current weekly submission quota.",
    )
    @app_commands.guild_only()
    async def my_beats(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message(
                "This command can only be used inside a Discord server.",
                ephemeral=True,
            )
            return

        entries, used, weekly_limit, iso_week = await self.service.get_user_beats(
            interaction.guild_id,
            interaction.user.id,
        )
        embed = discord.Embed(
            title=f"🎹 Your Beats — {interaction.user.display_name}",
            description=(
                f"Weekly quota for `{iso_week}`: **{used}/{weekly_limit}** tracks submitted."
            ),
            color=discord.Color.from_rgb(88, 101, 242),
        )
        if not entries:
            embed.add_field(
                name="No Submissions Yet",
                value="Use `/submit` to share your first beat and start collecting feedback!",
                inline=False,
            )
        else:
            lines: list[str] = []
            for entry in entries:
                sub = entry.submission
                rating_text = (
                    f"{entry.avg_rating:.2f}★ ({entry.rating_count})"
                    if entry.avg_rating is not None
                    else "Unrated"
                )
                jump = (
                    f" • [Jump](https://discord.com/channels/{sub.guild_id}/{sub.channel_id}/{sub.message_id})"
                    if sub.channel_id and sub.message_id
                    else ""
                )
                lines.append(
                    f"**#{sub.id} {sub.title}** (`{sub.genre}` • `{sub.iso_week}`){jump}\n"
                    f"Score: **{entry.weighted_score:.2f}** • 👍 {entry.upvotes} • "
                    f"⭐ {rating_text} • 💬 {entry.critique_count}"
                )
            embed.add_field(name="Recent Tracks", value="\n\n".join(lines), inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(
        name="feedback-setup",
        description="Configure channels, weekly cap, critique rules, and recap schedule.",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        showcase_channel="Channel where beat submissions are posted",
        recap_channel="Channel where automated weekly ISO recaps are posted",
        weekly_cap="Max tracks each producer can submit per ISO week (1-20)",
        min_critique_chars="Minimum characters for a critique to earn reviewer points (10-500)",
        critique_cooldown_seconds="Seconds between points-earning critiques per reviewer (0-3600)",
        recap_day_utc="Day of week (UTC) to post the weekly recap",
        recap_hour_utc="Hour of day (0-23 UTC) to post the weekly recap",
    )
    @app_commands.choices(
        recap_day_utc=[
            app_commands.Choice(name="Monday", value=0),
            app_commands.Choice(name="Tuesday", value=1),
            app_commands.Choice(name="Wednesday", value=2),
            app_commands.Choice(name="Thursday", value=3),
            app_commands.Choice(name="Friday", value=4),
            app_commands.Choice(name="Saturday", value=5),
            app_commands.Choice(name="Sunday", value=6),
        ]
    )
    async def feedback_setup(
        self,
        interaction: discord.Interaction,
        showcase_channel: discord.TextChannel | None = None,
        recap_channel: discord.TextChannel | None = None,
        weekly_cap: app_commands.Range[int, 1, 20] | None = None,
        min_critique_chars: app_commands.Range[int, 10, 500] | None = None,
        critique_cooldown_seconds: app_commands.Range[int, 0, 3600] | None = None,
        recap_day_utc: app_commands.Choice[int] | None = None,
        recap_hour_utc: app_commands.Range[int, 0, 23] | None = None,
    ) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message(
                "This command can only be used inside a Discord server.",
                ephemeral=True,
            )
            return

        updated = await self.service.configure_guild(
            interaction.guild_id,
            showcase_channel_id=showcase_channel.id if showcase_channel else None,
            recap_channel_id=recap_channel.id if recap_channel else None,
            weekly_submission_limit=weekly_cap,
            min_critique_chars=min_critique_chars,
            critique_cooldown_seconds=critique_cooldown_seconds,
            recap_day_utc=recap_day_utc.value if recap_day_utc else None,
            recap_hour_utc=recap_hour_utc,
        )

        showcase_text = (
            f"<#{updated.showcase_channel_id}>"
            if updated.showcase_channel_id
            else "*Current channel (not pinned)*"
        )
        recap_text = (
            f"<#{updated.recap_channel_id}>"
            if updated.recap_channel_id
            else (
                f"<#{updated.showcase_channel_id}> (fallback)"
                if updated.showcase_channel_id
                else "*Not configured*"
            )
        )
        day_name = WEEKDAY_NAMES[updated.recap_day_utc]

        embed = discord.Embed(
            title="⚙️ Beat Feedback Configuration Updated",
            color=discord.Color.from_rgb(38, 198, 175),
        )
        embed.add_field(name="Showcase Channel", value=showcase_text, inline=True)
        embed.add_field(name="Recap Channel", value=recap_text, inline=True)
        embed.add_field(
            name="Weekly Cap",
            value=f"{updated.weekly_submission_limit} beats / user",
            inline=True,
        )
        embed.add_field(
            name="Min Critique Length",
            value=f"{updated.min_critique_chars} chars",
            inline=True,
        )
        embed.add_field(
            name="Critique Cooldown",
            value=f"{updated.critique_cooldown_seconds}s",
            inline=True,
        )
        embed.add_field(
            name="Weekly Recap Schedule",
            value=f"{day_name} @ {updated.recap_hour_utc:02d}:00 UTC",
            inline=True,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Detect constructive critiques posted inside beat feedback threads."""
        if message.author.bot or message.guild is None:
            return
        if not isinstance(message.channel, discord.Thread) and not hasattr(
            message.channel, "parent_id"
        ):
            return

        result = await self.service.process_thread_message(
            thread_id=message.channel.id,
            author_id=message.author.id,
            is_bot=message.author.bot,
            body=message.content,
            message_id=message.id,
        )
        if result is None or not result.recorded or result.points_awarded <= 0:
            return

        try:
            await message.add_reaction("🎧")
        except discord.HTTPException:
            logger.debug("Could not add reaction to critique message %s", message.id)

        # Refresh parent showcase card live stats if reachable.
        if result.comment is None:
            return
        try:
            details = await self.service.get_track_details(result.comment.submission_id)
            sub = details.entry.submission
            if sub.channel_id and sub.message_id:
                parent_channel = message.guild.get_channel(sub.channel_id)
                if parent_channel is None:
                    parent_channel = await self.bot.fetch_channel(sub.channel_id)
                if isinstance(parent_channel, discord.TextChannel):
                    showcase_msg = await parent_channel.fetch_message(sub.message_id)
                    await showcase_msg.edit(
                        embed=build_submission_embed(details.entry),
                        view=SubmissionActionView(
                            submission_id=sub.id,
                            upvote_count=details.entry.upvotes,
                            service=self.service,
                        ),
                    )
        except discord.HTTPException:
            logger.debug("Could not refresh showcase card after thread critique %s", message.id)

    async def run_recap_cycle(self, *, now: datetime | None = None) -> list[str]:
        """Check all configured guilds and post any due weekly ISO recaps idempotently."""
        posted_weeks: list[str] = []
        guilds = await self.service.list_configured_guilds()
        for settings in guilds:
            target_channel_id = settings.recap_channel_id or settings.showcase_channel_id
            if target_channel_id is None:
                continue

            due_week = await self.service.determine_due_recap_week(settings, now=now)
            if due_week is None:
                continue

            channel = self.bot.get_channel(target_channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(target_channel_id)
                except discord.HTTPException:
                    logger.warning(
                        "Cannot access recap channel %s for guild %s",
                        target_channel_id,
                        settings.guild_id,
                    )
                    continue

            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                logger.warning(
                    "Recap channel %s for guild %s is not a sendable text channel",
                    target_channel_id,
                    settings.guild_id,
                )
                continue

            recap_result = await self.service.generate_weekly_recap(
                settings.guild_id,
                iso_week=due_week,
                now=now,
            )
            if not recap_result.created:
                continue

            embeds = build_weekly_recap_embeds(recap_result.summary)
            try:
                await channel.send(embeds=embeds)
                posted_weeks.append(f"{settings.guild_id}:{due_week}")
                logger.info(
                    "Posted weekly recap %s for guild %s in channel %s",
                    due_week,
                    settings.guild_id,
                    target_channel_id,
                )
            except discord.HTTPException:
                logger.exception(
                    "Failed sending weekly recap %s for guild %s",
                    due_week,
                    settings.guild_id,
                )

        return posted_weeks

    @tasks.loop(seconds=300)
    async def weekly_recap_loop(self) -> None:
        """Periodic background loop checking due weekly recaps."""
        try:
            await self.run_recap_cycle()
        except Exception:
            logger.exception("Unhandled error inside weekly_recap_loop")

    @weekly_recap_loop.before_loop
    async def before_weekly_recap_loop(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: BeatFeedbackBot) -> None:
    """Extension entrypoint invoked by ``commands.Bot.load_extension``."""
    await bot.add_cog(FeedbackCog(bot))
