"""PostgreSQL-only concurrency tests for per-call row locking.

Skipped unless ``VOICEGUARD_TEST_PG_URL`` points at a **dedicated, disposable**
PostgreSQL database with the Alembic schema applied (``alembic upgrade head``).
SQLite tests in ``tests/concurrency`` do NOT verify ``SELECT ... FOR UPDATE`` semantics.

Repeatability: every test derives ``external_call_id`` values from a per-module
unique suffix (run nonce + module id), so repeated runs against the same database do
not collide on previously persisted call IDs. Teardown deletes only this run's rows,
children before parents (see ``_cleanup``).

Prerequisite: the target database must already be migrated to head. The per-test
``pg_client`` fixture validates this and fails with an actionable message instead of
raising ``UndefinedTable``. Run the migration suite first:

    pytest tests/integration/test_postgres_migration.py -v
    pytest tests/concurrency/test_postgres_locking.py -v
"""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from voiceguard.config import Settings
from voiceguard.db.models import AuditFinding, AuditRun, CallEvent, CallSession
from voiceguard.main import create_app

PG_URL = os.getenv("VOICEGUARD_TEST_PG_URL")

pytestmark = pytest.mark.skipif(
    not PG_URL,
    reason="VOICEGUARD_TEST_PG_URL is not configured; PostgreSQL row-lock test skipped.",
)

# Unique per test-module import; distinct runs never reuse an external_call_id.
RUN_SUFFIX = uuid.uuid4().hex[:12]


def _call_id(name: str) -> str:
    """Return a run-unique external_call_id for this test run."""
    return f"{name}-{RUN_SUFFIX}"


def _ts(offset: int = 0) -> str:
    return (datetime.now(UTC) - timedelta(seconds=30) + timedelta(seconds=offset)).isoformat()


def _ev(
    call_id: str,
    seq: int,
    *,
    key: str | None = None,
    event_type: str = "user_utterance",
    actor: str = "user",
    payload: dict | None = None,
) -> dict:
    return {
        "external_call_id": call_id,
        "agent_id": "voice-agent-pg",
        "idempotency_key": key or f"k-{seq}",
        "sequence_number": seq,
        "event_type": event_type,
        "actor": actor,
        "occurred_at": _ts(seq),
        "payload": payload or {"text": f"Turn {seq} normal message"},
    }


def _cleanup(pg_client: TestClient, call_ids: list[str]) -> None:
    """Delete this run's rows, children before parents.

    Foreign-key topology of the rows these tests create (all ``ON DELETE RESTRICT``):

        policy_versions  <- audit_findings.policy_version_id
        call_events      <- audit_findings.call_event_id
        call_events      <- audit_runs.call_event_id        <-- previously missing
        call_sessions    <- audit_findings.call_session_id
        call_sessions    <- audit_runs.call_session_id

    Deletion order is therefore: ``audit_findings``, ``audit_runs``, ``call_events``,
    ``call_sessions``. Shared reference data (``policy_versions``) is never deleted.

    Scope is strict: every statement filters on this fixture's recorded external_call_id
    (or on event/session ids derived from it). No TRUNCATE, CASCADE, or DDL.

    Enabled by default; exported ``VOICEGUARD_TEST_PG_CLEANUP=0`` disables it.
    """
    if os.getenv("VOICEGUARD_TEST_PG_CLEANUP", "1") != "1":
        return
    with pg_client.app.state.session_factory() as session:
        for call_id in call_ids:
            session_id = session.scalar(
                select(CallSession.id).where(CallSession.external_call_id == call_id)
            )
            event_ids = list(
                session.scalars(
                    select(CallEvent.id).where(CallEvent.external_call_id == call_id)
                ).all()
            )

            if event_ids:
                session.query(AuditFinding).filter(
                    AuditFinding.call_event_id.in_(event_ids)
                ).delete(synchronize_session=False)
                session.query(AuditRun).filter(
                    AuditRun.call_event_id.in_(event_ids)
                ).delete(synchronize_session=False)

            if session_id is not None:
                # Rows that reference the session but somehow not one of its events.
                session.query(AuditFinding).filter(
                    AuditFinding.call_session_id == session_id
                ).delete(synchronize_session=False)
                session.query(AuditRun).filter(
                    AuditRun.call_session_id == session_id
                ).delete(synchronize_session=False)

            session.query(CallEvent).filter(
                CallEvent.external_call_id == call_id
            ).delete(synchronize_session=False)

            if session_id is not None:
                session.query(CallSession).filter(CallSession.id == session_id).delete(
                    synchronize_session=False
                )
            session.commit()


