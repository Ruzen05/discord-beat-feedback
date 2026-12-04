FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    DATABASE_PATH=/app/data/beat_feedback.db

WORKDIR /app

# Create non-root user and persistent data directory
RUN groupadd --system --gid 10001 botgroup \
    && useradd --system --uid 10001 --gid botgroup --create-home botuser \
    && mkdir -p /app/data \
    && chown -R botuser:botgroup /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN uv sync --no-dev --no-editable \
    && chown -R botuser:botgroup /app

ENV PATH="/app/.venv/bin:${PATH}"

USER botuser

VOLUME ["/app/data"]

CMD ["beat-feedback"]
