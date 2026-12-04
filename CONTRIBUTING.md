# Contributing to discord-beat-feedback

Thank you for your interest in contributing to **discord-beat-feedback**!

## Development Setup

1. Ensure [uv](https://docs.astral.sh/uv/) and Git are installed.
2. Clone the repository and sync the Python 3.12 environment:

```bash
git clone https://github.com/Ruzen05/discord-beat-feedback.git
cd discord-beat-feedback
uv sync --python 3.12
```

3. Copy `.env.example` to `.env` if you want to run the bot locally against a development server.

## Code Quality & Checks

All pull requests must pass linting, formatting, and the full test suite:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

To auto-format code before committing:

```bash
uv run ruff format .
```

## Guidelines

- Keep database access in `src/beat_feedback/db.py` with strictly parameterized SQL queries (`?` placeholders) and add new schema changes as numbered files under `src/beat_feedback/migrations/`.
- Keep business rules pure and unit-testable inside `src/beat_feedback/services/` without depending directly on Discord gateway state.
- Add or update unit/integration tests under `tests/` for every behavioral change or bug fix.
- Follow standard type annotations (`from __future__ import annotations` where helpful) and concise docstrings on public classes and functions.
