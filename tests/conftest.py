"""Shared pytest fixtures for VoiceGuard tests."""

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from voiceguard.config import Settings
from voiceguard.main import create_app
from voiceguard.security import (
    PRODUCER_ID_HEADER,
    PRODUCER_TOKEN_HEADER,
    PRODUCER_VOICE_GATEWAY,
)


def pytest_collection_modifyitems(items):
    """Run the PostgreSQL migration suite before the PostgreSQL concurrency suite.

    `tests/concurrency/test_postgres_locking.py` reuses `VOICEGUARD_TEST_PG_URL` but
    never creates tables (``init_schema=False``). If the migration module runs first,
    its ``upgrade head`` leaves the schema in place for the concurrency tests. This is
    ordering only — it does not skip, deselect, or pre-migrate anything itself.
    """
    def sort_key(item) -> tuple[int, str]:
        module = getattr(item, "module", None)
        name = getattr(module, "__name__", "")
        priority = 0 if name.endswith("test_postgres_migration") else 1
        return (priority, name)

    items.sort(key=sort_key)


@pytest.fixture(scope="session")
def pg_test_url() -> str | None:
    """Return the dedicated PostgreSQL test URL, or None when unconfigured/unsafe.

    A non-``_test`` database name returns None (safe by default); the autouse fixture
    turns that into a clean session skip so the SQLite suite still runs normally.
    """
    url = os.getenv("VOICEGUARD_TEST_PG_URL")
    if not url or not url.startswith("postgresql"):
        return None
    if os.getenv("VOICEGUARD_TEST_PG_ALLOW_ANY_DB") == "1":
        return url
    db_name = urlsplit(url).path.lstrip("/")
    return url if db_name.endswith("_test") else None


def _pg_url_is_unsafe() -> bool:
    """True when a PostgreSQL URL is set but its database name is not ``*_test``."""
    url = os.getenv("VOICEGUARD_TEST_PG_URL")
    if not url or not url.startswith("postgresql"):
        return False
    if os.getenv("VOICEGUARD_TEST_PG_ALLOW_ANY_DB") == "1":
        return False
    return not urlsplit(url).path.lstrip("/").endswith("_test")


@pytest.fixture(scope="session", autouse=True)
def _ensure_pg_schema(pg_test_url: str | None) -> None:
    """Migrate the PostgreSQL test database to head once per session, when configured.

    This keeps every PostgreSQL test self-sufficient regardless of execution order
    (the concurrency suite uses ``init_schema=False`` and would otherwise hit
    ``UndefinedTable`` on a fresh database). It is a no-op when
    ``VOICEGUARD_TEST_PG_URL`` is unset, and it only ever runs ``upgrade head`` —
    never ``downgrade`` and never DDL outside Alembic.
    """
    if pg_test_url is None:
        if _pg_url_is_unsafe():
            pytest.skip(
                "VOICEGUARD_TEST_PG_URL points at a non-'_test' database; "
                "PostgreSQL suites skipped for safety."
            )
        return
    alembic_cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", pg_test_url)
    command.upgrade(alembic_cfg, "head")


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    """Provide an isolated file-backed SQLite database URL with Alembic schema applied."""
    db_path = tmp_path / "voiceguard_test.db"
    url = f"sqlite:///{db_path.as_posix()}"

    alembic_cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(alembic_cfg, "head")
    return url


@pytest.fixture()
def test_settings(db_url: str) -> Settings:
    """Provide isolated test settings bound to the temporary database."""
    return Settings(
        env="test",
        database_url=db_url,
        fail_closed=True,
        voice_gateway_token="test-voice-gateway-token",
        identity_verifier_token="test-identity-verifier-token",
        tool_runner_token="test-tool-runner-token",
    )


@pytest.fixture()
def client(test_settings: Settings):
    """Provide a FastAPI TestClient authenticated as voice_gateway by default."""
    app = create_app(settings=test_settings, init_schema=False, seed_default_policy=True)
    default_headers = {
        PRODUCER_ID_HEADER: PRODUCER_VOICE_GATEWAY,
        PRODUCER_TOKEN_HEADER: test_settings.voice_gateway_token or "",
    }
    with TestClient(app, headers=default_headers) as test_client:
        yield test_client
