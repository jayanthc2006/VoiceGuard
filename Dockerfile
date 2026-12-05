FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN groupadd --system voiceguard && useradd --system --gid voiceguard voiceguard

# Install locked runtime dependencies first for fast Docker layer caching
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy application source and migrations, then install project from the frozen lock
COPY src ./src
COPY alembic.ini ./
COPY alembic ./alembic
RUN uv sync --frozen --no-dev --no-editable \
    && chown -R voiceguard:voiceguard /app

USER voiceguard

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && uvicorn voiceguard.main:app --host 0.0.0.0 --port 8000"]
