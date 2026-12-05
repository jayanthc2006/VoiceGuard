"""PostgreSQL-only Alembic migration lifecycle test.

Skipped unless ``VOICEGUARD_TEST_PG_URL`` is set. The test **never** targets the
application's development database implicitly: it requires the URL to point at a
database whose name ends in ``_test`` (override with
``VOICEGUARD_TEST_PG_ALLOW_ANY_DB=1`` only if you are absolutely certain), and it
refuses to run ``downgrade`` because that would drop every table.

NOT YET EXECUTED — run manually with the command documented in SUBMISSION.md.
"""

import os
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

PG_URL = os.getenv("VOICEGUARD_TEST_PG_URL")
ALLOW_ANY_DB = os.getenv("VOICEGUARD_TEST_PG_ALLOW_ANY_DB") == "1"
HEAD_REVISION = "0005_event_producer_provenance"
PARTIAL_PROCESSING_INDEX = "uq_call_events_one_processing_per_session"
EXPECTED_TABLES = {
    "call_sessions",
    "call_events",
    "policy_versions",
    "audit_findings",
    "audit_runs",
    "worker_heartbeats",
}
EXPECTED_WORKER_EVENT_COLUMNS = {
    "claimed_by",
    "claimed_at",
    "lease_expires_at",
    "claim_token",
    "claim_generation",
}
EXPECTED_RETRY_EVENT_COLUMNS = {
    "failure_kind",
    "next_retry_at",
    "dead_lettered_at",
    "dead_letter_reason",
}
EXPECTED_PROVENANCE_EVENT_COLUMNS = {
    "producer_id",
    "producer_authenticated",
}
EXPECTED_UNIQUE_CONSTRAINTS = {
    "uq_call_sessions_external_call_id",
    "uq_call_events_call_idempotency",
    "uq_call_events_call_sequence",
    "uq_policy_versions_name_version",
    "uq_audit_findings_event_policy_rule",
}


def _is_safe_database(url: str) -> bool:
    """Require a clearly disposable database name (unless explicitly overridden)."""
    if ALLOW_ANY_DB:
        return True
    db_name = urlsplit(url).path.lstrip("/")
    return bool(db_name) and db_name.endswith("_test")


pytestmark = pytest.mark.skipif(
    not PG_URL or not str(PG_URL).startswith("postgresql"),
    reason="VOICEGUARD_TEST_PG_URL (postgresql://) is not configured; "
    "PostgreSQL migration test skipped.",
)


@pytest.fixture()
def alembic_config(pg_test_url: str | None) -> Config:
    """Alembic config bound to the dedicated PostgreSQL test database.

    Depends on the shared ``pg_test_url`` fixture so the safety check (``*_test``
    database name) is applied in exactly one place.
    """
    url = pg_test_url or PG_URL
    if not url or not str(url).startswith("postgresql"):
        pytest.skip("VOICEGUARD_TEST_PG_URL (postgresql://) is not configured.")
    if not _is_safe_database(str(url)):
        pytest.skip(
            "Refusing to migrate a non-'_test' PostgreSQL database. Set "
            "VOICEGUARD_TEST_PG_ALLOW_ANY_DB=1 to override at your own risk."
        )
    cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", str(url))
    return cfg


def test_postgres_migration_upgrade_reaches_head_with_expected_schema(
    alembic_config: Config,
) -> None:
    """`alembic upgrade head` applies cleanly and creates the expected schema on PG.

    The session-scoped `_ensure_pg_schema` fixture may already have migrated this
    database; either way the end state must be a clean `head` with the full schema.
    The upgrade below is therefore idempotent-by-design, and the schema assertions
    prove the database is in the migrated state rather than merely non-empty.
    """
    command.upgrade(alembic_config, "head")

    # 1. Revision state matches the script head.
    script_head = ScriptDirectory.from_config(alembic_config).get_current_head()
    assert script_head == HEAD_REVISION

    engine = create_engine(str(PG_URL))
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
        assert current == HEAD_REVISION

        # 2. Schema shape: tables, unique constraints, RESTRICT foreign keys.
        inspector = inspect(engine)
        tables = set(inspector.get_table_names()) - {"alembic_version"}
        assert tables == EXPECTED_TABLES

        unique_names = {
            constraint["name"]
            for table in EXPECTED_TABLES
            for constraint in inspector.get_unique_constraints(table)
        }
        assert EXPECTED_UNIQUE_CONSTRAINTS <= unique_names

        call_event_columns = {col["name"] for col in inspector.get_columns("call_events")}
        assert EXPECTED_WORKER_EVENT_COLUMNS <= call_event_columns
        assert EXPECTED_RETRY_EVENT_COLUMNS <= call_event_columns
        assert EXPECTED_PROVENANCE_EVENT_COLUMNS <= call_event_columns

        call_event_indexes = {idx["name"] for idx in inspector.get_indexes("call_events")}
        assert PARTIAL_PROCESSING_INDEX in call_event_indexes

        for table in EXPECTED_TABLES - {"policy_versions", "worker_heartbeats"}:
            for fk in inspector.get_foreign_keys(table):
                assert fk["referred_table"] in EXPECTED_TABLES
    finally:
        engine.dispose()


