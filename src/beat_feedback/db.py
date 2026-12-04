"""Async SQLite database manager, versioned migrations, and parameterized repository."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import aiosqlite

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
SourceType = Literal["attachment", "url"]


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class GuildSettings:
    """Per-guild configuration stored in ``guild_settings``."""

    guild_id: int
    showcase_channel_id: int | None
    recap_channel_id: int | None
    weekly_submission_limit: int
    min_critique_chars: int
    critique_cooldown_seconds: int
    recap_day_utc: int
    recap_hour_utc: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class SubmissionRecord:
    """Database record representing a beat submission."""

    id: int
    guild_id: int
    user_id: int
    title: str
    genre: str
    bpm: int | None
    source_type: SourceType
    source_url: str
    notes: str
    channel_id: int
    message_id: int
    thread_id: int | None
    iso_week: str
    created_at: str


@dataclass(frozen=True, slots=True)
class VoteRecord:
    """Database record representing a user's upvote and/or star rating on a submission."""

    id: int
    submission_id: int
    user_id: int
    is_upvote: bool
    rating: int | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class CommentRecord:
    """Database record representing a feedback critique comment."""

    id: int
    submission_id: int
    author_id: int
    message_id: int | None
    body: str
    char_count: int
    points_awarded: int
    created_at: str


@dataclass(frozen=True, slots=True)
class SubmissionWithMetrics:
    """Submission joined with raw vote, rating, and critique aggregates."""

    submission: SubmissionRecord
    upvotes: int
    rating_count: int
    avg_rating: float | None
    critique_count: int


@dataclass(frozen=True, slots=True)
class ReviewerAggregate:
    """Aggregated critique reputation metrics for a reviewer."""

    author_id: int
    total_points: int
    qualifying_critiques: int
    total_comments: int
    total_chars: int


@dataclass(frozen=True, slots=True)
class WeeklySnapshotRecord:
    """Persisted weekly ISO recap snapshot."""

    id: int
    guild_id: int
    iso_week: str
    summary_json: str
    posted_at: str


