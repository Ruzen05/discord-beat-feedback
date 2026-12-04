# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-04

### Added
- Typed environment configuration (`BotConfig`) with `.env` support and structured logging setup.
- Versioned async SQLite persistence (`DatabaseManager` + `FeedbackRepository`) with WAL mode, foreign keys, `schema_migrations`, and parameterized queries.
- Track submission validation (`validation.py`) supporting audio attachments (`.mp3`, `.wav`, `.flac`, `.ogg`, `.m4a`, `.aac`), major music platforms (`soundcloud.com`, `youtu.be`, `youtube.com`, `open.spotify.com`, `bandcamp.com`, `audius.co`), BPM bounds (`40`–`260`), and genre tag normalization.
- Core feedback service (`feedback.py`) enforcing weekly submission caps, anti-self-voting, upvote toggling, 1–5 star ratings, critique reputation points with cooldown and length checks, Bayesian/weighted track leaderboards, top reviewer leaderboards, and idempotent ISO weekly recap snapshots.
- Persistent Discord UI (`SubmissionActionView` via `DynamicItem`s, `CritiqueModal`), slash commands (`/submit`, `/leaderboard`, `/track`, `/my-beats`, `/feedback-setup`), thread critique `on_message` listener, and automated weekly recap background task.
- Comprehensive `pytest` / `pytest-asyncio` suite, `Dockerfile`, `docker-compose.yml`, and GitHub Actions CI workflow.