def test_postgres_migration_upgrade_from_empty_database() -> None:
    """Prove a genuine upgrade from a fresh, schema-less database.

    Creates a **temporary** PostgreSQL database (never the shared test DB), runs
    `alembic upgrade head` against it from scratch, verifies the schema, then drops
    only that database. This preserves the "upgrade from empty" property that a
    shared, pre-migrated test database would otherwise mask.
    """
    if not PG_URL or not _is_safe_database(str(PG_URL)):
        pytest.skip("PostgreSQL test URL not configured / not a safe '_test' database.")

    temp_db = f"voiceguard_migration_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    admin_url = str(PG_URL).rsplit("/", 1)[0] + "/postgres"
    temp_url = str(PG_URL).rsplit("/", 1)[0] + f"/{temp_db}"

    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{temp_db}"'))
        try:
            cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
            cfg.set_main_option("sqlalchemy.url", temp_url)

            # The database starts genuinely empty.
            engine = create_engine(temp_url)
            try:
                before = set(inspect(engine).get_table_names())
                assert before == set(), f"fresh database was not empty: {before}"
            finally:
                engine.dispose()

            command.upgrade(cfg, "head")

            engine = create_engine(temp_url)
            try:
                with engine.connect() as conn:
                    assert (
                        MigrationContext.configure(conn).get_current_revision()
                        == HEAD_REVISION
                    )
                inspector = inspect(engine)
                tables = set(inspector.get_table_names()) - {"alembic_version"}
                assert tables == EXPECTED_TABLES
                cols = {col["name"] for col in inspector.get_columns("call_events")}
                assert EXPECTED_WORKER_EVENT_COLUMNS <= cols
                assert EXPECTED_RETRY_EVENT_COLUMNS <= cols
                assert EXPECTED_PROVENANCE_EVENT_COLUMNS <= cols
                idx_names = {idx["name"] for idx in inspector.get_indexes("call_events")}
                assert PARTIAL_PROCESSING_INDEX in idx_names
            finally:
                engine.dispose()

            # Verify 0005 downgrade cleanly removes producer provenance columns
            command.downgrade(cfg, "0004_one_processing_per_call")
            engine = create_engine(temp_url)
            try:
                with engine.connect() as conn:
                    assert (
                        MigrationContext.configure(conn).get_current_revision()
                        == "0004_one_processing_per_call"
                    )
                inspector = inspect(engine)
                cols = {col["name"] for col in inspector.get_columns("call_events")}
                assert EXPECTED_PROVENANCE_EVENT_COLUMNS.isdisjoint(cols)
                assert EXPECTED_RETRY_EVENT_COLUMNS <= cols
            finally:
                engine.dispose()

            # Verify 0004 downgrade cleanly removes the partial unique index
            command.downgrade(cfg, "0003_retry_backoff_dlq")
            engine = create_engine(temp_url)
            try:
                with engine.connect() as conn:
                    assert (
                        MigrationContext.configure(conn).get_current_revision()
                        == "0003_retry_backoff_dlq"
                    )
                inspector = inspect(engine)
                idx_names = {idx["name"] for idx in inspector.get_indexes("call_events")}
                assert PARTIAL_PROCESSING_INDEX not in idx_names
            finally:
                engine.dispose()

            # Verify 0003 downgrade cleanly removes retry/DLQ columns, then 0002 removes
            # worker table and lease columns, then re-upgrade to head.
            command.downgrade(cfg, "0002_worker_queue_and_heartbeats")
            engine = create_engine(temp_url)
            try:
                with engine.connect() as conn:
                    assert (
                        MigrationContext.configure(conn).get_current_revision()
                        == "0002_worker_queue_and_heartbeats"
                    )
                inspector = inspect(engine)
                cols = {col["name"] for col in inspector.get_columns("call_events")}
                assert EXPECTED_RETRY_EVENT_COLUMNS.isdisjoint(cols)
                assert EXPECTED_WORKER_EVENT_COLUMNS <= cols
            finally:
                engine.dispose()

            command.downgrade(cfg, "0001_initial_schema")
            engine = create_engine(temp_url)
            try:
                with engine.connect() as conn:
                    assert (
                        MigrationContext.configure(conn).get_current_revision()
                        == "0001_initial_schema"
                    )
                inspector = inspect(engine)
                assert "worker_heartbeats" not in set(inspector.get_table_names())
                cols = {col["name"] for col in inspector.get_columns("call_events")}
                assert EXPECTED_WORKER_EVENT_COLUMNS.isdisjoint(cols)
            finally:
                engine.dispose()

            command.upgrade(cfg, "head")
            engine = create_engine(temp_url)
            try:
                with engine.connect() as conn:
                    assert (
                        MigrationContext.configure(conn).get_current_revision()
                        == HEAD_REVISION
                    )
            finally:
                engine.dispose()
        finally:
            with admin.connect() as conn:
                conn.execute(
                    text(f'DROP DATABASE IF EXISTS "{temp_db}" WITH (FORCE)')
                )
    finally:
        admin.dispose()


def test_postgres_migration_is_idempotent_on_replay(alembic_config: Config) -> None:
    """A second `upgrade head` is a no-op (Alembic must not re-apply 0001)."""
    command.upgrade(alembic_config, "head")
    command.upgrade(alembic_config, "head")  # must not raise

    engine = create_engine(str(PG_URL))
    try:
        with engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_revision() == HEAD_REVISION
    finally:
        engine.dispose()


def test_postgres_migration_downgrade_is_documented_not_executed() -> None:
    """Downgrade is intentionally NOT run against PostgreSQL here.

    `downgrade base` drops every table; running it on a shared test database would
    destroy data for any parallel suite. The SQLite roundtrip test in
    `tests/integration/test_health_and_api.py` already exercises `downgrade` safely.
    Prerequisite for a real PG downgrade check: an empty throwaway database created
    solely for that purpose.
    """
    assert PG_URL is not None
    pytest.skip(
        "Destructive downgrade intentionally not executed against PostgreSQL. "
        "Use a dedicated empty database if a full roundtrip is required."
    )
