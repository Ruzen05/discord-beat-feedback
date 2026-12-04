"""Tests for weighted track leaderboards, reviewer rankings, and idempotent ISO recaps."""

from __future__ import annotations

from datetime import UTC, datetime

from beat_feedback.services.feedback import (
    FeedbackService,
    WeeklyRecapSummary,
    compute_bayesian_rating,
    iso_week_for_datetime,
)


class TestWeightedTrackAndReviewerLeaderboards:
    async def test_bayesian_and_weighted_ranking_orders_fairly(
        self,
        service: FeedbackService,
    ) -> None:
        guild_id = 555
        now = datetime(2026, 12, 3, 14, 0, tzinfo=UTC)  # 2026-W49
        await service.configure_guild(
            guild_id,
            weekly_submission_limit=10,
            min_critique_chars=25,
            critique_cooldown_seconds=0,
        )

        # Track A: 1 rating of 5.0 (high raw avg, low sample size)
        track_a = (
            await service.create_submission(
                guild_id=guild_id,
                user_id=1,
                title="One-Vote Wonder",
                genre="trap",
                track_url="https://soundcloud.com/u/a",
                now=now,
            )
        ).submission
        await service.rate_submission(track_a.id, 100, 5, now=now)

        # Track B: 5 ratings averaging 4.8 + 2 upvotes + 2 critiques -> clear winner
        track_b = (
            await service.create_submission(
                guild_id=guild_id,
                user_id=2,
                title="Consistent Hit",
                genre="hip hop",
                track_url="https://soundcloud.com/u/b",
                now=now,
            )
        ).submission
        for idx, rating in enumerate([5, 5, 5, 5, 4], start=200):
            await service.rate_submission(track_b.id, idx, rating, now=now)
        await service.toggle_upvote(track_b.id, 200, now=now)
        await service.toggle_upvote(track_b.id, 201, now=now)
        await service.record_critique(
            track_b.id,
            200,
            "Tight low end and punchy transient shaping on the kick.",
            now=now,
        )
        await service.record_critique(
            track_b.id,
            201,
            "Really solid stereo width on the chorus synth layers.",
            now=now,
        )

        # Track C: 1 rating of 1.0, 0 upvotes -> lowest score
        track_c = (
            await service.create_submission(
                guild_id=guild_id,
                user_id=3,
                title="Rough Sketch",
                genre="trap",
                track_url="https://soundcloud.com/u/c",
                now=now,
            )
        ).submission
        await service.rate_submission(track_c.id, 300, 1, now=now)

        # Verify Bayesian helper behavior directly.
        assert compute_bayesian_rating(4.8, 5) > compute_bayesian_rating(5.0, 1)

        weekly = await service.get_track_leaderboard(guild_id, period="week", now=now)
        assert [e.submission.id for e in weekly] == [track_b.id, track_a.id, track_c.id]
        assert weekly[0].rank == 1
        assert weekly[0].bayesian_rating > weekly[1].bayesian_rating

        # Genre filter normalizes aliases ("Hip Hop" -> "hip-hop").
        hiphop_only = await service.get_track_leaderboard(
            guild_id,
            period="week",
            genre="Hip Hop",
            now=now,
        )
        assert [e.submission.id for e in hiphop_only] == [track_b.id]

        # Reviewer leaderboard aggregates points & excludes 0-point noise.
        await service.record_critique(track_a.id, 299, "short", now=now)
        reviewers = await service.get_reviewer_leaderboard(guild_id, iso_week="2026-W49")
        assert [r.user_id for r in reviewers] == [200, 201]
        assert all(r.total_points == 10 for r in reviewers)

    async def test_weekly_vs_all_time_period_filtering(
        self,
        service: FeedbackService,
    ) -> None:
        guild_id = 777
        w48 = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)  # 2026-W48
        w49 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)  # 2026-W49

        old_sub = (
            await service.create_submission(
                guild_id=guild_id,
                user_id=1,
                title="Last Week Gem",
                genre="house",
                track_url="https://soundcloud.com/u/old",
                now=w48,
            )
        ).submission
        await service.toggle_upvote(old_sub.id, 50, now=w48)
        await service.toggle_upvote(old_sub.id, 51, now=w48)

        new_sub = (
            await service.create_submission(
                guild_id=guild_id,
                user_id=2,
                title="Fresh Track",
                genre="house",
                track_url="https://soundcloud.com/u/new",
                now=w49,
            )
        ).submission

        week_board = await service.get_track_leaderboard(guild_id, period="week", now=w49)
        assert [e.submission.id for e in week_board] == [new_sub.id]

        all_time = await service.get_track_leaderboard(guild_id, period="all_time", now=w49)
        assert [e.submission.id for e in all_time] == [old_sub.id, new_sub.id]