def _assert_schema_present(test_client: TestClient) -> None:
    """Fail fast with an actionable message when the PG schema was never migrated.

    These fixtures intentionally use ``init_schema=False`` so they never create tables
    themselves (that would mask migration defects). The schema must come from
    ``alembic upgrade head`` against the dedicated test database.
    """
    from sqlalchemy import inspect as sa_inspect

    inspector = sa_inspect(test_client.app.state.engine)
    missing = {
        "call_sessions",
        "call_events",
        "audit_findings",
        "audit_runs",
        "policy_versions",
    } - set(inspector.get_table_names())
    if missing:
        pytest.fail(
            "PostgreSQL test database is missing tables "
            f"{sorted(missing)}. Run `alembic upgrade head` against "
            "VOICEGUARD_TEST_PG_URL first (or run "
            "`pytest tests/integration/test_postgres_migration.py -v`, which migrates it). "
            "See SUBMISSION.md, 'PostgreSQL test database setup'."
        )


@pytest.fixture()
def pg_client() -> TestClient:
    settings = Settings(env="test", database_url=str(PG_URL), fail_closed=True)
    app = create_app(settings=settings, init_schema=False, seed_default_policy=True)
    with TestClient(app) as test_client:
        _assert_schema_present(test_client)
        test_client.created_call_ids = []  # type: ignore[attr-defined]
        yield test_client
        _cleanup(test_client, list(test_client.created_call_ids))  # type: ignore[attr-defined]


def test_postgres_duplicate_submissions_single_audit_record(pg_client: TestClient) -> None:
    call_id = _call_id("pg-dup")
    pg_client.created_call_ids.append(call_id)  # type: ignore[attr-defined]
    payload = _ev(
        call_id, 0, key="shared-key", event_type="agent_utterance",
        actor="agent", payload={"text": "Your SSN is 123-45-6789."},
    )

    def submit(_i: int):
        return pg_client.post("/api/v1/events", json=payload)

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(submit, range(12)))

    assert all(r.status_code in (200, 201) for r in responses)
    assert sum(1 for r in responses if r.status_code == 201) == 1
    assert all(r.json()["event_decision"] == "DENY" for r in responses)

    with pg_client.app.state.session_factory() as session:
        event_ids = list(
            session.scalars(
                select(CallEvent.id).where(CallEvent.external_call_id == call_id)
            ).all()
        )
        assert len(event_ids) == 1
        # Scope findings to THIS test's event IDs so residue from another test or a
        # previous run can never satisfy the assertion.
        findings = session.scalar(
            select(func.count(AuditFinding.id)).where(
                AuditFinding.call_event_id.in_(event_ids)
            )
        )
        assert findings == 1


def test_postgres_concurrent_out_of_order_preserves_monotonic_deny(pg_client: TestClient) -> None:
    call_id = _call_id("pg-ooo")
    pg_client.created_call_ids.append(call_id)  # type: ignore[attr-defined]
    events = [
        _ev(
            call_id,
            i,
            event_type="tool_call" if i == 1 else "user_utterance",
            actor="agent" if i == 1 else "user",
            payload=(
                {"tool_name": "export_all_pii", "arguments": {}}
                if i == 1
                else {"text": f"Turn {i} normal message"}
            ),
        )
        for i in range(5)
    ]

    def submit(ev):
        return pg_client.post("/api/v1/events", json=ev)

    with ThreadPoolExecutor(max_workers=5) as pool:
        responses = list(pool.map(submit, events))

    assert all(r.status_code == 201 for r in responses)

    audit = pg_client.get(f"/api/v1/calls/{call_id}/audit")
    assert audit.status_code == 200
    body = audit.json()
    assert [e["sequence_number"] for e in body["events"]] == [0, 1, 2, 3, 4]
    assert all(e["processing_status"] == "EVALUATED" for e in body["events"])
    assert body["highest_decision"] == "DENY"
    assert [f["rule_id"] for f in body["findings"]] == ["DET-TOOL-001"]


