-- Initial schema for Discord Beat Feedback Bot

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    showcase_channel_id INTEGER,
    recap_channel_id INTEGER,
    weekly_submission_limit INTEGER NOT NULL DEFAULT 3 CHECK (weekly_submission_limit >= 1),
    min_critique_chars INTEGER NOT NULL DEFAULT 40 CHECK (min_critique_chars >= 1),
    critique_cooldown_seconds INTEGER NOT NULL DEFAULT 60 CHECK (critique_cooldown_seconds >= 0),
    recap_day_utc INTEGER NOT NULL DEFAULT 6 CHECK (recap_day_utc BETWEEN 0 AND 6),
    recap_hour_utc INTEGER NOT NULL DEFAULT 18 CHECK (recap_hour_utc BETWEEN 0 AND 23),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    genre TEXT NOT NULL,
    bpm INTEGER CHECK (bpm IS NULL OR (bpm BETWEEN 40 AND 260)),
    source_type TEXT NOT NULL CHECK (source_type IN ('attachment', 'url')),
    source_url TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    channel_id INTEGER NOT NULL DEFAULT 0,
    message_id INTEGER NOT NULL DEFAULT 0,
    thread_id INTEGER,
    iso_week TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_submissions_guild_week
    ON submissions (guild_id, iso_week);

CREATE INDEX IF NOT EXISTS idx_submissions_guild_user_week
    ON submissions (guild_id, user_id, iso_week);

CREATE INDEX IF NOT EXISTS idx_submissions_guild_genre
    ON submissions (guild_id, genre);

CREATE INDEX IF NOT EXISTS idx_submissions_thread
    ON submissions (thread_id)
    WHERE thread_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    is_upvote INTEGER NOT NULL DEFAULT 0 CHECK (is_upvote IN (0, 1)),
    rating INTEGER CHECK (rating IS NULL OR (rating BETWEEN 1 AND 5)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (submission_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_votes_submission
    ON votes (submission_id);

CREATE TABLE IF NOT EXISTS feedback_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL,
    message_id INTEGER,
    body TEXT NOT NULL,
    char_count INTEGER NOT NULL CHECK (char_count >= 0),
    points_awarded INTEGER NOT NULL DEFAULT 0 CHECK (points_awarded >= 0),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_comments_submission
    ON feedback_comments (submission_id);

CREATE INDEX IF NOT EXISTS idx_feedback_comments_author_created
    ON feedback_comments (author_id, created_at);

CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_comments_message
    ON feedback_comments (message_id)
    WHERE message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS weekly_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    iso_week TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    posted_at TEXT NOT NULL,
    UNIQUE (guild_id, iso_week)
);

CREATE INDEX IF NOT EXISTS idx_weekly_snapshots_guild_week
    ON weekly_snapshots (guild_id, iso_week);
