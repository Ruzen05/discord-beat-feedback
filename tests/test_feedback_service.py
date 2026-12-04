"""Tests for database migrations, submission caps, voting, ratings, and critiques."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from beat_feedback.db import DatabaseManager
from beat_feedback.services.feedback import (
    CRITIQUE_BASE_POINTS,
    CRITIQUE_DETAIL_BONUS,
    FeedbackService,
    SelfInteractionError,
    SubmissionLimitError,
    SubmissionNotFoundError,
)
from beat_feedback.services.validation import SubmissionValidationError


class TestDatabaseMigrationsAndConstraints:
    async def test_wal_foreign_keys_and_idempotent_migrations(
        self,
        db_manager: DatabaseManager,
    ) -> None:
        conn = db_manager.connection
        fk_cursor = await conn.execute("PRAGMA foreign_keys;")
        fk_row = await fk_cursor.fetchone()
        await fk_cursor.close()
        assert fk_row is not None
        assert int(fk_row[0]) == 1

        wal_cursor = await conn.execute("PRAGMA journal_mode;")
        wal_row = await wal_cursor.fetchone()
        await wal_cursor.close()
        assert wal_row is not None
        assert str(wal_row[0]).lower() == "wal"

        # Applying migrations a second time should be a no-op.
        second_run = await db_manager.apply_migrations()
        assert second_run == []

        mig_cursor = await conn.execute("SELECT version FROM schema_migrations;")
        versions = [str(r["version"]) for r in await mig_cursor.fetchall()]
        await mig_cursor.close()
        assert versions == ["001_initial"]


class TestSubmissionQuotaAndCreation:
    async def test_enforces_weekly_submission_cap_per_user_and_week(
        self,
        service: FeedbackService,
    ) -> None:
        guild_id = 100
        producer_id = 200
        other_producer = 201
        week1 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)  # 2026-W49
        week2 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)  # 2026-W50

        await service.configure_guild(guild_id, weekly_submission_limit=2)

        first = await service.create_submission(
            guild_id=guild_id,
            user_id=producer_id,
            title="Beat One",
            genre="trap",
            bpm=140,
            track_url="https://soundcloud.com/p/beat-one",
            now=week1,
        )
        assert first.used_this_week == 1
        assert first.submission.iso_week == "2026-W49"

        second = await service.create_submission(
            guild_id=guild_id,
            user_id=producer_id,
            title="Beat Two",
            genre="lo-fi",
            bpm=88,
            attachment_url="https://cdn.discordapp.com/attachments/1/2/beat_two.wav",
            attachment_filename="beat_two.wav",
            attachment_size=4096,
            now=week1,
        )
        assert second.used_this_week == 2

        with pytest.raises(SubmissionLimitError, match="Weekly limit reached"):
            await service.create_submission(
                guild_id=guild_id,
                user_id=producer_id,
                title="Beat Three",
                genre="trap",
                track_url="https://youtu.be/abc123",
                now=week1,
            )

        # Another producer in the same week can still submit.
        other = await service.create_submission(
            guild_id=guild_id,
            user_id=other_producer,
            title="Other Beat",
            genre="house",
            track_url="https://soundcloud.com/other/house",
            now=week1,
        )
        assert other.used_this_week == 1

        # Next ISO week resets the producer's quota.
        next_week_sub = await service.create_submission(
            guild_id=guild_id,
            user_id=producer_id,
            title="Week 50 Beat",
            genre="drill",
            track_url="https://audius.co/p/week50",
            now=week2,
        )
        assert next_week_sub.submission.iso_week == "2026-W50"
        assert next_week_sub.used_this_week == 1


class TestVotesAndRatings:
    async def test_anti_self_vote_and_toggle_upvote(self, service: FeedbackService) -> None:
        created = await service.create_submission(
            guild_id=100,
            user_id=10,
            title="Sub Bass Test",
            genre="dubstep",
            track_url="https://soundcloud.com/u/sub-bass",
        )
        sub_id = created.submission.id

        with pytest.raises(SelfInteractionError, match="upvote your own"):
            await service.toggle_upvote(sub_id, 10)

        with pytest.raises(SelfInteractionError, match="rate your own"):
            await service.rate_submission(sub_id, 10, 5)

        res1 = await service.toggle_upvote(sub_id, 20)
        assert res1.upvoted is True
        assert res1.total_upvotes == 1

        # Toggle off removes upvote cleanly.
        res2 = await service.toggle_upvote(sub_id, 20)
        assert res2.upvoted is False
        assert res2.total_upvotes == 0

    async def test_upsert_ratings_preserves_upvote_and_updates_average(
        self,
        service: FeedbackService,
    ) -> None:
        created = await service.create_submission(
            guild_id=100,
            user_id=10,
            title="Pocket Groove",
            genre="boom-bap",
            track_url="https://artist.bandcamp.com/track/pocket",
        )
        sub_id = created.submission.id

        await service.toggle_upvote(sub_id, 20)
        r1 = await service.rate_submission(sub_id, 20, 4)
        assert r1.avg_rating == 4.0
        assert r1.rating_count == 1
        assert r1.stats.upvotes == 1

        # Updating same user's rating does not increase rating_count.
        r2 = await service.rate_submission(sub_id, 20, 5)
        assert r2.avg_rating == 5.0
        assert r2.rating_count == 1
        assert r2.stats.upvotes == 1

        # Second reviewer rates 3 -> average 4.0 across 2 ratings.
        r3 = await service.rate_submission(sub_id, 21, 3)
        assert r3.avg_rating == 4.0
        assert r3.rating_count == 2

        with pytest.raises(SubmissionValidationError):
            await service.rate_submission(sub_id, 22, 6)

        with pytest.raises(SubmissionNotFoundError):
            await service.rate_submission(99999, 22, 4)


class TestCritiquesAndReputation:
    async def test_critique_length_detail_bonus_and_cooldown(
        self,
        service: FeedbackService,
    ) -> None:
        await service.configure_guild(
            100,
            min_critique_chars=40,
            critique_cooldown_seconds=60,
        )
        sub1 = (
            await service.create_submission(
                guild_id=100,
                user_id=10,
                title="Track A",
                genre="trap",
                track_url="https://soundcloud.com/p/a",
            )
        ).submission
        sub2 = (
            await service.create_submission(
                guild_id=100,
                user_id=11,
                title="Track B",
                genre="house",
                track_url="https://soundcloud.com/p/b",
            )
        ).submission

        t0 = datetime(2026, 12, 3, 15, 0, tzinfo=UTC)

        # Creator cannot review own beat.
        with pytest.raises(SelfInteractionError):
            await service.record_critique(
                sub1.id,
                10,
                "Trying to farm points on my own beat with a long message.",
                now=t0,
            )

        # Too short critique records comment with 0 points.
        short_res = await service.record_critique(sub1.id, 30, "Fire drums!", now=t0)
        assert short_res.recorded is True
        assert short_res.points_awarded == 0
        assert short_res.reason == "too_short"

        # Valid constructive critique awards base points (10).
        good_text = "Great bounce on the hi-hats, maybe duck the 808 slightly under the kick."
        good_res = await service.record_critique(sub1.id, 30, good_text, now=t0)
        assert good_res.points_awarded == CRITIQUE_BASE_POINTS
        assert good_res.reason == "awarded"

        # Second critique 20s later hits anti-spam cooldown -> 0 points.
        cooldown_res = await service.record_critique(
            sub2.id,
            30,
            "Nice chord progression and warm pad textures throughout the chorus section.",
            now=t0 + timedelta(seconds=20),
        )
        assert cooldown_res.recorded is True
        assert cooldown_res.points_awarded == 0
        assert cooldown_res.reason == "cooldown"
        assert cooldown_res.cooldown_remaining_seconds == 40

        # Detailed critique (>= 150 chars) after cooldown earns base + detail bonus (15).
        detailed_text = (
            "The arrangement builds tension very smoothly into the drop at 0:45. "
            "Consider high-passing the reverb return around 250 Hz so the sub-bass stays "
            "focused in mono, and push the snare transient 1.5 dB forward."
        )
        assert len(detailed_text) >= 150
        after_cd = await service.record_critique(
            sub2.id,
            30,
            detailed_text,
            now=t0 + timedelta(seconds=65),
        )
        assert after_cd.points_awarded == CRITIQUE_BASE_POINTS + CRITIQUE_DETAIL_BONUS
        assert after_cd.reason == "awarded"

    async def test_thread_message_filtering_and_deduplication(
        self,
        service: FeedbackService,
    ) -> None:
        await service.configure_guild(100, min_critique_chars=30, critique_cooldown_seconds=0)
        sub = (
            await service.create_submission(
                guild_id=100,
                user_id=10,
                title="Thread Beat",
                genre="lo-fi",
                track_url="https://youtu.be/lofi123",
                channel_id=500,
                message_id=600,
                thread_id=700,
            )
        ).submission

        # Unrelated thread is ignored.
        assert (
            await service.process_thread_message(
                thread_id=999,
                author_id=40,
                is_bot=False,
                body="This is a long enough comment in another thread.",
                message_id=1,
            )
            is None
        )

        # Bot and creator messages are ignored.
        bot_res = await service.process_thread_message(
            thread_id=700,
            author_id=1,
            is_bot=True,
            body="Automated bot message that happens to be quite long.",
            message_id=2,
        )
        assert bot_res is not None
        assert bot_res.reason == "bot"
        assert bot_res.recorded is False

        creator_res = await service.process_thread_message(
            thread_id=700,
            author_id=10,
            is_bot=False,
            body="Thanks everyone for listening to the updated mix!",
            message_id=3,
        )
        assert creator_res is not None
        assert creator_res.reason == "creator"
        assert creator_res.recorded is False

        # Short casual chatter is not recorded as critique.
        chatter_res = await service.process_thread_message(
            thread_id=700,
            author_id=40,
            is_bot=False,
            body="fire!!",
            message_id=4,
        )
        assert chatter_res is not None
        assert chatter_res.reason == "too_short"
        assert chatter_res.recorded is False

        # Valid constructive thread critique is recorded and deduplicated by message_id.
        valid_msg = "Warm Rhodes chords and crisp snare pocket, mix sits nicely."
        ok_res = await service.process_thread_message(
            thread_id=700,
            author_id=40,
            is_bot=False,
            body=valid_msg,
            message_id=5,
        )
        assert ok_res is not None
        assert ok_res.recorded is True
        assert ok_res.points_awarded == CRITIQUE_BASE_POINTS

        dup_res = await service.process_thread_message(
            thread_id=700,
            author_id=40,
            is_bot=False,
            body=valid_msg,
            message_id=5,
        )
        assert dup_res is not None
        assert dup_res.recorded is False
        assert dup_res.reason == "duplicate"

        details = await service.get_track_details(sub.id)
        assert details.entry.critique_count == 1
