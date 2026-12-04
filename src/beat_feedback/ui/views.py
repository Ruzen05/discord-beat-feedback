"""Persistent Discord UI views, dynamic items, modals, and embed formatters."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import discord

from beat_feedback.services.feedback import (
    FeedbackError,
    FeedbackService,
    LeaderboardEntry,
    ReviewerLeaderboardEntry,
    TrackDetails,
    WeeklyRecapSummary,
)
from beat_feedback.services.validation import SubmissionValidationError

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

EMBED_ACCENT_COLOR = discord.Color.from_rgb(88, 101, 242)
EMBED_GOLD_COLOR = discord.Color.from_rgb(245, 189, 65)
EMBED_TEAL_COLOR = discord.Color.from_rgb(38, 198, 175)

MEDAL_PREFIXES = ("🥇", "🥈", "🥉")


def _rank_label(rank: int) -> str:
    if 1 <= rank <= len(MEDAL_PREFIXES):
        return MEDAL_PREFIXES[rank - 1]
    return f"#{rank}"


def _format_rating_summary(avg_rating: float | None, rating_count: int) -> str:
    if avg_rating is None or rating_count == 0:
        return "Unrated"
    return f"{avg_rating:.2f}/5 ★ ({rating_count})"


def build_submission_embed(
    entry: LeaderboardEntry,
    *,
    author_name: str | None = None,
    author_avatar_url: str | None = None,
) -> discord.Embed:
    """Build the main showcase embed for a beat submission."""
    sub = entry.submission
    source_label = (
        f"[Play / Download Audio]({sub.source_url})"
        if sub.source_type == "attachment"
        else f"[Open Track Link]({sub.source_url})"
    )
    bpm_label = f"{sub.bpm} BPM" if sub.bpm is not None else "N/A"
    rating_text = _format_rating_summary(entry.avg_rating, entry.rating_count)

    embed = discord.Embed(
        title=f"🎵 {sub.title}",
        description=sub.notes if sub.notes else "*No producer notes provided.*",
        color=EMBED_ACCENT_COLOR,
    )
    if author_name:
        embed.set_author(name=author_name, icon_url=author_avatar_url)

    embed.add_field(name="Producer", value=f"<@{sub.user_id}>", inline=True)
    embed.add_field(name="Genre", value=f"`{sub.genre}`", inline=True)
    embed.add_field(name="Tempo", value=f"`{bpm_label}`", inline=True)
    embed.add_field(name="Track Source", value=source_label, inline=True)
    embed.add_field(name="ISO Week", value=f"`{sub.iso_week}`", inline=True)
    embed.add_field(
        name="Weighted Score",
        value=f"**{entry.weighted_score:.2f} pts**",
        inline=True,
    )
    embed.add_field(
        name="Community Feedback",
        value=(
            f"👍 **{entry.upvotes}** upvotes  •  "
            f"⭐ **{rating_text}**  •  "
            f"💬 **{entry.critique_count}** critiques"
        ),
        inline=False,
    )
    embed.set_footer(
        text=f"Track #{sub.id} • Rate, upvote, or drop constructive feedback in the thread"
    )
    return embed


def build_track_stats_embed(details: TrackDetails) -> discord.Embed:
    """Build a detailed live statistics embed for `/track` and the Live Stats button."""
    entry = details.entry
    sub = entry.submission
    rating_text = _format_rating_summary(entry.avg_rating, entry.rating_count)
    bayesian_text = f"{entry.bayesian_rating:.2f}/5" if entry.rating_count > 0 else "N/A"
    bpm_text = f"{sub.bpm} BPM" if sub.bpm is not None else "N/A"

    embed = discord.Embed(
        title=f"📊 Live Stats — #{sub.id}: {sub.title}",
        description=sub.notes if sub.notes else "*No producer notes provided.*",
        color=EMBED_TEAL_COLOR,
    )
    embed.add_field(name="Producer", value=f"<@{sub.user_id}>", inline=True)
    embed.add_field(name="Genre / BPM", value=f"`{sub.genre}` • `{bpm_text}`", inline=True)
    embed.add_field(name="ISO Week", value=f"`{sub.iso_week}`", inline=True)

    embed.add_field(name="Upvotes", value=f"👍 **{entry.upvotes}**", inline=True)
    embed.add_field(name="Average Rating", value=f"⭐ **{rating_text}**", inline=True)
    embed.add_field(name="Bayesian Rating", value=f"📈 **{bayesian_text}**", inline=True)

    embed.add_field(name="Critiques", value=f"💬 **{entry.critique_count}**", inline=True)
    embed.add_field(
        name="Composite Score",
        value=f"🏆 **{entry.weighted_score:.2f} pts**",
        inline=True,
    )
    embed.add_field(name="Source", value=f"[Listen Here]({sub.source_url})", inline=True)

    if sub.channel_id and sub.message_id:
        showcase_link = (
            f"https://discord.com/channels/{sub.guild_id}/{sub.channel_id}/{sub.message_id}"
        )
        links = [f"[Showcase Post]({showcase_link})"]
        if sub.thread_id:
            thread_link = f"https://discord.com/channels/{sub.guild_id}/{sub.thread_id}"
            links.append(f"[Feedback Thread]({thread_link})")
        embed.add_field(name="Discussion", value=" • ".join(links), inline=False)

    if details.recent_comments:
        preview_lines: list[str] = []
        for comment in details.recent_comments[:3]:
            snippet = comment.body if len(comment.body) <= 110 else f"{comment.body[:107]}..."
            pts_tag = f" (+{comment.points_awarded} pts)" if comment.points_awarded > 0 else ""
            preview_lines.append(f"• <@{comment.author_id}>{pts_tag}: {snippet}")
        embed.add_field(
            name="Recent Critiques",
            value="\n".join(preview_lines),
            inline=False,
        )
    else:
        embed.add_field(
            name="Recent Critiques",
            value="*No recorded critiques yet — click **Leave Critique** or post in the thread!*",
            inline=False,
        )

    embed.set_footer(text=f"Track #{sub.id}")
    return embed


def build_leaderboard_embed(
    entries: list[LeaderboardEntry],
    *,
    title: str,
    subtitle: str,
) -> discord.Embed:
    """Build a ranked track leaderboard embed."""
    embed = discord.Embed(
        title=title,
        description=subtitle,
        color=EMBED_GOLD_COLOR,
    )
    if not entries:
        embed.add_field(
            name="No Tracks Found",
            value="No matching beat submissions yet. Use `/submit` to share the first track!",
            inline=False,
        )
        return embed

    lines: list[str] = []
    for entry in entries:
        sub = entry.submission
        rating_str = (
            f"{entry.avg_rating:.2f}★ ({entry.rating_count})"
            if entry.avg_rating is not None
            else "Unrated"
        )
        lines.append(
            f"{_rank_label(entry.rank)} **#{sub.id} {sub.title}** (`{sub.genre}`) "
            f"— <@{sub.user_id}>\n"
            f"Score: **{entry.weighted_score:.2f}** • 👍 {entry.upvotes} • "
            f"⭐ {rating_str} • 💬 {entry.critique_count}"
        )

    embed.add_field(name="Rankings", value="\n\n".join(lines), inline=False)
    embed.set_footer(text="Score = upvotes + confidence-adjusted Bayesian rating + critiques")
    return embed


def build_reviewer_leaderboard_embed(
    reviewers: list[ReviewerLeaderboardEntry],
    *,
    title: str,
    subtitle: str,
) -> discord.Embed:
    """Build a top reviewers leaderboard embed."""
    embed = discord.Embed(
        title=title,
        description=subtitle,
        color=EMBED_TEAL_COLOR,
    )
    if not reviewers:
        embed.add_field(
            name="No Qualifying Critiques Yet",
            value=(
                "Write thoughtful feedback in submission threads "
                "to earn reviewer reputation points!"
            ),
            inline=False,
        )
        return embed

    lines: list[str] = []
    for reviewer in reviewers:
        lines.append(
            f"{_rank_label(reviewer.rank)} <@{reviewer.user_id}> — "
            f"**{reviewer.total_points} pts** • "
            f"{reviewer.qualifying_critiques} critiques • "
            f"{reviewer.total_chars:,} chars"
        )

    embed.add_field(name="Top Reviewers", value="\n".join(lines), inline=False)
    embed.set_footer(
        text="Points reward constructive critiques that meet length and cooldown rules"
    )
    return embed


def build_weekly_recap_embeds(summary: WeeklyRecapSummary) -> list[discord.Embed]:
    """Build formatted weekly recap embeds (Top Beats + Top Reviewers)."""
    beats_embed = discord.Embed(
        title=f"🏆 Weekly Beat Recap — {summary.iso_week}",
        description=(
            f"**{summary.total_submissions}** tracks submitted • "
            f"**{summary.total_votes}** votes & ratings • "
            f"**{summary.total_critiques}** critiques recorded"
        ),
        color=EMBED_GOLD_COLOR,
    )

    if summary.top_tracks:
        track_lines: list[str] = []
        for item in summary.top_tracks:
            rank = int(item["rank"])
            sub_id = int(item["submission_id"])
            user_id = int(item["user_id"])
            title = str(item["title"])
            genre = str(item["genre"])
            score = float(item["weighted_score"])
            upvotes = int(item["upvotes"])
            critiques = int(item["critique_count"])
            avg_rating = item.get("avg_rating")
            rating_count = int(item["rating_count"])
            rating_text = (
                f"{float(avg_rating):.2f}★ ({rating_count})"
                if avg_rating is not None and rating_count > 0
                else "Unrated"
            )
            track_lines.append(
                f"{_rank_label(rank)} **#{sub_id} {title}** (`{genre}`) by <@{user_id}>\n"
                f"Score: **{score:.2f}** • 👍 {upvotes} • ⭐ {rating_text} • 💬 {critiques}"
            )
        beats_embed.add_field(
            name="Top Beats of the Week", value="\n\n".join(track_lines), inline=False
        )
    else:
        beats_embed.add_field(
            name="Top Beats of the Week",
            value="No tracks were submitted during this ISO week. Drop a beat with `/submit`!",
            inline=False,
        )

    reviewers_embed = discord.Embed(
        title=f"🎧 Top Reviewers — {summary.iso_week}",
        description="Community producers who delivered the most constructive feedback this week.",
        color=EMBED_TEAL_COLOR,
    )
    if summary.top_reviewers:
        rev_lines = [
            f"{_rank_label(int(rev['rank']))} <@{int(rev['user_id'])}> — "
            f"**{int(rev['total_points'])} pts** ({int(rev['qualifying_critiques'])} critiques)"
            for rev in summary.top_reviewers
        ]
        reviewers_embed.add_field(name="Leaderboard", value="\n".join(rev_lines), inline=False)
    else:
        reviewers_embed.add_field(
            name="Leaderboard",
            value="No qualifying critiques earned reputation points this week.",
            inline=False,
        )

    return [beats_embed, reviewers_embed]


def _resolve_service(
    interaction: discord.Interaction,
    explicit_service: FeedbackService | None = None,
) -> FeedbackService:
    if explicit_service is not None:
        return explicit_service
    client_service = getattr(interaction.client, "feedback_service", None)
    if isinstance(client_service, FeedbackService):
        return client_service
    raise RuntimeError("FeedbackService is not attached to the bot client.")


class CritiqueModal(discord.ui.Modal, title="Leave Constructive Critique"):
    """Modal dialog allowing reviewers to submit structured feedback on a track."""

    feedback_input: discord.ui.TextInput[CritiqueModal] = discord.ui.TextInput(
        label="Your Critique",
        style=discord.TextStyle.paragraph,
        placeholder=(
            "Comment on mix balance, drum pocket, melody, low-end clarity, or arrangement..."
        ),
        min_length=10,
        max_length=1000,
        required=True,
    )

    def __init__(
        self,
        submission_id: int,
        *,
        service: FeedbackService | None = None,
        source_message: discord.Message | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.submission_id = submission_id
        self._service = service
        self._source_message = source_message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        service = _resolve_service(interaction, self._service)
        try:
            result = await service.record_critique(
                self.submission_id,
                interaction.user.id,
                self.feedback_input.value,
            )
        except (FeedbackError, SubmissionValidationError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        details = await service.get_track_details(self.submission_id)
        sub = details.entry.submission

        # Mirror modal critiques into the submission's thread if accessible.
        if sub.thread_id and interaction.guild is not None:
            thread = interaction.guild.get_thread(sub.thread_id)
            if thread is None:
                try:
                    fetched = await interaction.client.fetch_channel(sub.thread_id)
                    if isinstance(fetched, discord.Thread):
                        thread = fetched
                except discord.HTTPException:
                    thread = None
            if thread is not None:
                critique_embed = discord.Embed(
                    description=result.comment.body
                    if result.comment
                    else self.feedback_input.value,
                    color=EMBED_TEAL_COLOR,
                )
                critique_embed.set_author(
                    name=f"Critique from {interaction.user.display_name}",
                    icon_url=interaction.user.display_avatar.url,
                )
                if result.points_awarded > 0:
                    critique_embed.set_footer(
                        text=f"Constructive feedback • +{result.points_awarded} reviewer pts"
                    )
                try:
                    await thread.send(embed=critique_embed)
                except discord.HTTPException:
                    logger.debug("Could not mirror modal critique to thread %s", sub.thread_id)

        if self._source_message is not None:
            try:
                updated_embed = build_submission_embed(details.entry)
                updated_view = SubmissionActionView(
                    submission_id=self.submission_id,
                    upvote_count=details.entry.upvotes,
                    service=service,
                )
                await self._source_message.edit(embed=updated_embed, view=updated_view)
            except discord.HTTPException:
                logger.debug("Could not refresh showcase message for track %s", self.submission_id)

        if result.points_awarded > 0:
            reply = (
                f"Critique recorded for **{sub.title}**! "
                f"You earned **+{result.points_awarded}** reviewer reputation points."
            )
        elif result.reason == "cooldown":
            reply = (
                f"Critique recorded for **{sub.title}**! "
                f"(Reputation cooldown active — try again in {result.cooldown_remaining_seconds}s "
                f"to earn points.)"
            )
        else:
            settings = await service.get_guild_settings(sub.guild_id)
            reply = (
                f"Critique recorded for **{sub.title}**! "
                f"(Write at least {settings.min_critique_chars} characters "
                "to earn reviewer points.)"
            )

        await interaction.response.send_message(reply, ephemeral=True)


class UpvoteButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"bf:upvote:(?P<submission_id>\d+)",
):
    """Persistent dynamic button toggling a user's upvote on a submission."""

    def __init__(
        self,
        submission_id: int,
        upvote_count: int = 0,
        *,
        service: FeedbackService | None = None,
    ) -> None:
        self.submission_id = submission_id
        self._service = service
        super().__init__(
            discord.ui.Button(
                label=f"Upvote ({upvote_count})",
                emoji="👍",
                style=discord.ButtonStyle.primary,
                custom_id=f"bf:upvote:{submission_id}",
                row=0,
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> UpvoteButton:
        del interaction, item
        return cls(submission_id=int(match.group("submission_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        parent_service = getattr(self.view, "service", None)
        service = _resolve_service(interaction, self._service or parent_service)
        try:
            result = await service.toggle_upvote(self.submission_id, interaction.user.id)
        except FeedbackError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        updated_embed = build_submission_embed(result.stats)
        updated_view = SubmissionActionView(
            submission_id=self.submission_id,
            upvote_count=result.total_upvotes,
            service=service,
        )
        await interaction.response.edit_message(embed=updated_embed, view=updated_view)
        status_msg = (
            f"Upvoted **{result.submission.title}**!"
            if result.upvoted
            else f"Removed your upvote from **{result.submission.title}**."
        )
        await interaction.followup.send(status_msg, ephemeral=True)


class CritiqueButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"bf:critique:(?P<submission_id>\d+)",
):
    """Persistent dynamic button opening the constructive critique modal."""

    def __init__(
        self,
        submission_id: int,
        *,
        service: FeedbackService | None = None,
    ) -> None:
        self.submission_id = submission_id
        self._service = service
        super().__init__(
            discord.ui.Button(
                label="Leave Critique",
                emoji="💬",
                style=discord.ButtonStyle.secondary,
                custom_id=f"bf:critique:{submission_id}",
                row=0,
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> CritiqueButton:
        del interaction, item
        return cls(submission_id=int(match.group("submission_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        parent_service = getattr(self.view, "service", None)
        service = _resolve_service(interaction, self._service or parent_service)
        try:
            submission = await service.get_submission(self.submission_id)
        except FeedbackError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        if submission.user_id == interaction.user.id:
            await interaction.response.send_message(
                "You cannot submit a critique for your own track.",
                ephemeral=True,
            )
            return

        modal = CritiqueModal(
            self.submission_id,
            service=service,
            source_message=interaction.message,
        )
        await interaction.response.send_modal(modal)


class StatsButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"bf:stats:(?P<submission_id>\d+)",
):
    """Persistent dynamic button displaying live track stats and recent critiques."""

    def __init__(
        self,
        submission_id: int,
        *,
        service: FeedbackService | None = None,
    ) -> None:
        self.submission_id = submission_id
        self._service = service
        super().__init__(
            discord.ui.Button(
                label="Live Stats",
                emoji="📊",
                style=discord.ButtonStyle.secondary,
                custom_id=f"bf:stats:{submission_id}",
                row=0,
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> StatsButton:
        del interaction, item
        return cls(submission_id=int(match.group("submission_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        parent_service = getattr(self.view, "service", None)
        service = _resolve_service(interaction, self._service or parent_service)
        try:
            details = await service.get_track_details(self.submission_id)
        except FeedbackError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        await interaction.response.send_message(
            embed=build_track_stats_embed(details),
            ephemeral=True,
        )


class RatingSelect(
    discord.ui.DynamicItem[discord.ui.Select],
    template=r"bf:rate:(?P<submission_id>\d+)",
):
    """Persistent dynamic select menu for 1-5 star beat ratings."""

    def __init__(
        self,
        submission_id: int,
        *,
        service: FeedbackService | None = None,
    ) -> None:
        self.submission_id = submission_id
        self._service = service
        options = [
            discord.SelectOption(label="5 Stars — Fire / Release-ready", value="5", emoji="🔥"),
            discord.SelectOption(label="4 Stars — Strong groove & mix", value="4", emoji="⭐"),
            discord.SelectOption(label="3 Stars — Solid foundation", value="3", emoji="🎵"),
            discord.SelectOption(
                label="2 Stars — Needs arrangement/mix work", value="2", emoji="🛠️"
            ),
            discord.SelectOption(label="1 Star — Early rough draft", value="1", emoji="🌱"),
        ]
        super().__init__(
            discord.ui.Select(
                placeholder="⭐ Rate this beat (1-5 stars)...",
                min_values=1,
                max_values=1,
                options=options,
                custom_id=f"bf:rate:{submission_id}",
                row=1,
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Select,
        match: re.Match[str],
    ) -> RatingSelect:
        del interaction, item
        return cls(submission_id=int(match.group("submission_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        parent_service = getattr(self.view, "service", None)
        service = _resolve_service(interaction, self._service or parent_service)
        chosen_rating = int(self.item.values[0])
        try:
            result = await service.rate_submission(
                self.submission_id,
                interaction.user.id,
                chosen_rating,
            )
        except (FeedbackError, SubmissionValidationError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        updated_embed = build_submission_embed(result.stats)
        updated_view = SubmissionActionView(
            submission_id=self.submission_id,
            upvote_count=result.stats.upvotes,
            service=service,
        )
        await interaction.response.edit_message(embed=updated_embed, view=updated_view)
        await interaction.followup.send(
            (
                f"Rated **{result.submission.title}** **{result.user_rating}/5 ★** "
                f"(Average: **{result.avg_rating:.2f} ★** across {result.rating_count} ratings)."
            ),
            ephemeral=True,
        )


class SubmissionActionView(discord.ui.View):
    """Persistent action bar attached to every beat submission showcase card."""

    def __init__(
        self,
        submission_id: int = 0,
        upvote_count: int = 0,
        *,
        service: FeedbackService | None = None,
    ) -> None:
        super().__init__(timeout=None)
        self.submission_id = submission_id
        self.service = service
        self.add_item(UpvoteButton(submission_id, upvote_count, service=service))
        self.add_item(CritiqueButton(submission_id, service=service))
        self.add_item(StatsButton(submission_id, service=service))
        self.add_item(RatingSelect(submission_id, service=service))

    @classmethod
    def register(cls, bot: discord.Client, service: FeedbackService) -> None:
        """Register dynamic component templates and persistent view on the bot."""
        # Dynamic items handle arbitrary per-submission custom IDs across restarts.
        add_dynamic = getattr(bot, "add_dynamic_items", None)
        if callable(add_dynamic):
            add_dynamic(UpvoteButton, CritiqueButton, StatsButton, RatingSelect)
        add_view = getattr(bot, "add_view", None)
        if callable(add_view):
            add_view(cls(submission_id=0, upvote_count=0, service=service))
