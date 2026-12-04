"""Tests for Discord UI views, DynamicItems, slash commands, thread listener, and recap loop."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from beat_feedback.bot import BeatFeedbackBot
from beat_feedback.cogs.feedback import FeedbackCog
from beat_feedback.config import BotConfig
from beat_feedback.services.feedback import FeedbackService
from beat_feedback.ui.views import (
    CritiqueButton,
    CritiqueModal,
    RatingSelect,
    StatsButton,
    SubmissionActionView,
    UpvoteButton,
)


def _make_user(user_id: int = 200, name: str = "Producer", *, bot: bool = False) -> MagicMock:
    user = MagicMock(spec=discord.Member)
    user.id = user_id
    user.bot = bot
    user.display_name = name
    user.mention = f"<@{user_id}>"
    user.display_avatar = SimpleNamespace(url="https://cdn.discordapp.com/embed/avatars/0.png")
    return user


def _make_interaction(
    *,
    user: MagicMock,
    guild: MagicMock,
    channel: MagicMock,
    client: MagicMock,
    message: MagicMock | None = None,
) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.id = 987654321
    interaction.user = user
    interaction.guild = guild
    interaction.guild_id = guild.id
    interaction.channel = channel
    interaction.channel_id = channel.id
    interaction.client = client
    interaction.message = message

    response = MagicMock()
    response.is_done = MagicMock(return_value=False)
    response.defer = AsyncMock()
    response.send_message = AsyncMock()
    response.edit_message = AsyncMock()
    response.send_modal = AsyncMock()
    interaction.response = response

    followup = MagicMock()
    followup.send = AsyncMock()
    interaction.followup = followup
    return interaction


class TestBotSetupHook:
    async def test_setup_hook_migrates_registers_views_and_syncs_guild(
        self,
        bot_config: BotConfig,
    ) -> None:
        bot = BeatFeedbackBot(bot_config)
        bot.tree.sync = AsyncMock(return_value=[MagicMock(), MagicMock()])

        await bot.setup_hook()
        try:
            assert "FeedbackCog" in bot.cogs
            assert SubmissionActionView(0, 0).is_persistent()
            registered_dynamic = set(bot._connection._view_store._dynamic_items.values())
            assert {UpvoteButton, CritiqueButton, StatsButton, RatingSelect}.issubset(
                registered_dynamic
            )
            bot.tree.sync.assert_awaited_once()
        finally:
            await bot.close()


class TestFeedbackCogAndViews:
    async def test_slash_commands_full_flow_and_view_callbacks(
        self,
        bot_config: BotConfig,
        service: FeedbackService,
    ) -> None:
        # Build lightweight bot mock wired to the real FeedbackService & SQLite DB.
        mock_bot = MagicMock()
        mock_bot.config = bot_config
        mock_bot.feedback_service = service
        mock_bot.wait_until_ready = AsyncMock()

        cog = FeedbackCog(mock_bot)

        thread = MagicMock(spec=discord.Thread)
        thread.id = 7001
        thread.mention = "<#7001>"
        thread.send = AsyncMock()

        showcase_msg = MagicMock(spec=discord.Message)
        showcase_msg.id = 6001
        showcase_msg.jump_url = "https://discord.com/channels/100/5001/6001"
        showcase_msg.edit = AsyncMock()
        showcase_msg.create_thread = AsyncMock(return_value=thread)

        showcase_channel = MagicMock(spec=discord.TextChannel)
        showcase_channel.id = 5001
        showcase_channel.mention = "<#5001>"
        showcase_channel.send = AsyncMock(return_value=showcase_msg)
        showcase_channel.fetch_message = AsyncMock(return_value=showcase_msg)

        recap_channel = MagicMock(spec=discord.TextChannel)
        recap_channel.id = 5002
        recap_channel.mention = "<#5002>"
        recap_channel.send = AsyncMock()

        guild = MagicMock(spec=discord.Guild)
        guild.id = 100
        guild.get_channel = MagicMock(
            side_effect=lambda cid: {5001: showcase_channel, 5002: recap_channel}.get(cid)
        )
        guild.get_thread = MagicMock(side_effect=lambda tid: thread if tid == 7001 else None)

        mock_bot.get_channel = MagicMock(
            side_effect=lambda cid: {5001: showcase_channel, 5002: recap_channel}.get(cid)
        )

        admin = _make_user(10, "Admin")
        producer = _make_user(20, "BeatMaker")
        reviewer = _make_user(30, "AudioCritic")

        # 1. /feedback-setup
        setup_ix = _make_interaction(
            user=admin,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
        )
        await cog.feedback_setup.callback(
            cog,
            setup_ix,
            showcase_channel=showcase_channel,
            recap_channel=recap_channel,
            weekly_cap=3,
            min_critique_chars=30,
            critique_cooldown_seconds=0,
            recap_day_utc=None,
            recap_hour_utc=18,
        )
        setup_ix.response.send_message.assert_awaited_once()
        setup_embed = setup_ix.response.send_message.call_args.kwargs["embed"]
        assert "Configuration Updated" in setup_embed.title

        # 2. /submit
        submit_ix = _make_interaction(
            user=producer,
            guild=guild,
            channel=recap_channel,  # Submitted from another channel -> routes to showcase_channel
            client=mock_bot,
        )
        await cog.submit.callback(
            cog,
            submit_ix,
            title="Midnight Bounce",
            genre="Trap",
            bpm=142,
            audio_file=None,
            track_url="https://soundcloud.com/beatmaker/midnight-bounce",
            notes="Check if the 808 muds the kick.",
        )
        showcase_channel.send.assert_awaited_once()
        showcase_msg.create_thread.assert_awaited_once()
        submit_ix.followup.send.assert_awaited_once()
        assert "Submitted **#1 Midnight Bounce**" in submit_ix.followup.send.call_args.args[0]

        # 3. DynamicItem upvote, rating, critique modal, and stats button
        upvote_match = UpvoteButton.__discord_ui_compiled_template__.match("bf:upvote:1")
        assert upvote_match is not None
        upvote_btn = await UpvoteButton.from_custom_id(
            MagicMock(),
            MagicMock(),
            upvote_match,
        )
        upvote_ix = _make_interaction(
            user=reviewer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
            message=showcase_msg,
        )
        await upvote_btn.callback(upvote_ix)
        upvote_ix.response.edit_message.assert_awaited_once()
        assert "Upvoted **Midnight Bounce**" in upvote_ix.followup.send.call_args.args[0]

        rate_match = RatingSelect.__discord_ui_compiled_template__.match("bf:rate:1")
        assert rate_match is not None
        rate_select = await RatingSelect.from_custom_id(
            MagicMock(),
            MagicMock(),
            rate_match,
        )
        rate_select.item._values = ["5"]
        rate_ix = _make_interaction(
            user=reviewer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
            message=showcase_msg,
        )
        await rate_select.callback(rate_ix)
        rate_ix.response.edit_message.assert_awaited_once()
        assert "5/5" in rate_ix.followup.send.call_args.args[0]

        # Critique button opens modal for non-creator
        critique_match = CritiqueButton.__discord_ui_compiled_template__.match("bf:critique:1")
        assert critique_match is not None
        critique_btn = await CritiqueButton.from_custom_id(
            MagicMock(),
            MagicMock(),
            critique_match,
        )
        critique_btn_ix = _make_interaction(
            user=reviewer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
            message=showcase_msg,
        )
        await critique_btn.callback(critique_btn_ix)
        critique_btn_ix.response.send_modal.assert_awaited_once()
        modal = critique_btn_ix.response.send_modal.call_args.args[0]
        assert isinstance(modal, CritiqueModal)

        # Submit modal
        modal.feedback_input._value = (
            "Great bounce overall. Sidechain the sub 2dB on the kick hit for cleaner punch."
        )
        modal_ix = _make_interaction(
            user=reviewer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
            message=showcase_msg,
        )
        await modal.on_submit(modal_ix)
        modal_ix.response.send_message.assert_awaited_once()
        assert "+10" in modal_ix.response.send_message.call_args.args[0]
        assert thread.send.await_count >= 2  # Welcome + mirrored modal critique

        # Live stats button
        stats_match = StatsButton.__discord_ui_compiled_template__.match("bf:stats:1")
        assert stats_match is not None
        stats_btn = await StatsButton.from_custom_id(
            MagicMock(),
            MagicMock(),
            stats_match,
        )
        stats_ix = _make_interaction(
            user=producer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
        )
        await stats_btn.callback(stats_ix)
        stats_embed = stats_ix.response.send_message.call_args.kwargs["embed"]
        assert "Live Stats — #1: Midnight Bounce" in stats_embed.title

        # 4. Thread on_message listener (ignores bot/creator, counts valid reviewer)
        thread_msg_creator = MagicMock(spec=discord.Message)
        thread_msg_creator.id = 8001
        thread_msg_creator.author = producer
        thread_msg_creator.guild = guild
        thread_msg_creator.channel = thread
        thread_msg_creator.content = "Appreciate the feedback! Let me test the sidechain."
        thread_msg_creator.add_reaction = AsyncMock()
        await cog.on_message(thread_msg_creator)
        thread_msg_creator.add_reaction.assert_not_awaited()

        reviewer_two = _make_user(31, "MixEngineer")
        thread_msg_reviewer = MagicMock(spec=discord.Message)
        thread_msg_reviewer.id = 8002
        thread_msg_reviewer.author = reviewer_two
        thread_msg_reviewer.guild = guild
        thread_msg_reviewer.channel = thread
        thread_msg_reviewer.content = "Snare transient cuts nicely, try automating hi-hat velocity."
        thread_msg_reviewer.add_reaction = AsyncMock()
        await cog.on_message(thread_msg_reviewer)
        thread_msg_reviewer.add_reaction.assert_awaited_once_with("🎧")

        # 5. /leaderboard, /track, /my-beats
        lb_ix = _make_interaction(
            user=reviewer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
        )
        await cog.leaderboard.callback(cog, lb_ix, period="week", genre=None, limit=10)
        lb_embed = lb_ix.response.send_message.call_args.kwargs["embed"]
        assert "Beat Leaderboard" in lb_embed.title

        rev_lb_ix = _make_interaction(
            user=reviewer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
        )
        await cog.leaderboard.callback(cog, rev_lb_ix, period="reviewers", genre=None, limit=10)
        rev_embed = rev_lb_ix.response.send_message.call_args.kwargs["embed"]
        assert "Top Feedback Reviewers" in rev_embed.title

        track_ix = _make_interaction(
            user=reviewer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
        )
        await cog.track.callback(cog, track_ix, submission_id=1)
        assert isinstance(
            track_ix.response.send_message.call_args.kwargs["view"], SubmissionActionView
        )

        my_beats_ix = _make_interaction(
            user=producer,
            guild=guild,
            channel=showcase_channel,
            client=mock_bot,
        )
        await cog.my_beats.callback(cog, my_beats_ix)
        my_embed = my_beats_ix.response.send_message.call_args.kwargs["embed"]
        assert "1/3" in my_embed.description

    async def test_submit_rolls_back_db_when_discord_post_fails(
        self,
        bot_config: BotConfig,
        service: FeedbackService,
    ) -> None:
        mock_bot = MagicMock()
        mock_bot.config = bot_config
        mock_bot.feedback_service = service
        cog = FeedbackCog(mock_bot)

        broken_channel = MagicMock(spec=discord.TextChannel)
        broken_channel.id = 5999
        broken_channel.mention = "<#5999>"
        broken_channel.send = AsyncMock(
            side_effect=discord.HTTPException(MagicMock(status=403), "Missing Permissions")
        )

        guild = MagicMock(spec=discord.Guild)
        guild.id = 200
        producer = _make_user(22, "Producer")
        ix = _make_interaction(
            user=producer,
            guild=guild,
            channel=broken_channel,
            client=mock_bot,
        )

        with pytest.raises(Exception, match="Could not post submission"):
            await cog.submit.callback(
                cog,
                ix,
                title="Failed Send",
                genre="house",
                track_url="https://soundcloud.com/u/fail",
            )

        entries, used, _, _ = await service.get_user_beats(200, 22)
        assert entries == []
        assert used == 0

    async def test_run_recap_cycle_posts_once_idempotently(
        self,
        bot_config: BotConfig,
        service: FeedbackService,
    ) -> None:
        mock_bot = MagicMock()
        mock_bot.config = bot_config
        mock_bot.feedback_service = service
        cog = FeedbackCog(mock_bot)

        recap_channel = MagicMock(spec=discord.TextChannel)
        recap_channel.id = 9001
        recap_channel.send = AsyncMock()
        mock_bot.get_channel = MagicMock(return_value=recap_channel)

        await service.configure_guild(
            300,
            showcase_channel_id=9000,
            recap_channel_id=9001,
            recap_day_utc=6,
            recap_hour_utc=18,
        )
        submit_time = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
        await service.create_submission(
            guild_id=300,
            user_id=50,
            title="Recap Winner",
            genre="drum-and-bass",
            track_url="https://audius.co/u/winner",
            now=submit_time,
        )

        recap_time = datetime(2026, 12, 6, 18, 10, tzinfo=UTC)
        first_cycle = await cog.run_recap_cycle(now=recap_time)
        assert first_cycle == ["300:2026-W49"]
        recap_channel.send.assert_awaited_once()
        assert len(recap_channel.send.call_args.kwargs["embeds"]) == 2

        # Second cycle at same or later time does not re-post.
        second_cycle = await cog.run_recap_cycle(now=recap_time)
        assert second_cycle == []
        recap_channel.send.assert_awaited_once()