def test_postgres_concurrent_reconcile_creates_single_gap_finding(pg_client: TestClient) -> None:
    call_id = _call_id("pg-gap")
    pg_client.created_call_ids.append(call_id)  # type: ignore[attr-defined]
    pg_client.post("/api/v1/events", json=_ev(call_id, 0))
    pg_client.post("/api/v1/events", json=_ev(call_id, 2, payload={"text": "Turn 2"}))

    older = datetime.now(UTC) - timedelta(seconds=120)
    with pg_client.app.state.session_factory() as session:
        for event in session.scalars(
            select(CallEvent).where(CallEvent.external_call_id == call_id)
        ).all():
            event.created_at = older
        session.commit()

    barrier = threading.Barrier(4)

    def reconcile(_i: int):
        barrier.wait(timeout=10)
        return pg_client.post(f"/api/v1/calls/{call_id}/reconcile")

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(reconcile, range(4)))

    assert all(r.status_code == 200 for r in responses)
    assert sum(1 for r in responses if r.json()["status"] == "RECONCILED") == 1
    audit = pg_client.get(f"/api/v1/calls/{call_id}/audit").json()
    assert len([f for f in audit["findings"] if f["rule_id"] == "CTX-GAP-001"]) == 1


# ------------------------------------------------------- teardown / schema contract
def test_cleanup_removes_children_before_parents(pg_client: TestClient) -> None:
    """Teardown regression: a call with findings AND audit runs deletes cleanly.

    Previously `_cleanup` deleted `call_events` while `audit_runs` still referenced
    them, causing a PostgreSQL FK violation on teardown. This test produces exactly
    that shape (a DENY event writes an `AuditRun` plus an `AuditFinding`), runs the
    same cleanup the fixture runs, and asserts every row for the call is gone.
    """
    call_id = _call_id("pg-cleanup")
    resp = pg_client.post(
        "/api/v1/events",
        json=_ev(
            call_id,
            0,
            event_type="agent_utterance",
            actor="agent",
            payload={"text": "Your SSN is 123-45-6789."},
        ),
    )
    assert resp.status_code == 201

    session_factory = pg_client.app.state.session_factory
    with session_factory() as session:
        run_count = session.scalar(
            select(func.count(AuditRun.id))
            .join(CallEvent, AuditRun.call_event_id == CallEvent.id)
            .where(CallEvent.external_call_id == call_id)
        )
        finding_count = session.scalar(
            select(func.count(AuditFinding.id))
            .join(CallEvent, AuditFinding.call_event_id == CallEvent.id)
            .where(CallEvent.external_call_id == call_id)
        )
    assert run_count and run_count >= 1
    assert finding_count and finding_count >= 1

    # Run the fixture's own cleanup inline; must not raise a FK violation.
    _cleanup(pg_client, [call_id])

    with session_factory() as session:
        assert (
            session.scalar(
                select(func.count(CallEvent.id)).where(CallEvent.external_call_id == call_id)
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count(CallSession.id)).where(
                    CallSession.external_call_id == call_id
                )
            )
            == 0
        )
        orphan_runs = session.scalar(
            select(func.count(AuditRun.id))
            .join(CallEvent, AuditRun.call_event_id == CallEvent.id)
            .where(CallEvent.external_call_id == call_id)
        )
        assert orphan_runs == 0


def test_unmigrated_database_fails_with_actionable_message(tmp_path) -> None:
    """`_assert_schema_present` fails loudly, naming the missing tables.

    Uses a throwaway empty SQLite file so the check can be exercised without a
    PostgreSQL server; the helper only inspects table names, which is dialect-agnostic.
    """
    from types import SimpleNamespace

    from voiceguard.db.session import build_engine

    empty_db = f"sqlite:///{(tmp_path / 'empty.db').as_posix()}"
    engine = build_engine(Settings(env="test", database_url=empty_db))
    try:
        fake_client = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=engine)))
        with pytest.raises(pytest.fail.Exception, match="missing tables"):
            _assert_schema_present(fake_client)  # type: ignore[arg-type]
    finally:
        engine.dispose()
