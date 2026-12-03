FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --system voiceguard && useradd --system --gid voiceguard voiceguard

COPY pyproject.toml ./
COPY src ./src
COPY alembic.ini ./
COPY alembic ./alembic

RUN pip install --upgrade pip==25.0.1 && pip install .

USER voiceguard

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && uvicorn voiceguard.main:app --host 0.0.0.0 --port 8000"]