class DatabaseManager:
    """Manages an async SQLite connection with WAL mode, foreign keys, and migrations."""

    def __init__(
        self,
        database_path: Path | str,
        migrations_dir: Path | None = None,
    ) -> None:
        self._database_path = str(database_path)
        self._migrations_dir = migrations_dir or DEFAULT_MIGRATIONS_DIR
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def database_path(self) -> str:
        """Return configured SQLite database path string."""
        return self._database_path

    @property
    def connection(self) -> aiosqlite.Connection:
        """Return active SQLite connection or raise if not connected."""
        if self._conn is None:
            raise RuntimeError("DatabaseManager is not connected. Call connect() first.")
        return self._conn

    async def connect(self) -> aiosqlite.Connection:
        """Open the SQLite connection and enforce WAL mode and foreign key constraints."""
        if self._conn is not None:
            return self._conn

        if self._database_path != ":memory:":
            Path(self._database_path).parent.mkdir(parents=True, exist_ok=True)

        conn = await aiosqlite.connect(self._database_path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode = WAL;")
        await conn.execute("PRAGMA foreign_keys = ON;")
        await conn.execute("PRAGMA busy_timeout = 5000;")
        await conn.commit()
        self._conn = conn
        return conn

    async def close(self) -> None:
        """Close the active SQLite connection if open."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def __aenter__(self) -> DatabaseManager:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Acquire a serialized write transaction with automatic commit/rollback."""
        conn = self.connection
        async with self._lock:
            await conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
            except BaseException:
                await conn.rollback()
                raise
            else:
                await conn.commit()

    async def apply_migrations(self) -> list[str]:
        """Apply any unapplied ``*.sql`` migrations in lexicographical order.

        Returns:
            List of migration version names applied during this call.
        """
        conn = self.connection
        if not self._migrations_dir.exists():
            raise FileNotFoundError(f"Migrations directory not found: {self._migrations_dir}")

        async with self._lock:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                """
            )
            await conn.commit()

            cursor = await conn.execute("SELECT version FROM schema_migrations;")
            rows = await cursor.fetchall()
            await cursor.close()
            applied_versions = {str(row["version"]) for row in rows}

            newly_applied: list[str] = []
            migration_files = sorted(self._migrations_dir.glob("*.sql"))
            for migration_path in migration_files:
                version = migration_path.stem
                if version in applied_versions:
                    continue

                sql_script = migration_path.read_text(encoding="utf-8")
                await conn.executescript(sql_script)
                await conn.execute("PRAGMA foreign_keys = ON;")
                await conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                    (version, utc_now_iso()),
                )
                await conn.commit()
                newly_applied.append(version)

            return newly_applied


def _row_to_guild_settings(row: aiosqlite.Row) -> GuildSettings:
    return GuildSettings(
        guild_id=int(row["guild_id"]),
        showcase_channel_id=(
            int(row["showcase_channel_id"]) if row["showcase_channel_id"] is not None else None
        ),
        recap_channel_id=(
            int(row["recap_channel_id"]) if row["recap_channel_id"] is not None else None
        ),
        weekly_submission_limit=int(row["weekly_submission_limit"]),
        min_critique_chars=int(row["min_critique_chars"]),
        critique_cooldown_seconds=int(row["critique_cooldown_seconds"]),
        recap_day_utc=int(row["recap_day_utc"]),
        recap_hour_utc=int(row["recap_hour_utc"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_submission(row: aiosqlite.Row) -> SubmissionRecord:
    raw_source = str(row["source_type"])
    source_type: SourceType = "attachment" if raw_source == "attachment" else "url"
    return SubmissionRecord(
        id=int(row["id"]),
        guild_id=int(row["guild_id"]),
        user_id=int(row["user_id"]),
        title=str(row["title"]),
        genre=str(row["genre"]),
        bpm=int(row["bpm"]) if row["bpm"] is not None else None,
        source_type=source_type,
        source_url=str(row["source_url"]),
        notes=str(row["notes"]),
        channel_id=int(row["channel_id"]),
        message_id=int(row["message_id"]),
        thread_id=int(row["thread_id"]) if row["thread_id"] is not None else None,
        iso_week=str(row["iso_week"]),
        created_at=str(row["created_at"]),
    )


def _row_to_vote(row: aiosqlite.Row) -> VoteRecord:
    return VoteRecord(
        id=int(row["id"]),
        submission_id=int(row["submission_id"]),
        user_id=int(row["user_id"]),
        is_upvote=bool(row["is_upvote"]),
        rating=int(row["rating"]) if row["rating"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_comment(row: aiosqlite.Row) -> CommentRecord:
    return CommentRecord(
        id=int(row["id"]),
        submission_id=int(row["submission_id"]),
        author_id=int(row["author_id"]),
        message_id=int(row["message_id"]) if row["message_id"] is not None else None,
        body=str(row["body"]),
        char_count=int(row["char_count"]),
        points_awarded=int(row["points_awarded"]),
        created_at=str(row["created_at"]),
    )


def _row_to_submission_with_metrics(row: aiosqlite.Row) -> SubmissionWithMetrics:
    avg_raw = row["avg_rating"]
    return SubmissionWithMetrics(
        submission=_row_to_submission(row),
        upvotes=int(row["upvotes"]),
        rating_count=int(row["rating_count"]),
        avg_rating=float(avg_raw) if avg_raw is not None else None,
        critique_count=int(row["critique_count"]),
    )


def _row_to_snapshot(row: aiosqlite.Row) -> WeeklySnapshotRecord:
    return WeeklySnapshotRecord(
        id=int(row["id"]),
        guild_id=int(row["guild_id"]),
        iso_week=str(row["iso_week"]),
        summary_json=str(row["summary_json"]),
        posted_at=str(row["posted_at"]),
    )


class FeedbackRepository:
    """Strictly parameterized data-access layer for beat feedback entities."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    async def get_guild_settings(self, guild_id: int) -> GuildSettings | None:
        """Fetch settings for a guild, or ``None`` if not yet configured."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                guild_id,
                showcase_channel_id,
                recap_channel_id,
                weekly_submission_limit,
                min_critique_chars,
                critique_cooldown_seconds,
                recap_day_utc,
                recap_hour_utc,
                updated_at
            FROM guild_settings
            WHERE guild_id = ?;
            """,
            (guild_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_guild_settings(row) if row is not None else None

    async def get_or_create_guild_settings(self, guild_id: int) -> GuildSettings:
        """Return existing guild settings or insert defaults atomically."""
        async with self._db.transaction() as conn:
            await conn.execute(
                """
                INSERT OR IGNORE INTO guild_settings (guild_id, updated_at)
                VALUES (?, ?);
                """,
                (guild_id, utc_now_iso()),
            )
            cursor = await conn.execute(
                """
                SELECT
                    guild_id,
                    showcase_channel_id,
                    recap_channel_id,
                    weekly_submission_limit,
                    min_critique_chars,
                    critique_cooldown_seconds,
                    recap_day_utc,
                    recap_hour_utc,
                    updated_at
                FROM guild_settings
                WHERE guild_id = ?;
                """,
                (guild_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            assert row is not None
            return _row_to_guild_settings(row)

    async def upsert_guild_settings(
        self,
        *,
        guild_id: int,
        showcase_channel_id: int | None,
        recap_channel_id: int | None,
        weekly_submission_limit: int,
        min_critique_chars: int,
        critique_cooldown_seconds: int,
        recap_day_utc: int,
        recap_hour_utc: int,
        updated_at: str | None = None,
    ) -> GuildSettings:
        """Insert or update complete settings for a guild."""
        now_iso = updated_at or utc_now_iso()
        async with self._db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO guild_settings (
                    guild_id,
                    showcase_channel_id,
                    recap_channel_id,
                    weekly_submission_limit,
                    min_critique_chars,
                    critique_cooldown_seconds,
                    recap_day_utc,
                    recap_hour_utc,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    showcase_channel_id = excluded.showcase_channel_id,
                    recap_channel_id = excluded.recap_channel_id,
                    weekly_submission_limit = excluded.weekly_submission_limit,
                    min_critique_chars = excluded.min_critique_chars,
                    critique_cooldown_seconds = excluded.critique_cooldown_seconds,
                    recap_day_utc = excluded.recap_day_utc,
                    recap_hour_utc = excluded.recap_hour_utc,
                    updated_at = excluded.updated_at;
                """,
                (
                    guild_id,
                    showcase_channel_id,
                    recap_channel_id,
                    weekly_submission_limit,
                    min_critique_chars,
                    critique_cooldown_seconds,
                    recap_day_utc,
                    recap_hour_utc,
                    now_iso,
                ),
            )
            cursor = await conn.execute(
                """
                SELECT
                    guild_id,
                    showcase_channel_id,
                    recap_channel_id,
                    weekly_submission_limit,
                    min_critique_chars,
                    critique_cooldown_seconds,
                    recap_day_utc,
                    recap_hour_utc,
                    updated_at
                FROM guild_settings
                WHERE guild_id = ?;
                """,
                (guild_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            assert row is not None
            return _row_to_guild_settings(row)

    async def list_configured_guilds(self) -> list[GuildSettings]:
        """List all guilds with persisted settings."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                guild_id,
                showcase_channel_id,
                recap_channel_id,
                weekly_submission_limit,
                min_critique_chars,
                critique_cooldown_seconds,
                recap_day_utc,
                recap_hour_utc,
                updated_at
            FROM guild_settings
            ORDER BY guild_id ASC;
            """
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [_row_to_guild_settings(row) for row in rows]

    async def count_user_submissions_in_week(
        self,
        guild_id: int,
        user_id: int,
        iso_week: str,
    ) -> int:
        """Count how many tracks a user has submitted in a given ISO week."""
        cursor = await self._db.connection.execute(
            """
            SELECT COUNT(*) AS submission_count
            FROM submissions
            WHERE guild_id = ? AND user_id = ? AND iso_week = ?;
            """,
            (guild_id, user_id, iso_week),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return int(row["submission_count"]) if row is not None else 0

    async def create_submission(
        self,
        *,
        guild_id: int,
        user_id: int,
        title: str,
        genre: str,
        bpm: int | None,
        source_type: SourceType,
        source_url: str,
        notes: str,
        channel_id: int,
        message_id: int,
        thread_id: int | None,
        iso_week: str,
        created_at: str | None = None,
    ) -> SubmissionRecord:
        """Insert a new track submission and return the created record."""
        created_iso = created_at or utc_now_iso()
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO submissions (
                    guild_id,
                    user_id,
                    title,
                    genre,
                    bpm,
                    source_type,
                    source_url,
                    notes,
                    channel_id,
                    message_id,
                    thread_id,
                    iso_week,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    guild_id,
                    user_id,
                    title,
                    genre,
                    bpm,
                    source_type,
                    source_url,
                    notes,
                    channel_id,
                    message_id,
                    thread_id,
                    iso_week,
                    created_iso,
                ),
            )
            submission_id = int(cursor.lastrowid)
            await cursor.close()

            fetch_cursor = await conn.execute(
                """
                SELECT
                    id, guild_id, user_id, title, genre, bpm,
                    source_type, source_url, notes, channel_id,
                    message_id, thread_id, iso_week, created_at
                FROM submissions
                WHERE id = ?;
                """,
                (submission_id,),
            )
            row = await fetch_cursor.fetchone()
            await fetch_cursor.close()
            assert row is not None
            return _row_to_submission(row)

    async def update_submission_discord_refs(
        self,
        submission_id: int,
        *,
        channel_id: int,
        message_id: int,
        thread_id: int | None,
    ) -> SubmissionRecord | None:
        """Attach Discord channel, message, and thread IDs to a submission."""
        async with self._db.transaction() as conn:
            await conn.execute(
                """
                UPDATE submissions
                SET channel_id = ?, message_id = ?, thread_id = ?
                WHERE id = ?;
                """,
                (channel_id, message_id, thread_id, submission_id),
            )
            cursor = await conn.execute(
                """
                SELECT
                    id, guild_id, user_id, title, genre, bpm,
                    source_type, source_url, notes, channel_id,
                    message_id, thread_id, iso_week, created_at
                FROM submissions
                WHERE id = ?;
                """,
                (submission_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            return _row_to_submission(row) if row is not None else None

    async def delete_submission(self, submission_id: int) -> bool:
        """Delete a submission by ID (cascades votes and comments)."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM submissions WHERE id = ?;",
                (submission_id,),
            )
            deleted = cursor.rowcount > 0
            await cursor.close()
            return deleted

    async def get_submission(self, submission_id: int) -> SubmissionRecord | None:
        """Fetch a single submission by primary key."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                id, guild_id, user_id, title, genre, bpm,
                source_type, source_url, notes, channel_id,
                message_id, thread_id, iso_week, created_at
            FROM submissions
            WHERE id = ?;
            """,
            (submission_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_submission(row) if row is not None else None

    async def get_submission_by_thread(self, thread_id: int) -> SubmissionRecord | None:
        """Fetch a submission associated with a Discord feedback thread ID."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                id, guild_id, user_id, title, genre, bpm,
                source_type, source_url, notes, channel_id,
                message_id, thread_id, iso_week, created_at
            FROM submissions
            WHERE thread_id = ?;
            """,
            (thread_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_submission(row) if row is not None else None

    async def list_user_submissions(
        self,
        guild_id: int,
        user_id: int,
        *,
        limit: int = 10,
    ) -> list[SubmissionWithMetrics]:
        """List recent submissions by a user in a guild along with aggregate stats."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                s.id, s.guild_id, s.user_id, s.title, s.genre, s.bpm,
                s.source_type, s.source_url, s.notes, s.channel_id,
                s.message_id, s.thread_id, s.iso_week, s.created_at,
                COALESCE(v.upvotes, 0) AS upvotes,
                COALESCE(v.rating_count, 0) AS rating_count,
                v.avg_rating AS avg_rating,
                COALESCE(c.critique_count, 0) AS critique_count
            FROM submissions s
            LEFT JOIN (
                SELECT
                    submission_id,
                    SUM(is_upvote) AS upvotes,
                    COUNT(rating) AS rating_count,
                    AVG(CAST(rating AS REAL)) AS avg_rating
                FROM votes
                GROUP BY submission_id
            ) v ON v.submission_id = s.id
            LEFT JOIN (
                SELECT
                    submission_id,
                    COUNT(*) AS critique_count
                FROM feedback_comments
                GROUP BY submission_id
            ) c ON c.submission_id = s.id
            WHERE s.guild_id = ? AND s.user_id = ?
            ORDER BY s.created_at DESC, s.id DESC
            LIMIT ?;
            """,
            (guild_id, user_id, limit),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [_row_to_submission_with_metrics(row) for row in rows]

    async def get_vote(self, submission_id: int, user_id: int) -> VoteRecord | None:
        """Fetch a user's vote/rating record for a submission."""
        cursor = await self._db.connection.execute(
            """
            SELECT id, submission_id, user_id, is_upvote, rating, created_at, updated_at
            FROM votes
            WHERE submission_id = ? AND user_id = ?;
            """,
            (submission_id, user_id),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_vote(row) if row is not None else None

    async def toggle_upvote(
        self,
        submission_id: int,
        user_id: int,
        *,
        now_iso: str | None = None,
    ) -> tuple[bool, int]:
        """Atomically toggle a user's upvote and return ``(now_upvoted, total_upvotes)``."""
        timestamp = now_iso or utc_now_iso()
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                """
                SELECT id, is_upvote, rating
                FROM votes
                WHERE submission_id = ? AND user_id = ?;
                """,
                (submission_id, user_id),
            )
            existing = await cursor.fetchone()
            await cursor.close()

            if existing is None:
                await conn.execute(
                    """
                    INSERT INTO votes (
                        submission_id, user_id, is_upvote, rating, created_at, updated_at
                    )
                    VALUES (?, ?, 1, NULL, ?, ?);
                    """,
                    (submission_id, user_id, timestamp, timestamp),
                )
                now_upvoted = True
            else:
                new_upvote_val = 0 if int(existing["is_upvote"]) == 1 else 1
                now_upvoted = new_upvote_val == 1
                if new_upvote_val == 0 and existing["rating"] is None:
                    await conn.execute(
                        "DELETE FROM votes WHERE id = ?;",
                        (int(existing["id"]),),
                    )
                else:
                    await conn.execute(
                        """
                        UPDATE votes
                        SET is_upvote = ?, updated_at = ?
                        WHERE id = ?;
                        """,
                        (new_upvote_val, timestamp, int(existing["id"])),
                    )

            total_cursor = await conn.execute(
                """
                SELECT COALESCE(SUM(is_upvote), 0) AS total_upvotes
                FROM votes
                WHERE submission_id = ?;
                """,
                (submission_id,),
            )
            total_row = await total_cursor.fetchone()
            await total_cursor.close()
            total_upvotes = int(total_row["total_upvotes"]) if total_row is not None else 0
            return now_upvoted, total_upvotes

    async def upsert_rating(
        self,
        submission_id: int,
        user_id: int,
        rating: int,
        *,
        now_iso: str | None = None,
    ) -> tuple[float, int]:
        """Insert or update a 1-5 star rating and return ``(avg_rating, rating_count)``."""
        timestamp = now_iso or utc_now_iso()
        async with self._db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO votes (
                    submission_id, user_id, is_upvote, rating, created_at, updated_at
                )
                VALUES (?, ?, 0, ?, ?, ?)
                ON CONFLICT(submission_id, user_id) DO UPDATE SET
                    rating = excluded.rating,
                    updated_at = excluded.updated_at;
                """,
                (submission_id, user_id, rating, timestamp, timestamp),
            )
            agg_cursor = await conn.execute(
                """
                SELECT
                    COUNT(rating) AS rating_count,
                    AVG(CAST(rating AS REAL)) AS avg_rating
                FROM votes
                WHERE submission_id = ?;
                """,
                (submission_id,),
            )
            agg_row = await agg_cursor.fetchone()
            await agg_cursor.close()
            assert agg_row is not None
            return float(agg_row["avg_rating"]), int(agg_row["rating_count"])

    async def get_last_awarded_comment(
        self,
        guild_id: int,
        author_id: int,
    ) -> CommentRecord | None:
        """Fetch the most recent points-awarded comment by an author in a guild."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                fc.id,
                fc.submission_id,
                fc.author_id,
                fc.message_id,
                fc.body,
                fc.char_count,
                fc.points_awarded,
                fc.created_at
            FROM feedback_comments fc
            INNER JOIN submissions s ON s.id = fc.submission_id
            WHERE s.guild_id = ? AND fc.author_id = ? AND fc.points_awarded > 0
            ORDER BY fc.created_at DESC, fc.id DESC
            LIMIT 1;
            """,
            (guild_id, author_id),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_comment(row) if row is not None else None

    async def get_comment_by_message_id(self, message_id: int) -> CommentRecord | None:
        """Fetch a critique comment by its Discord message ID."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                id, submission_id, author_id, message_id, body,
                char_count, points_awarded, created_at
            FROM feedback_comments
            WHERE message_id = ?;
            """,
            (message_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_comment(row) if row is not None else None

    async def create_comment(
        self,
        *,
        submission_id: int,
        author_id: int,
        message_id: int | None,
        body: str,
        char_count: int,
        points_awarded: int,
        created_at: str | None = None,
    ) -> CommentRecord:
        """Insert a feedback critique comment."""
        created_iso = created_at or utc_now_iso()
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO feedback_comments (
                    submission_id,
                    author_id,
                    message_id,
                    body,
                    char_count,
                    points_awarded,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    submission_id,
                    author_id,
                    message_id,
                    body,
                    char_count,
                    points_awarded,
                    created_iso,
                ),
            )
            comment_id = int(cursor.lastrowid)
            await cursor.close()

            fetch_cursor = await conn.execute(
                """
                SELECT
                    id, submission_id, author_id, message_id, body,
                    char_count, points_awarded, created_at
                FROM feedback_comments
                WHERE id = ?;
                """,
                (comment_id,),
            )
            row = await fetch_cursor.fetchone()
            await fetch_cursor.close()
            assert row is not None
            return _row_to_comment(row)

    async def list_comments_for_submission(
        self,
        submission_id: int,
        *,
        limit: int = 10,
    ) -> list[CommentRecord]:
        """List recent feedback comments for a submission."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                id, submission_id, author_id, message_id, body,
                char_count, points_awarded, created_at
            FROM feedback_comments
            WHERE submission_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?;
            """,
            (submission_id, limit),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [_row_to_comment(row) for row in rows]

    async def get_submission_with_metrics(
        self,
        submission_id: int,
    ) -> SubmissionWithMetrics | None:
        """Fetch a single submission joined with its aggregate votes, ratings, and critiques."""
        cursor = await self._db.connection.execute(
            """
            SELECT
                s.id, s.guild_id, s.user_id, s.title, s.genre, s.bpm,
                s.source_type, s.source_url, s.notes, s.channel_id,
                s.message_id, s.thread_id, s.iso_week, s.created_at,
                COALESCE(v.upvotes, 0) AS upvotes,
                COALESCE(v.rating_count, 0) AS rating_count,
                v.avg_rating AS avg_rating,
                COALESCE(c.critique_count, 0) AS critique_count
            FROM submissions s
            LEFT JOIN (
                SELECT
                    submission_id,
                    SUM(is_upvote) AS upvotes,
                    COUNT(rating) AS rating_count,
                    AVG(CAST(rating AS REAL)) AS avg_rating
                FROM votes
                GROUP BY submission_id
            ) v ON v.submission_id = s.id
            LEFT JOIN (
                SELECT
                    submission_id,
                    COUNT(*) AS critique_count
                FROM feedback_comments
                GROUP BY submission_id
            ) c ON c.submission_id = s.id
            WHERE s.id = ?;
            """,
            (submission_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_submission_with_metrics(row) if row is not None else None

    async def get_guild_mean_rating(
        self,
        guild_id: int,
        *,
        iso_week: str | None = None,
    ) -> float | None:
        """Compute the global mean 1-5 rating across a guild (optionally for an ISO week)."""
        if iso_week is None:
            cursor = await self._db.connection.execute(
                """
                SELECT AVG(CAST(v.rating AS REAL)) AS mean_rating
                FROM votes v
                INNER JOIN submissions s ON s.id = v.submission_id
                WHERE s.guild_id = ? AND v.rating IS NOT NULL;
                """,
                (guild_id,),
            )
        else:
            cursor = await self._db.connection.execute(
                """
                SELECT AVG(CAST(v.rating AS REAL)) AS mean_rating
                FROM votes v
                INNER JOIN submissions s ON s.id = v.submission_id
                WHERE s.guild_id = ? AND s.iso_week = ? AND v.rating IS NOT NULL;
                """,
                (guild_id, iso_week),
            )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None or row["mean_rating"] is None:
            return None
        return float(row["mean_rating"])

    async def list_submissions_with_metrics(
        self,
        guild_id: int,
        *,
        iso_week: str | None = None,
        genre: str | None = None,
    ) -> list[SubmissionWithMetrics]:
        """List submissions in a guild with vote, rating, and critique aggregates."""
        base_select = """
            SELECT
                s.id, s.guild_id, s.user_id, s.title, s.genre, s.bpm,
                s.source_type, s.source_url, s.notes, s.channel_id,
                s.message_id, s.thread_id, s.iso_week, s.created_at,
                COALESCE(v.upvotes, 0) AS upvotes,
                COALESCE(v.rating_count, 0) AS rating_count,
                v.avg_rating AS avg_rating,
                COALESCE(c.critique_count, 0) AS critique_count
            FROM submissions s
            LEFT JOIN (
                SELECT
                    submission_id,
                    SUM(is_upvote) AS upvotes,
                    COUNT(rating) AS rating_count,
                    AVG(CAST(rating AS REAL)) AS avg_rating
                FROM votes
                GROUP BY submission_id
            ) v ON v.submission_id = s.id
            LEFT JOIN (
                SELECT
                    submission_id,
                    COUNT(*) AS critique_count
                FROM feedback_comments
                GROUP BY submission_id
            ) c ON c.submission_id = s.id
        """
        if iso_week is not None and genre is not None:
            query = f"{base_select} WHERE s.guild_id = ? AND s.iso_week = ? AND s.genre = ?;"
            params: tuple[object, ...] = (guild_id, iso_week, genre)
        elif iso_week is not None:
            query = f"{base_select} WHERE s.guild_id = ? AND s.iso_week = ?;"
            params = (guild_id, iso_week)
        elif genre is not None:
            query = f"{base_select} WHERE s.guild_id = ? AND s.genre = ?;"
            params = (guild_id, genre)
        else:
            query = f"{base_select} WHERE s.guild_id = ?;"
            params = (guild_id,)

        cursor = await self._db.connection.execute(query, params)
        rows = await cursor.fetchall()
        await cursor.close()
        return [_row_to_submission_with_metrics(row) for row in rows]

    async def list_reviewer_aggregates(
        self,
        guild_id: int,
        *,
        iso_week: str | None = None,
    ) -> list[ReviewerAggregate]:
        """Aggregate reviewer reputation points and critique counts for a guild."""
        if iso_week is None:
            query = """
                SELECT
                    fc.author_id AS author_id,
                    COALESCE(SUM(fc.points_awarded), 0) AS total_points,
                    SUM(CASE WHEN fc.points_awarded > 0 THEN 1 ELSE 0 END) AS qualifying_critiques,
                    COUNT(*) AS total_comments,
                    COALESCE(SUM(fc.char_count), 0) AS total_chars
                FROM feedback_comments fc
                INNER JOIN submissions s ON s.id = fc.submission_id
                WHERE s.guild_id = ?
                GROUP BY fc.author_id
                HAVING COALESCE(SUM(fc.points_awarded), 0) > 0
                ORDER BY
                    total_points DESC,
                    qualifying_critiques DESC,
                    total_chars DESC,
                    fc.author_id ASC;
            """
            params: tuple[object, ...] = (guild_id,)
        else:
            query = """
                SELECT
                    fc.author_id AS author_id,
                    COALESCE(SUM(fc.points_awarded), 0) AS total_points,
                    SUM(CASE WHEN fc.points_awarded > 0 THEN 1 ELSE 0 END) AS qualifying_critiques,
                    COUNT(*) AS total_comments,
                    COALESCE(SUM(fc.char_count), 0) AS total_chars
                FROM feedback_comments fc
                INNER JOIN submissions s ON s.id = fc.submission_id
                WHERE s.guild_id = ? AND s.iso_week = ?
                GROUP BY fc.author_id
                HAVING COALESCE(SUM(fc.points_awarded), 0) > 0
                ORDER BY
                    total_points DESC,
                    qualifying_critiques DESC,
                    total_chars DESC,
                    fc.author_id ASC;
            """
            params = (guild_id, iso_week)

        cursor = await self._db.connection.execute(query, params)
        rows = await cursor.fetchall()
        await cursor.close()
        return [
            ReviewerAggregate(
                author_id=int(row["author_id"]),
                total_points=int(row["total_points"]),
                qualifying_critiques=int(row["qualifying_critiques"]),
                total_comments=int(row["total_comments"]),
                total_chars=int(row["total_chars"]),
            )
            for row in rows
        ]

    async def get_weekly_snapshot(
        self,
        guild_id: int,
        iso_week: str,
    ) -> WeeklySnapshotRecord | None:
        """Fetch an existing weekly recap snapshot by guild and ISO week."""
        cursor = await self._db.connection.execute(
            """
            SELECT id, guild_id, iso_week, summary_json, posted_at
            FROM weekly_snapshots
            WHERE guild_id = ? AND iso_week = ?;
            """,
            (guild_id, iso_week),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return _row_to_snapshot(row) if row is not None else None

    async def create_weekly_snapshot_if_missing(
        self,
        guild_id: int,
        iso_week: str,
        summary_json: str,
        *,
        posted_at: str | None = None,
    ) -> tuple[WeeklySnapshotRecord, bool]:
        """Persist a weekly snapshot idempotently, returning ``(record, created)``."""
        posted_iso = posted_at or utc_now_iso()
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                """
                INSERT OR IGNORE INTO weekly_snapshots (
                    guild_id, iso_week, summary_json, posted_at
                )
                VALUES (?, ?, ?, ?);
                """,
                (guild_id, iso_week, summary_json, posted_iso),
            )
            created = cursor.rowcount > 0
            await cursor.close()

            fetch_cursor = await conn.execute(
                """
                SELECT id, guild_id, iso_week, summary_json, posted_at
                FROM weekly_snapshots
                WHERE guild_id = ? AND iso_week = ?;
                """,
                (guild_id, iso_week),
            )
            row = await fetch_cursor.fetchone()
            await fetch_cursor.close()
            assert row is not None
            return _row_to_snapshot(row), created
