"""Core business logic for beat submissions, votes, critiques, leaderboards, and recaps."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from beat_feedback.db import (
    CommentRecord,
    FeedbackRepository,
    GuildSettings,
    ReviewerAggregate,
    SourceType,
    SubmissionRecord,
    SubmissionWithMetrics,
    WeeklySnapshotRecord,
)
from beat_feedback.services.validation import (
    SubmissionValidationError,
    normalize_genre,
    validate_submission_input,
)

CRITIQUE_BASE_POINTS = 10
CRITIQUE_DETAIL_THRESHOLD = 150
CRITIQUE_DETAIL_BONUS = 5

BAYESIAN_PRIOR_COUNT = 3.0
DEFAULT_GLOBAL_RATING = 3.5

UPVOTE_WEIGHT = 3.0
RATING_WEIGHT = 5.0
CRITIQUE_WEIGHT = 2.5

CritiqueStatus = Literal["awarded", "too_short", "cooldown", "bot", "creator", "duplicate"]


class FeedbackError(Exception):
    """Base domain exception for beat feedback business rules."""


class SubmissionNotFoundError(FeedbackError):
    """Raised when a requested submission ID cannot be found."""


class SubmissionLimitError(FeedbackError):
    """Raised when a producer exceeds the weekly submission cap."""


class SelfInteractionError(FeedbackError):
    """Raised when a user tries to upvote, rate, or earn critique points on their own track."""


class GuildConfigurationError(FeedbackError):
    """Raised when guild settings parameters are invalid."""


def iso_week_for_datetime(dt: datetime | None = None) -> str:
    """Return the UTC ISO week string ``YYYY-Www`` for a timestamp."""
    target = (dt or datetime.now(UTC)).astimezone(UTC)
    iso = target.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def iso_week_start_utc(iso_week: str) -> datetime:
    """Return Monday 00:00:00 UTC for an ISO week string ``YYYY-Www``."""
    match = re.fullmatch(r"(\d{4})-W(\d{2})", iso_week.strip())
    if match is None:
        raise ValueError(f"Invalid ISO week format: {iso_week!r}. Expected YYYY-Www.")
    year = int(match.group(1))
    week = int(match.group(2))
    return datetime.fromisocalendar(year, week, 1).replace(tzinfo=UTC)


def _parse_iso_datetime(raw_iso: str) -> datetime:
    dt = datetime.fromisoformat(raw_iso)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_bayesian_rating(
    avg_rating: float | None,
    rating_count: int,
    *,
    global_mean: float | None = None,
    prior_count: float = BAYESIAN_PRIOR_COUNT,
) -> float:
    """Compute IMDb-style Bayesian weighted average rating (0.0 when unrated)."""
    if rating_count <= 0 or avg_rating is None:
        return 0.0
    prior_mean = global_mean if global_mean is not None else DEFAULT_GLOBAL_RATING
    bayesian = (rating_count * avg_rating + prior_count * prior_mean) / (rating_count + prior_count)
    return round(bayesian, 2)


def compute_weighted_score(
    *,
    upvotes: int,
    avg_rating: float | None,
    rating_count: int,
    critique_count: int,
    prior_count: float = BAYESIAN_PRIOR_COUNT,
) -> float:
    """Compute composite leaderboard score from upvotes, confidence rating, and critiques."""
    upvote_component = upvotes * UPVOTE_WEIGHT
    critique_component = critique_count * CRITIQUE_WEIGHT
    if rating_count > 0 and avg_rating is not None:
        rating_component = (
            (rating_count * max(0.0, avg_rating - 1.0)) / (rating_count + prior_count)
        ) * RATING_WEIGHT
    else:
        rating_component = 0.0
    return round(upvote_component + rating_component + critique_component, 2)


def calculate_critique_points(char_count: int, min_critique_chars: int) -> int:
    """Return reputation points earned for a critique of length ``char_count``."""
    if char_count < min_critique_chars:
        return 0
    bonus = (
        CRITIQUE_DETAIL_BONUS
        if char_count >= max(min_critique_chars, CRITIQUE_DETAIL_THRESHOLD)
        else 0
    )
    return CRITIQUE_BASE_POINTS + bonus


@dataclass(frozen=True, slots=True)
class LeaderboardEntry:
    """Ranked track entry with raw metrics, Bayesian rating, and weighted score."""

    rank: int
    submission: SubmissionRecord
    upvotes: int
    rating_count: int
    avg_rating: float | None
    bayesian_rating: float
    critique_count: int
    weighted_score: float


@dataclass(frozen=True, slots=True)
class ReviewerLeaderboardEntry:
    """Ranked reviewer entry ordered by earned reputation points."""

    rank: int
    user_id: int
    total_points: int
    qualifying_critiques: int
    total_comments: int
    total_chars: int


@dataclass(frozen=True, slots=True)
class TrackDetails:
    """Detailed track stats plus recent critique comments."""

    entry: LeaderboardEntry
    recent_comments: list[CommentRecord]


@dataclass(frozen=True, slots=True)
class SubmissionCreationResult:
    """Result returned after creating a track submission."""

    submission: SubmissionRecord
    used_this_week: int
    weekly_limit: int


@dataclass(frozen=True, slots=True)
class VoteToggleResult:
    """Result returned after toggling an upvote on a submission."""

    submission: SubmissionRecord
    upvoted: bool
    total_upvotes: int
    stats: LeaderboardEntry


@dataclass(frozen=True, slots=True)
class RatingResult:
    """Result returned after submitting or updating a 1-5 star rating."""

    submission: SubmissionRecord
    user_rating: int
    avg_rating: float
    rating_count: int
    bayesian_rating: float
    stats: LeaderboardEntry


@dataclass(frozen=True, slots=True)
class CritiqueResult:
    """Outcome of processing or recording a critique comment."""

    recorded: bool
    comment: CommentRecord | None
    points_awarded: int
    reason: CritiqueStatus
    cooldown_remaining_seconds: int = 0


@dataclass(frozen=True, slots=True)
class WeeklyRecapSummary:
    """Structured weekly ISO recap payload serialized into ``weekly_snapshots.summary_json``."""

    guild_id: int
    iso_week: str
    generated_at: str
    total_submissions: int
    total_votes: int
    total_critiques: int
    top_tracks: list[dict[str, object]]
    top_reviewers: list[dict[str, object]]

    def to_json(self) -> str:
        """Serialize summary to stable JSON string."""
        return json.dumps(asdict(self), separators=(",", ":"), sort_keys=True)

    @classmethod
    def from_json(cls, payload: str) -> WeeklyRecapSummary:
        """Deserialize summary from JSON stored in ``weekly_snapshots``."""
        raw = json.loads(payload)
        return cls(
            guild_id=int(raw["guild_id"]),
            iso_week=str(raw["iso_week"]),
            generated_at=str(raw["generated_at"]),
            total_submissions=int(raw["total_submissions"]),
            total_votes=int(raw["total_votes"]),
            total_critiques=int(raw["total_critiques"]),
            top_tracks=list(raw["top_tracks"]),
            top_reviewers=list(raw["top_reviewers"]),
        )


@dataclass(frozen=True, slots=True)
class RecapGenerationResult:
    """Result of idempotent weekly recap snapshot generation."""

    snapshot: WeeklySnapshotRecord
    summary: WeeklyRecapSummary
    created: bool


def _to_leaderboard_entry(
    item: SubmissionWithMetrics,
    *,
    global_mean: float | None,
    rank: int = 0,
) -> LeaderboardEntry:
    bayesian = compute_bayesian_rating(
        item.avg_rating,
        item.rating_count,
        global_mean=global_mean,
    )
    score = compute_weighted_score(
        upvotes=item.upvotes,
        avg_rating=item.avg_rating,
        rating_count=item.rating_count,
        critique_count=item.critique_count,
    )
    return LeaderboardEntry(
        rank=rank,
        submission=item.submission,
        upvotes=item.upvotes,
        rating_count=item.rating_count,
        avg_rating=round(item.avg_rating, 2) if item.avg_rating is not None else None,
        bayesian_rating=bayesian,
        critique_count=item.critique_count,
        weighted_score=score,
    )


def _rank_submissions(
    items: list[SubmissionWithMetrics],
    *,
    global_mean: float | None,
    limit: int,
) -> list[LeaderboardEntry]:
    scored = [_to_leaderboard_entry(item, global_mean=global_mean) for item in items]
    scored.sort(
        key=lambda entry: (
            -entry.weighted_score,
            -entry.upvotes,
            -entry.bayesian_rating,
            -entry.critique_count,
            entry.submission.created_at,
            entry.submission.id,
        )
    )
    ranked: list[LeaderboardEntry] = []
    for idx, entry in enumerate(scored[:limit], start=1):
        ranked.append(
            LeaderboardEntry(
                rank=idx,
                submission=entry.submission,
                upvotes=entry.upvotes,
                rating_count=entry.rating_count,
                avg_rating=entry.avg_rating,
                bayesian_rating=entry.bayesian_rating,
                critique_count=entry.critique_count,
                weighted_score=entry.weighted_score,
            )
        )
    return ranked


def _to_reviewer_entries(
    rows: list[ReviewerAggregate],
    *,
    limit: int,
) -> list[ReviewerLeaderboardEntry]:
    return [
        ReviewerLeaderboardEntry(
            rank=idx,
            user_id=row.author_id,
            total_points=row.total_points,
            qualifying_critiques=row.qualifying_critiques,
            total_comments=row.total_comments,
            total_chars=row.total_chars,
        )
        for idx, row in enumerate(rows[:limit], start=1)
    ]


class FeedbackService:
    """Orchestrates beat feedback rules, leaderboards, and weekly recap generation."""

    def __init__(self, repository: FeedbackRepository) -> None:
        self._repo = repository

    @property
    def repository(self) -> FeedbackRepository:
        """Expose underlying repository."""
        return self._repo

    async def get_guild_settings(self, guild_id: int) -> GuildSettings:
        """Get existing guild settings or create default configuration."""
        return await self._repo.get_or_create_guild_settings(guild_id)

    async def list_configured_guilds(self) -> list[GuildSettings]:
        """Return all configured guild settings records."""
        return await self._repo.list_configured_guilds()

    async def configure_guild(
        self,
        guild_id: int,
        *,
        showcase_channel_id: int | None = None,
        recap_channel_id: int | None = None,
        weekly_submission_limit: int | None = None,
        min_critique_chars: int | None = None,
        critique_cooldown_seconds: int | None = None,
        recap_day_utc: int | None = None,
        recap_hour_utc: int | None = None,
    ) -> GuildSettings:
        """Update guild settings while preserving unspecified fields."""
        current = await self._repo.get_or_create_guild_settings(guild_id)

        new_limit = (
            weekly_submission_limit
            if weekly_submission_limit is not None
            else current.weekly_submission_limit
        )
        new_min_chars = (
            min_critique_chars if min_critique_chars is not None else current.min_critique_chars
        )
        new_cooldown = (
            critique_cooldown_seconds
            if critique_cooldown_seconds is not None
            else current.critique_cooldown_seconds
        )
        new_day = recap_day_utc if recap_day_utc is not None else current.recap_day_utc
        new_hour = recap_hour_utc if recap_hour_utc is not None else current.recap_hour_utc

        if new_limit < 1 or new_limit > 20:
            raise GuildConfigurationError("Weekly submission cap must be between 1 and 20.")
        if new_min_chars < 10 or new_min_chars > 500:
            raise GuildConfigurationError(
                "Minimum critique length must be between 10 and 500 characters."
            )
        if new_cooldown < 0 or new_cooldown > 3600:
            raise GuildConfigurationError("Critique cooldown must be between 0 and 3600 seconds.")
        if new_day < 0 or new_day > 6:
            raise GuildConfigurationError("Recap day UTC must be between 0 (Mon) and 6 (Sun).")
        if new_hour < 0 or new_hour > 23:
            raise GuildConfigurationError("Recap hour UTC must be between 0 and 23.")

        return await self._repo.upsert_guild_settings(
            guild_id=guild_id,
            showcase_channel_id=(
                showcase_channel_id
                if showcase_channel_id is not None
                else current.showcase_channel_id
            ),
            recap_channel_id=(
                recap_channel_id if recap_channel_id is not None else current.recap_channel_id
            ),
            weekly_submission_limit=new_limit,
            min_critique_chars=new_min_chars,
            critique_cooldown_seconds=new_cooldown,
            recap_day_utc=new_day,
            recap_hour_utc=new_hour,
        )

    async def create_submission(
        self,
        *,
        guild_id: int,
        user_id: int,
        title: str,
        genre: str,
        bpm: int | None = None,
        notes: str | None = None,
        attachment_url: str | None = None,
        attachment_filename: str | None = None,
        attachment_size: int | None = None,
        attachment_content_type: str | None = None,
        track_url: str | None = None,
        channel_id: int = 0,
        message_id: int = 0,
        thread_id: int | None = None,
        now: datetime | None = None,
    ) -> SubmissionCreationResult:
        """Validate input, enforce per-user weekly submission cap, and persist submission."""
        validated = validate_submission_input(
            title=title,
            genre=genre,
            bpm=bpm,
            notes=notes,
            attachment_url=attachment_url,
            attachment_filename=attachment_filename,
            attachment_size=attachment_size,
            attachment_content_type=attachment_content_type,
            track_url=track_url,
        )

        settings = await self._repo.get_or_create_guild_settings(guild_id)
        timestamp = (now or datetime.now(UTC)).astimezone(UTC)
        iso_week = iso_week_for_datetime(timestamp)

        used_count = await self._repo.count_user_submissions_in_week(guild_id, user_id, iso_week)
        if used_count >= settings.weekly_submission_limit:
            raise SubmissionLimitError(
                f"Weekly limit reached: you have submitted {used_count}/"
                f"{settings.weekly_submission_limit} tracks in {iso_week}."
            )

        source_type: SourceType = validated.source_type
        submission = await self._repo.create_submission(
            guild_id=guild_id,
            user_id=user_id,
            title=validated.title,
            genre=validated.genre,
            bpm=validated.bpm,
            source_type=source_type,
            source_url=validated.source_url,
            notes=validated.notes,
            channel_id=channel_id,
            message_id=message_id,
            thread_id=thread_id,
            iso_week=iso_week,
            created_at=timestamp.isoformat(),
        )
        return SubmissionCreationResult(
            submission=submission,
            used_this_week=used_count + 1,
            weekly_limit=settings.weekly_submission_limit,
        )

    async def attach_discord_message(
        self,
        submission_id: int,
        *,
        channel_id: int,
        message_id: int,
        thread_id: int | None,
    ) -> SubmissionRecord:
        """Associate Discord channel, message, and thread IDs with an existing submission."""
        updated = await self._repo.update_submission_discord_refs(
            submission_id,
            channel_id=channel_id,
            message_id=message_id,
            thread_id=thread_id,
        )
        if updated is None:
            raise SubmissionNotFoundError(f"Track #{submission_id} was not found.")
        return updated

    async def rollback_submission(self, submission_id: int) -> bool:
        """Delete a submission if Discord message posting failed."""
        return await self._repo.delete_submission(submission_id)

    async def get_submission(self, submission_id: int) -> SubmissionRecord:
        """Fetch a submission or raise ``SubmissionNotFoundError``."""
        submission = await self._repo.get_submission(submission_id)
        if submission is None:
            raise SubmissionNotFoundError(f"Track #{submission_id} was not found.")
        return submission

    async def get_submission_by_thread(self, thread_id: int) -> SubmissionRecord | None:
        """Lookup submission by Discord thread ID."""
        return await self._repo.get_submission_by_thread(thread_id)

    async def toggle_upvote(
        self,
        submission_id: int,
        user_id: int,
        *,
        now: datetime | None = None,
    ) -> VoteToggleResult:
        """Toggle a user's upvote on a submission while blocking self-votes."""
        submission = await self.get_submission(submission_id)
        if submission.user_id == user_id:
            raise SelfInteractionError("You cannot upvote your own beat submission.")

        now_iso = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        upvoted, total_upvotes = await self._repo.toggle_upvote(
            submission_id,
            user_id,
            now_iso=now_iso,
        )
        details = await self.get_track_details(submission_id)
        return VoteToggleResult(
            submission=submission,
            upvoted=upvoted,
            total_upvotes=total_upvotes,
            stats=details.entry,
        )

    async def rate_submission(
        self,
        submission_id: int,
        user_id: int,
        rating: int,
        *,
        now: datetime | None = None,
    ) -> RatingResult:
        """Insert or update a 1-5 star rating while blocking self-ratings."""
        if isinstance(rating, bool) or not isinstance(rating, int) or rating < 1 or rating > 5:
            raise SubmissionValidationError("Rating must be a whole number from 1 to 5.")

        submission = await self.get_submission(submission_id)
        if submission.user_id == user_id:
            raise SelfInteractionError("You cannot rate your own beat submission.")

        now_iso = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        avg_rating, rating_count = await self._repo.upsert_rating(
            submission_id,
            user_id,
            rating,
            now_iso=now_iso,
        )
        details = await self.get_track_details(submission_id)
        return RatingResult(
            submission=submission,
            user_rating=rating,
            avg_rating=round(avg_rating, 2),
            rating_count=rating_count,
            bayesian_rating=details.entry.bayesian_rating,
            stats=details.entry,
        )

    async def record_critique(
        self,
        submission_id: int,
        author_id: int,
        body: str,
        *,
        message_id: int | None = None,
        now: datetime | None = None,
    ) -> CritiqueResult:
        """Record a critique comment and award reviewer reputation points when eligible."""
        submission = await self.get_submission(submission_id)
        if author_id == submission.user_id:
            raise SelfInteractionError("You cannot earn critique feedback on your own beat.")

        normalized_body = re.sub(r"\s+", " ", body.strip())
        if not normalized_body:
            raise SubmissionValidationError("Critique text cannot be empty.")

        if message_id is not None:
            existing = await self._repo.get_comment_by_message_id(message_id)
            if existing is not None:
                return CritiqueResult(
                    recorded=False,
                    comment=existing,
                    points_awarded=0,
                    reason="duplicate",
                )

        settings = await self._repo.get_or_create_guild_settings(submission.guild_id)
        timestamp = (now or datetime.now(UTC)).astimezone(UTC)
        char_count = len(normalized_body)

        reason: CritiqueStatus
        cooldown_remaining = 0
        points_awarded = 0

        if char_count < settings.min_critique_chars:
            reason = "too_short"
        else:
            last_awarded = await self._repo.get_last_awarded_comment(
                submission.guild_id,
                author_id,
            )
            if last_awarded is not None and settings.critique_cooldown_seconds > 0:
                elapsed = (timestamp - _parse_iso_datetime(last_awarded.created_at)).total_seconds()
                if elapsed < settings.critique_cooldown_seconds:
                    reason = "cooldown"
                    cooldown_remaining = max(
                        1,
                        math.ceil(settings.critique_cooldown_seconds - elapsed),
                    )
                else:
                    points_awarded = calculate_critique_points(
                        char_count,
                        settings.min_critique_chars,
                    )
                    reason = "awarded"
            else:
                points_awarded = calculate_critique_points(
                    char_count,
                    settings.min_critique_chars,
                )
                reason = "awarded"

        comment = await self._repo.create_comment(
            submission_id=submission_id,
            author_id=author_id,
            message_id=message_id,
            body=normalized_body,
            char_count=char_count,
            points_awarded=points_awarded,
            created_at=timestamp.isoformat(),
        )
        return CritiqueResult(
            recorded=True,
            comment=comment,
            points_awarded=points_awarded,
            reason=reason,
            cooldown_remaining_seconds=cooldown_remaining,
        )

    async def process_thread_message(
        self,
        *,
        thread_id: int,
        author_id: int,
        is_bot: bool,
        body: str,
        message_id: int,
        now: datetime | None = None,
    ) -> CritiqueResult | None:
        """Evaluate a Discord thread message as a potential constructive critique.

        Returns ``None`` if ``thread_id`` does not belong to a tracked beat submission.
        Ignores bots, track creators, and short casual replies below ``min_critique_chars``.
        """
        submission = await self._repo.get_submission_by_thread(thread_id)
        if submission is None:
            return None

        if is_bot:
            return CritiqueResult(recorded=False, comment=None, points_awarded=0, reason="bot")
        if author_id == submission.user_id:
            return CritiqueResult(recorded=False, comment=None, points_awarded=0, reason="creator")

        normalized_body = re.sub(r"\s+", " ", body.strip())
        settings = await self._repo.get_or_create_guild_settings(submission.guild_id)
        if len(normalized_body) < settings.min_critique_chars:
            return CritiqueResult(
                recorded=False,
                comment=None,
                points_awarded=0,
                reason="too_short",
            )

        return await self.record_critique(
            submission.id,
            author_id,
            normalized_body,
            message_id=message_id,
            now=now,
        )

    async def get_track_details(
        self,
        submission_id: int,
        *,
        guild_id: int | None = None,
        comment_limit: int = 5,
    ) -> TrackDetails:
        """Fetch full stats, weighted score, and recent critiques for a submission."""
        metrics = await self._repo.get_submission_with_metrics(submission_id)
        if metrics is None or (guild_id is not None and metrics.submission.guild_id != guild_id):
            raise SubmissionNotFoundError(f"Track #{submission_id} was not found in this server.")

        global_mean = await self._repo.get_guild_mean_rating(metrics.submission.guild_id)
        entry = _to_leaderboard_entry(metrics, global_mean=global_mean, rank=1)
        comments = await self._repo.list_comments_for_submission(
            submission_id,
            limit=comment_limit,
        )
        return TrackDetails(entry=entry, recent_comments=comments)

    async def get_user_beats(
        self,
        guild_id: int,
        user_id: int,
        *,
        limit: int = 10,
        now: datetime | None = None,
    ) -> tuple[list[LeaderboardEntry], int, int, str]:
        """Return a producer's submissions plus weekly quota status ``(used, cap, iso_week)``."""
        settings = await self._repo.get_or_create_guild_settings(guild_id)
        current_week = iso_week_for_datetime(now)
        used = await self._repo.count_user_submissions_in_week(guild_id, user_id, current_week)
        global_mean = await self._repo.get_guild_mean_rating(guild_id)
        rows = await self._repo.list_user_submissions(guild_id, user_id, limit=limit)
        entries = [
            _to_leaderboard_entry(row, global_mean=global_mean, rank=idx)
            for idx, row in enumerate(rows, start=1)
        ]
        return entries, used, settings.weekly_submission_limit, current_week

    async def get_track_leaderboard(
        self,
        guild_id: int,
        *,
        period: Literal["week", "all_time"] = "week",
        iso_week: str | None = None,
        genre: str | None = None,
        limit: int = 10,
        now: datetime | None = None,
    ) -> list[LeaderboardEntry]:
        """Return weighted track leaderboard for either the current ISO week or all time."""
        target_week: str | None = (
            iso_week or iso_week_for_datetime(now) if period == "week" else None
        )

        normalized_genre = normalize_genre(genre) if genre is not None and genre.strip() else None
        global_mean = await self._repo.get_guild_mean_rating(guild_id, iso_week=target_week)
        rows = await self._repo.list_submissions_with_metrics(
            guild_id,
            iso_week=target_week,
            genre=normalized_genre,
        )
        return _rank_submissions(rows, global_mean=global_mean, limit=limit)

    async def get_reviewer_leaderboard(
        self,
        guild_id: int,
        *,
        iso_week: str | None = None,
        limit: int = 10,
    ) -> list[ReviewerLeaderboardEntry]:
        """Return top reviewers ranked by reputation points and qualifying critiques."""
        rows = await self._repo.list_reviewer_aggregates(guild_id, iso_week=iso_week)
        return _to_reviewer_entries(rows, limit=limit)

    async def determine_due_recap_week(
        self,
        settings: GuildSettings,
        *,
        now: datetime | None = None,
    ) -> str | None:
        """Return the ISO week string due for recap posting, or ``None`` if up to date."""
        now_utc = (now or datetime.now(UTC)).astimezone(UTC)
        current_week = iso_week_for_datetime(now_utc)
        scheduled_current = iso_week_start_utc(current_week) + timedelta(
            days=settings.recap_day_utc,
            hours=settings.recap_hour_utc,
        )

        if now_utc >= scheduled_current:
            existing = await self._repo.get_weekly_snapshot(settings.guild_id, current_week)
            if existing is None:
                return current_week
            return None

        # Catch up the immediately preceding week if the bot was offline during recap window
        # and that week actually had track submissions.
        previous_week = iso_week_for_datetime(now_utc - timedelta(days=7))
        existing_prev = await self._repo.get_weekly_snapshot(settings.guild_id, previous_week)
        if existing_prev is None:
            prev_submissions = await self._repo.list_submissions_with_metrics(
                settings.guild_id,
                iso_week=previous_week,
            )
            if prev_submissions:
                return previous_week

        return None

    async def generate_weekly_recap(
        self,
        guild_id: int,
        *,
        iso_week: str | None = None,
        top_limit: int = 5,
        now: datetime | None = None,
    ) -> RecapGenerationResult:
        """Generate and idempotently persist a weekly ISO recap snapshot."""
        timestamp = (now or datetime.now(UTC)).astimezone(UTC)
        target_week = iso_week or iso_week_for_datetime(timestamp)

        existing = await self._repo.get_weekly_snapshot(guild_id, target_week)
        if existing is not None:
            return RecapGenerationResult(
                snapshot=existing,
                summary=WeeklyRecapSummary.from_json(existing.summary_json),
                created=False,
            )

        all_week_tracks = await self._repo.list_submissions_with_metrics(
            guild_id,
            iso_week=target_week,
        )
        global_mean = await self._repo.get_guild_mean_rating(guild_id, iso_week=target_week)
        ranked_tracks = _rank_submissions(
            all_week_tracks,
            global_mean=global_mean,
            limit=top_limit,
        )
        top_reviewers = await self.get_reviewer_leaderboard(
            guild_id,
            iso_week=target_week,
            limit=top_limit,
        )

        total_votes = sum(item.upvotes + item.rating_count for item in all_week_tracks)
        total_critiques = sum(item.critique_count for item in all_week_tracks)

        summary = WeeklyRecapSummary(
            guild_id=guild_id,
            iso_week=target_week,
            generated_at=timestamp.isoformat(),
            total_submissions=len(all_week_tracks),
            total_votes=total_votes,
            total_critiques=total_critiques,
            top_tracks=[
                {
                    "rank": entry.rank,
                    "submission_id": entry.submission.id,
                    "user_id": entry.submission.user_id,
                    "title": entry.submission.title,
                    "genre": entry.submission.genre,
                    "bpm": entry.submission.bpm,
                    "upvotes": entry.upvotes,
                    "avg_rating": entry.avg_rating,
                    "rating_count": entry.rating_count,
                    "bayesian_rating": entry.bayesian_rating,
                    "critique_count": entry.critique_count,
                    "weighted_score": entry.weighted_score,
                }
                for entry in ranked_tracks
            ],
            top_reviewers=[
                {
                    "rank": reviewer.rank,
                    "user_id": reviewer.user_id,
                    "total_points": reviewer.total_points,
                    "qualifying_critiques": reviewer.qualifying_critiques,
                    "total_comments": reviewer.total_comments,
                    "total_chars": reviewer.total_chars,
                }
                for reviewer in top_reviewers
            ],
        )

        snapshot, created = await self._repo.create_weekly_snapshot_if_missing(
            guild_id,
            target_week,
            summary.to_json(),
            posted_at=timestamp.isoformat(),
        )
        final_summary = summary if created else WeeklyRecapSummary.from_json(snapshot.summary_json)
        return RecapGenerationResult(snapshot=snapshot, summary=final_summary, created=created)