class TestIsoWeeksAndIdempotentRecaps:
    def test_iso_week_year_boundary(self) -> None:
        # 2025-12-29 is Monday of ISO week 2026-W01.
        assert iso_week_for_datetime(datetime(2025, 12, 29, 10, 0, tzinfo=UTC)) == "2026-W01"

    async def test_determine_due_recap_week_and_idempotent_generation(
        self,
        service: FeedbackService,
    ) -> None:
        guild_id = 888
        settings = await service.configure_guild(
            guild_id,
            showcase_channel_id=1001,
            recap_channel_id=1002,
            recap_day_utc=6,  # Sunday
            recap_hour_utc=18,  # 18:00 UTC
            min_critique_chars=20,
        )

        # Sunday 2026-12-06 is the end of 2026-W49.
        before_slot = datetime(2026, 12, 6, 17, 59, tzinfo=UTC)
        at_slot = datetime(2026, 12, 6, 18, 5, tzinfo=UTC)
        during_week = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)

        sub = (
            await service.create_submission(
                guild_id=guild_id,
                user_id=10,
                title="Sunday Finale",
                genre="techno",
                track_url="https://audius.co/u/finale",
                now=during_week,
            )
        ).submission
        await service.toggle_upvote(sub.id, 20, now=during_week)
        await service.record_critique(
            sub.id,
            20,
            "Driving kick and crisp percussion layering.",
            now=during_week,
        )

        # Before Sunday 18:00 UTC (and no missed previous week submissions) -> not due yet.
        assert await service.determine_due_recap_week(settings, now=before_slot) is None

        # At/after Sunday 18:00 UTC -> 2026-W49 is due.
        due = await service.determine_due_recap_week(settings, now=at_slot)
        assert due == "2026-W49"

        # Generate snapshot -> created=True, valid summary JSON.
        recap1 = await service.generate_weekly_recap(guild_id, iso_week=due, now=at_slot)
        assert recap1.created is True
        assert recap1.snapshot.iso_week == "2026-W49"
        parsed = WeeklyRecapSummary.from_json(recap1.snapshot.summary_json)
        assert parsed.total_submissions == 1
        assert parsed.total_votes == 1
        assert parsed.total_critiques == 1
        assert parsed.top_tracks[0]["title"] == "Sunday Finale"
        assert parsed.top_reviewers[0]["user_id"] == 20

        # Calling generate_weekly_recap again is strictly idempotent.
        recap2 = await service.generate_weekly_recap(guild_id, iso_week="2026-W49", now=at_slot)
        assert recap2.created is False
        assert recap2.snapshot.id == recap1.snapshot.id

        # No longer due once snapshot exists.
        assert await service.determine_due_recap_week(settings, now=at_slot) is None

    async def test_missed_recap_catchup_next_week(self, service: FeedbackService) -> None:
        guild_id = 889
        settings = await service.configure_guild(
            guild_id,
            showcase_channel_id=1001,
            recap_day_utc=6,
            recap_hour_utc=18,
        )
        # Submission happened in 2026-W49; bot checks on Monday 2026-12-07 (2026-W50).
        w49_time = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
        w50_monday = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
        await service.create_submission(
            guild_id=guild_id,
            user_id=10,
            title="Missed Sunday Track",
            genre="ambient",
            track_url="https://soundcloud.com/u/ambient",
            now=w49_time,
        )

        due = await service.determine_due_recap_week(settings, now=w50_monday)
        assert due == "2026-W49"
