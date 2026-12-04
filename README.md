# 🎛️ discord-beat-feedback

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![discord.py 2.5+](https://img.shields.io/badge/discord.py-2.5%2B-5865F2.svg)](https://discordpy.readthedocs.io/)
[![SQLite WAL](https://img.shields.io/badge/sqlite-WAL%20async-003B57.svg)](https://www.sqlite.org/wal.html)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

A production-grade Discord bot for music producer communities to submit beats, collect structured critiques inside dedicated feedback threads, prevent self-voting and spam farming, rank tracks with Bayesian-weighted scoring, and publish automated weekly ISO recaps.

---

## ✨ Key Features

- **Structured Beat Submissions (`/submit`)** — Accepts direct audio attachments (`.mp3`, `.wav`, `.flac`, `.ogg`, `.m4a`, `.aac`) or validated links (`soundcloud.com`, `youtu.be`, `youtube.com`, `open.spotify.com`, `bandcamp.com`, `audius.co`), enforces BPM bounds (`40`–`260`), normalizes genre tags (e.g., `Hip Hop` → `hip-hop`, `Lo Fi` → `lo-fi`, `DNB` → `drum-and-bass`), and enforces per-user weekly submission limits.
- **Dedicated Feedback Threads & Persistent Controls** — Automatically opens a discussion thread on every submission and attaches a persistent `SubmissionActionView` backed by `discord.ui.DynamicItem`s (**👍 Upvote**, **⭐ 1–5 Star Rating**, **💬 Leave Critique** modal, **📊 Live Stats**) that continue working across bot restarts.
- **Reviewer Reputation & Anti-Spam Rules** — Thread messages (`on_message`) and critique modals award reviewer reputation points (`10` base pts, `+5` detail bonus for `>= 150` chars) only when messages meet the server's minimum character length and cooldown window, ignoring bots and track creators.
- **Anti-Self-Vote Protection** — Blocks producers from upvoting, rating, or farming critique points on their own tracks.
- **Weekly & All-Time Leaderboards (`/leaderboard`)** — Combines upvotes, confidence-adjusted Bayesian ratings, and critique engagement, with optional genre filtering and a dedicated **Top Reviewers** board.
- **Automated Idempotent Weekly ISO Recaps** — Background `discord.ext.tasks.loop` checks configured recap schedules (`YYYY-Www`) and persists JSON snapshots in `weekly_snapshots` with `UNIQUE(guild_id, iso_week)` so recaps are never duplicated.
- **Async SQLite with Versioned Migrations** — Powered by `aiosqlite` in `WAL` mode with `PRAGMA foreign_keys = ON`, `schema_migrations` tracking, and strictly parameterized queries.

---

## 🔄 Feedback Workflow

```mermaid
flowchart LR
    A["Producer runs /submit"] --> B["validation.py\nAudio / URL, BPM, Genre"]
    B --> C["feedback.py\nCheck Weekly ISO Cap"]
    C --> D["SQLite (WAL)\nInsert Submission"]
    D --> E["Post Showcase Embed +\nPersistent SubmissionActionView"]
    E --> F["Create Public Feedback Thread"]
    F --> G["Community Interaction"]
    G --> H["👍 Upvote / ⭐ 1-5 Rating\n(Anti-Self-Vote)"]
    G --> I["💬 Modal or Thread Message\n(Length & Cooldown Check)"]
    H --> J["Weighted Leaderboard &\nBayesian Score"]
    I --> J
    J --> K["Weekly ISO Recap Loop\n(Idempotent Snapshot)"]
```

---

## 📊 Scoring & Reputation Formulas

### Weighted Track Score

To avoid 1-vote `5.0 ★` submissions dominating tracks with broad community consensus, ratings are confidence-weighted alongside upvotes and constructive critique activity:

- **Upvote Score**: $\text{upvotes} \times 3.0$
- **Critique Engagement**: $\text{critiques} \times 2.5$
- **Bayesian Display Rating** ($v > 0$, prior count $m = 3$, guild mean $C$ defaulting to $3.5$):

$$B = \frac{v \cdot R + m \cdot C}{v + m}$$

- **Confidence Rating Score** ($0$ when unrated, $v$ ratings with mean $R$):

$$S_{\text{rating}} = \frac{v \cdot \max(0, R - 1.0)}{v + m} \times 5.0$$

- **Total Weighted Score**:

$$\text{Weighted Score} = (\text{upvotes} \times 3.0) + S_{\text{rating}} + (\text{critiques} \times 2.5)$$

### Reviewer Reputation Points

| Rule | Points |
| --- | --- |
| Constructive critique (`>= min_critique_chars`) | `+10` pts |
| Detailed critique (`>= 150` chars) | `+15` pts (`+10` base + `+5` bonus) |
| Below minimum length or inside cooldown | `0` pts |
| Track creator or bot message | Ignored (`0` pts) |

---

## 💬 Slash Commands

| Command | Permission | Description |
| --- | --- | --- |
| `/submit` | Everyone | Submit a track via audio file OR supported platform URL, with genre, optional BPM (`40`–`260`), and mix notes. |
| `/leaderboard` | Everyone | Show ranked tracks for `week`, `all_time` (with optional `genre` filter), or `reviewers`. |
| `/track <submission_id>` | Everyone | View live score breakdown, Bayesian rating, source/thread links, and recent critiques for a track. |
| `/my-beats` | Everyone | Inspect your submitted tracks and remaining weekly submission quota for the current ISO week. |
| `/feedback-setup` | `Manage Server` | Configure showcase channel, recap channel, weekly submission cap, min critique length, cooldown, and UTC recap schedule. |

---

## 🚀 Quickstart (with `uv`)

### 1. Discord Bot Prerequisites

In the [Discord Developer Portal](https://discord.com/developers/applications):
1. Create an application and add a **Bot** user.
2. Enable **Message Content Intent** under **Bot → Privileged Gateway Intents** (required so `on_message` can evaluate critique length in feedback threads).
3. Invite the bot with scopes `bot` and `applications.commands`, granting **Send Messages**, **Send Messages in Threads**, **Create Public Threads**, **Embed Links**, **Add Reactions**, and **Read Message History**.

### 2. Local Installation & Launch

```bash
git clone https://github.com/Ruzen05/discord-beat-feedback.git
cd discord-beat-feedback

# Create virtual environment and install dependencies
uv sync --python 3.12

# Configure environment variables
cp .env.example .env
# Edit .env and set DISCORD_TOKEN (plus optional GUILD_ID for instant slash command sync)

# Run the bot
uv run beat-feedback
```

---

## 🐳 Docker Deployment

The included `Dockerfile` uses `python:3.12-slim` with `uv`, runs as a non-root user (`botuser`), and persists the SQLite database in `/app/data`.

```bash
cp .env.example .env
# Add your DISCORD_TOKEN to .env

docker compose up -d --build
```

To inspect logs:

```bash
docker compose logs -f beat-feedback
```

---

## ⚙️ Environment Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DISCORD_TOKEN` | Yes | — | Discord bot authentication token. |
| `DATABASE_PATH` | No | `data/beat_feedback.db` | Filesystem path for the SQLite database (parent directory auto-created). |
| `GUILD_ID` | No | `None` | Optional server ID for instant guild-scoped slash command sync during development. |
| `LOG_LEVEL` | No | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). |
| `WEEKLY_RECAP_CHECK_SECONDS` | No | `300` | Interval in seconds (minimum `10`) for checking due weekly ISO recaps. |

---

## 🧪 Testing & Code Quality

All database tests run against isolated temporary SQLite databases with real migrations applied, and Discord interactions/threads are exercised with async mocks.

```bash
# Run linter and formatting checks
uv run ruff check .
uv run ruff format --check .

# Run test suite
uv run pytest -v
```

---

## 📁 Project Structure

```text
src/beat_feedback/
├── __init__.py
├── __main__.py            # CLI entrypoint (`beat-feedback`)
├── bot.py                 # BeatFeedbackBot lifecycle, setup_hook, global error handler
├── config.py              # Typed BotConfig loaded from .env / environment
├── db.py                  # Async SQLite DatabaseManager & parameterized FeedbackRepository
├── migrations/
│   └── 001_initial.sql    # Versioned SQLite schema (WAL + foreign keys)
├── services/
│   ├── validation.py      # Audio file, platform URL, BPM, and genre normalization
│   └── feedback.py        # Caps, votes, ratings, critiques, Bayesian scoring, ISO recaps
├── ui/
│   └── views.py           # Persistent DynamicItem controls, CritiqueModal, and embeds
└── cogs/
    └── feedback.py        # Slash commands, thread on_message listener, recap background loop
```

---

## 📄 License

Distributed under the MIT License. See [LICENSE](LICENSE) for full details.
