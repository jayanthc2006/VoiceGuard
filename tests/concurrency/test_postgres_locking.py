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
from sqlalchemy import func, select, text

from voiceguard.config import Settings
from voiceguard.db.models import AuditFinding, AuditRun, CallEvent, CallSession
from voiceguard.domain import ProcessingStatus
from voiceguard.main import create_app
from voiceguard.security import (
    PRODUCER_ID_HEADER,
    PRODUCER_TOKEN_HEADER,
    PRODUCER_VOICE_GATEWAY,
)
from voiceguard.worker.claimer import QueueClaimer, StaleClaimError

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
    settings = Settings(
        env="test",
        database_url=str(PG_URL),
        fail_closed=True,
        voice_gateway_token="test-pg-vg-token",
    )
    app = create_app(settings=settings, init_schema=False, seed_default_policy=True)
    headers = {
        PRODUCER_ID_HEADER: PRODUCER_VOICE_GATEWAY,
        PRODUCER_TOKEN_HEADER: "test-pg-vg-token",
    }
    with TestClient(app, headers=headers) as test_client:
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


def _make_independent_pg_worker(
    worker_id: str,
    *,
    lease_seconds: int = 30,
    max_event_retries: int = 3,
):
    """Build a worker with its own Engine, sessionmaker, and no shared Python _CallLockPool."""
    from voiceguard.db.session import build_engine, build_session_factory
    from voiceguard.policy import FailClosedPolicyCoordinator
    from voiceguard.services import AuditCoordinator, MetricsCollector
    from voiceguard.worker import AuditWorker, QueueClaimer

    settings = Settings(
        env="test",
        database_url=str(PG_URL),
        fail_closed=True,
        audit_mode="async",
        worker_lease_seconds=lease_seconds,
        max_event_retries=max_event_retries,
        worker_db_pool_size=3,
        worker_db_max_overflow=2,
    )
    engine = build_engine(
        settings.model_copy(
            update={
                "db_pool_size": settings.worker_db_pool_size,
                "db_max_overflow": settings.worker_db_max_overflow,
            }
        )
    )
    session_factory = build_session_factory(engine)
    coordinator = AuditCoordinator(
        settings=settings,
        policy_coordinator=FailClosedPolicyCoordinator(fail_closed=True),
        metrics=MetricsCollector(),
    )
    claimer = QueueClaimer(
        session_factory=session_factory,
        lease_seconds=lease_seconds,
        max_event_retries=max_event_retries,
        call_locks=None,  # Authoritative PostgreSQL row locks only; no shared Python lock
    )
    worker = AuditWorker(
        settings=settings,
        session_factory=session_factory,
        audit_coordinator=coordinator,
        claimer=claimer,
        worker_id=worker_id,
    )
    return worker, engine


@pytest.fixture()
def pg_async_client() -> TestClient:
    settings = Settings(
        env="test",
        database_url=str(PG_URL),
        fail_closed=True,
        audit_mode="async",
        voice_gateway_token="test-pg-vg-token",
    )
    app = create_app(settings=settings, init_schema=False, seed_default_policy=True)
    headers = {
        PRODUCER_ID_HEADER: PRODUCER_VOICE_GATEWAY,
        PRODUCER_TOKEN_HEADER: "test-pg-vg-token",
    }
    with TestClient(app, headers=headers) as test_client:
        _assert_schema_present(test_client)
        test_client.created_call_ids = []  # type: ignore[attr-defined]
        yield test_client
        _cleanup(test_client, list(test_client.created_call_ids))  # type: ignore[attr-defined]


def test_postgres_parallel_distinct_call_claiming(pg_async_client: TestClient) -> None:
    """Scenario 1: Multiple independent workers claim and process distinct calls concurrently."""
    call_ids = [_call_id(f"pg-par-{i}") for i in range(12)]
    pg_async_client.created_call_ids.extend(call_ids)  # type: ignore[attr-defined]

    for cid in call_ids:
        r = pg_async_client.post("/api/v1/events", json=_ev(cid, 0))
        assert r.status_code == 201
        assert r.json()["processing_status"] == "PENDING"

    workers_and_engines = [_make_independent_pg_worker(f"pg-w-par-{i}") for i in range(4)]
    barrier = threading.Barrier(4, timeout=10)
    claimed_calls: list[str] = []
    claim_lock = threading.Lock()

    try:
        # First wave: verify 4 workers simultaneously hold 4 distinct PROCESSING claims
        def claim_one(idx: int):
            worker, _ = workers_and_engines[idx]
            claimed = worker.claimer.claim_next(worker.worker_id)
            assert claimed is not None
            with claim_lock:
                claimed_calls.append(claimed.external_call_id)
            barrier.wait()
            # Complete the claimed event through normal Phase 2 path
            with worker.session_factory() as s:
                prepared = worker.audit_coordinator.prepare_evaluation(
                    s, claimed.call_session_id, claimed.event_id
                )
            assert prepared is not None
            result, latency_ms = worker.audit_coordinator.run_prepared_evaluation(prepared)
            worker._persist_evaluation_success(
                claim=claimed,
                policy_id=prepared.policy_id,
                result=result,
                latency_ms=latency_ms,
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(claim_one, range(4)))

        assert len(set(claimed_calls)) == 4

        # Drain remaining 8 calls across all 4 independent workers in parallel
        def drain_all(idx: int):
            worker, _ = workers_and_engines[idx]
            while worker.run_once():
                pass

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(drain_all, range(4)))

        for cid in call_ids:
            audit = pg_async_client.get(f"/api/v1/calls/{cid}/audit").json()
            assert audit["events"][0]["processing_status"] == "EVALUATED"
            assert audit["events"][0]["event_decision"] == "ALLOW"
    finally:
        for _, eng in workers_and_engines:
            eng.dispose()


def test_postgres_same_call_multi_worker_contention(pg_async_client: TestClient) -> None:
    """Scenario 2: 4 independent workers racing on 1 call drain 0..7 in strict order."""
    call_id = _call_id("pg-same-call")
    pg_async_client.created_call_ids.append(call_id)  # type: ignore[attr-defined]

    for seq in range(8):
        ev = _ev(
            call_id,
            seq,
            event_type="tool_call" if seq == 4 else "user_utterance",
            actor="agent" if seq == 4 else "user",
            payload=(
                {"tool_name": "export_all_pii", "arguments": {}}
                if seq == 4
                else {"text": f"Turn {seq}"}
            ),
        )
        assert pg_async_client.post("/api/v1/events", json=ev).status_code == 201

    workers_and_engines = [_make_independent_pg_worker(f"pg-w-same-{i}") for i in range(4)]
    try:
        def drain(idx: int):
            worker, _ = workers_and_engines[idx]
            for _ in range(30):
                if not worker.run_once():
                    threading.Event().wait(0.01)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(drain, range(4)))

        audit = pg_async_client.get(f"/api/v1/calls/{call_id}/audit").json()
        assert [e["sequence_number"] for e in audit["events"]] == list(range(8))
        assert all(e["processing_status"] == "EVALUATED" for e in audit["events"])
        assert audit["highest_decision"] == "DENY"
        assert len(audit["findings"]) == 1
        assert audit["findings"][0]["rule_id"] == "DET-TOOL-001"
    finally:
        for _, eng in workers_and_engines:
            eng.dispose()


def test_postgres_concurrent_async_ingestion_and_multi_worker_draining(
    pg_async_client: TestClient,
) -> None:
    """Scenario 3: Out-of-order concurrent async ingestion while 3 independent workers drain."""
    call_id = _call_id("pg-ingest-drain")
    pg_async_client.created_call_ids.append(call_id)  # type: ignore[attr-defined]

    events = [
        _ev(
            call_id,
            seq,
            event_type="tool_call" if seq == 2 else "user_utterance",
            actor="agent" if seq == 2 else "user",
            payload=(
                {"tool_name": "export_all_pii", "arguments": {}}
                if seq == 2
                else {"text": f"Async turn {seq}"}
            ),
        )
        for seq in reversed(range(6))
    ]
    workers_and_engines = [_make_independent_pg_worker(f"pg-w-ing-{i}") for i in range(3)]
    stop_flag = threading.Event()

    def run_worker(idx: int):
        worker, _ = workers_and_engines[idx]
        while not stop_flag.is_set():
            if not worker.run_once():
                threading.Event().wait(0.01)

    try:
        with ThreadPoolExecutor(max_workers=9) as pool:
            worker_futs = [pool.submit(run_worker, i) for i in range(3)]
            ingest_resps = list(
                pool.map(lambda ev: pg_async_client.post("/api/v1/events", json=ev), events)
            )
            assert all(r.status_code == 201 for r in ingest_resps)

            deadline = datetime.now(UTC) + timedelta(seconds=10)
            while datetime.now(UTC) < deadline:
                audit = pg_async_client.get(f"/api/v1/calls/{call_id}/audit").json()
                if len(audit["events"]) == 6 and all(
                    e["processing_status"] == "EVALUATED" for e in audit["events"]
                ):
                    break
                threading.Event().wait(0.02)

            stop_flag.set()
            for fut in worker_futs:
                fut.result(timeout=5)

        audit = pg_async_client.get(f"/api/v1/calls/{call_id}/audit").json()
        assert [e["sequence_number"] for e in audit["events"]] == [0, 1, 2, 3, 4, 5]
        assert all(e["processing_status"] == "EVALUATED" for e in audit["events"])
        assert audit["highest_decision"] == "DENY"
        assert len(audit["findings"]) == 1
    finally:
        stop_flag.set()
        for _, eng in workers_and_engines:
            eng.dispose()


def test_postgres_multi_worker_stale_lease_recovery_and_aba(pg_async_client: TestClient) -> None:
    """Scenario 4: Expired lease recovered under contention; stale worker fenced out on PG."""
    call_id = _call_id("pg-stale-aba")
    pg_async_client.created_call_ids.append(call_id)  # type: ignore[attr-defined]
    assert pg_async_client.post("/api/v1/events", json=_ev(call_id, 0)).status_code == 201

    w1, e1 = _make_independent_pg_worker("pg-w-aba-1")
    w2, e2 = _make_independent_pg_worker("pg-w-aba-2")
    w3, e3 = _make_independent_pg_worker("pg-w-aba-3")
    try:
        stale_claim = w1.claimer.claim_next(w1.worker_id)
        assert stale_claim is not None
        assert stale_claim.claim_generation == 1

        # Prepare evaluation for Worker 1 before lease expires
        with w1.session_factory() as s:
            prepared_1 = w1.audit_coordinator.prepare_evaluation(
                s, stale_claim.call_session_id, stale_claim.event_id
            )
        assert prepared_1 is not None
        res_1, lat_1 = w1.audit_coordinator.run_prepared_evaluation(prepared_1)

        # Expire Worker 1's lease
        with pg_async_client.app.state.session_factory() as s:
            ev = s.get(CallEvent, stale_claim.event_id)
            assert ev is not None
            ev.lease_expires_at = datetime.now(UTC) - timedelta(seconds=10)
            s.commit()

        # Workers 2 and 3 race recovery and re-claiming simultaneously
        def recover_and_claim(worker):
            worker.claimer.recover_stale_leases()
            return worker.claimer.claim_next(worker.worker_id)

        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(recover_and_claim, [w2, w3]))

        winners = [c for c in claims if c is not None]
        assert len(winners) == 1
        winner_claim = winners[0]
        assert winner_claim.claim_generation == 2
        assert winner_claim.claim_token != stale_claim.claim_token

        # Stale Worker 1 tries to commit -> fenced out cleanly without mutating state
        w1._persist_evaluation_success(
            claim=stale_claim,
            policy_id=prepared_1.policy_id,
            result=res_1,
            latency_ms=lat_1,
        )
        with pg_async_client.app.state.session_factory() as s:
            ev = s.get(CallEvent, stale_claim.event_id)
            assert ev is not None
            assert ev.processing_status == "PROCESSING"
            assert ev.claim_token == winner_claim.claim_token

        # Winner completes cleanly
        winner_worker = w2 if winner_claim.worker_id == w2.worker_id else w3
        winner_worker._persist_evaluation_success(
            claim=winner_claim,
            policy_id=prepared_1.policy_id,
            result=res_1,
            latency_ms=lat_1,
        )
        audit = pg_async_client.get(f"/api/v1/calls/{call_id}/audit").json()
        assert audit["events"][0]["processing_status"] == "EVALUATED"
    finally:
        e1.dispose()
        e2.dispose()
        e3.dispose()


def test_postgres_multi_worker_retry_contention_with_manual_retry(
    pg_async_client: TestClient,
) -> None:
    """Scenario 5: Independent workers racing on retry-due FAILED rows with manual /retry-failed."""
    call_ids = [_call_id(f"pg-retry-c-{i}") for i in range(6)]
    dlq_call_id = _call_id("pg-retry-dlq")
    pg_async_client.created_call_ids.extend(call_ids + [dlq_call_id])  # type: ignore[attr-defined]

    for cid in call_ids + [dlq_call_id]:
        assert pg_async_client.post("/api/v1/events", json=_ev(cid, 0)).status_code == 201

    with pg_async_client.app.state.session_factory() as s:
        past = datetime.now(UTC) - timedelta(seconds=5)
        for cid in call_ids:
            ev = s.scalar(select(CallEvent).where(CallEvent.external_call_id == cid))
            assert ev is not None
            ev.processing_status = "FAILED"
            ev.failure_kind = "TRANSIENT"
            ev.retry_count = 1
            ev.next_retry_at = past
        dlq_ev = s.scalar(select(CallEvent).where(CallEvent.external_call_id == dlq_call_id))
        assert dlq_ev is not None
        dlq_ev.processing_status = "DEAD_LETTER"
        dlq_ev.failure_kind = "PERMANENT"
        dlq_ev.retry_count = 1
        dlq_ev.dead_lettered_at = past
        s.commit()

    workers_and_engines = [_make_independent_pg_worker(f"pg-w-ret-{i}") for i in range(3)]
    try:
        def worker_drain(idx: int):
            worker, _ = workers_and_engines[idx]
            while worker.run_once():
                pass

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(worker_drain, i) for i in range(3)]
            manual_resp = pool.submit(pg_async_client.post, "/api/v1/events/retry-failed")
            for fut in futs:
                fut.result(timeout=10)
            assert manual_resp.result(timeout=10).status_code == 200

        for cid in call_ids:
            audit = pg_async_client.get(f"/api/v1/calls/{cid}/audit").json()
            assert audit["events"][0]["processing_status"] == "EVALUATED"

        dlq_audit = pg_async_client.get(f"/api/v1/calls/{dlq_call_id}/audit").json()
        assert dlq_audit["events"][0]["processing_status"] == "DEAD_LETTER"
    finally:
        for _, eng in workers_and_engines:
            eng.dispose()


def test_postgres_no_gap_starvation_with_55_gapped_calls(pg_async_client: TestClient) -> None:
    """Scenario 6: 55 gapped calls (missing seq 0) must not starve 4 ready calls."""
    gapped_ids = [_call_id(f"pg-gap-{i}") for i in range(55)]
    ready_ids = [_call_id(f"pg-ready-{i}") for i in range(4)]
    pg_async_client.created_call_ids.extend(gapped_ids + ready_ids)  # type: ignore[attr-defined]

    for cid in gapped_ids:
        assert pg_async_client.post("/api/v1/events", json=_ev(cid, 1)).status_code == 201
    for cid in ready_ids:
        assert pg_async_client.post("/api/v1/events", json=_ev(cid, 0)).status_code == 201

    workers_and_engines = [_make_independent_pg_worker(f"pg-w-starve-{i}") for i in range(2)]
    try:
        def drain(idx: int):
            worker, _ = workers_and_engines[idx]
            while worker.run_once():
                pass

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(drain, range(2)))

        for cid in ready_ids:
            audit = pg_async_client.get(f"/api/v1/calls/{cid}/audit").json()
            assert audit["events"][0]["processing_status"] == "EVALUATED"

        # Sample gapped calls remain safely PENDING (seq 0 still missing)
        for cid in gapped_ids[:5]:
            audit = pg_async_client.get(f"/api/v1/calls/{cid}/audit").json()
            assert audit["events"][0]["processing_status"] == "PENDING"
    finally:
        for _, eng in workers_and_engines:
            eng.dispose()


def test_postgres_claim_query_plan_avoids_call_sessions_seq_scan_and_sort(
    pg_async_client: TestClient,
) -> None:
    """Optimized claim query must use index-ordered event scans without call_sessions seq scan."""
    from sqlalchemy.dialects import postgresql

    engine = pg_async_client.app.state.engine  # type: ignore[union-attr]
    claimer = QueueClaimer(pg_async_client.app.state.session_factory)  # type: ignore[union-attr]

    for status, expected_idx in (
        (ProcessingStatus.PENDING, "ix_call_events_status_created"),
        (ProcessingStatus.FAILED, "ix_call_events_status_next_retry"),
    ):
        stmt = claimer._build_postgres_claim_stmt(status=status, skipped_session_ids=[])
        compiled = stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
        with engine.connect() as conn:
            # Discourage both sequential scans and explicit sorting locally so this EXPLAIN
            # check verifies that the intended index-ordered claim plans are available even
            # on an empty or tiny disposable *_test database.
            conn.execute(text("SET LOCAL enable_seqscan = off"))
            conn.execute(text("SET LOCAL enable_sort = off"))
            plan_text = "\n".join(
                row[0] for row in conn.execute(text(f"EXPLAIN {compiled}")).all()
            )
            conn.rollback()
        assert "LockRows" in plan_text
        assert expected_idx in plan_text
        assert "Seq Scan on call_sessions" not in plan_text
        assert "Sort Key:" not in plan_text


def test_postgres_optimized_claim_ordering_out_of_order_retry_and_fencing(
    pg_async_client: TestClient,
) -> None:
    """Verify multi-event ordering, out-of-order gating, retry eligibility, and fencing."""
    multi_cid = _call_id("pg-opt-multi")
    ooo_cid = _call_id("pg-opt-ooo")
    retry_cid = _call_id("pg-opt-retry")
    pg_async_client.created_call_ids.extend([multi_cid, ooo_cid, retry_cid])  # type: ignore[attr-defined]

    # 1. Multi-event call (seq 0..3 all PENDING)
    for seq in range(4):
        assert pg_async_client.post("/api/v1/events", json=_ev(multi_cid, seq)).status_code == 201

    # 2. Out-of-order call (seq 2 arrives before seq 0 and seq 1)
    assert pg_async_client.post("/api/v1/events", json=_ev(ooo_cid, 2)).status_code == 201
    assert pg_async_client.post("/api/v1/events", json=_ev(ooo_cid, 0)).status_code == 201

    # 3. Retry call (seq 0 starts PENDING, then marked FAILED with due next_retry_at)
    assert pg_async_client.post("/api/v1/events", json=_ev(retry_cid, 0)).status_code == 201
    session_factory = pg_async_client.app.state.session_factory  # type: ignore[union-attr]
    with session_factory() as db:
        retry_ev = db.scalar(
            select(CallEvent).where(
                CallEvent.external_call_id == retry_cid, CallEvent.sequence_number == 0
            )
        )
        assert retry_ev is not None
        retry_ev.processing_status = ProcessingStatus.FAILED.value
        retry_ev.retry_count = 1
        retry_ev.failure_kind = "TRANSIENT"
        retry_ev.next_retry_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    worker_a, eng_a = _make_independent_pg_worker("pg-opt-w-a")
    worker_b, eng_b = _make_independent_pg_worker("pg-opt-w-b")
    try:
        # Retry-due FAILED event is prioritized and claimed first.
        c_retry = worker_a.claimer.claim_next(worker_a.worker_id)
        assert c_retry is not None
        assert c_retry.external_call_id == retry_cid
        assert c_retry.sequence_number == 0

        # Claim fencing: bumping claim_generation invalidates the in-flight claim.
        with session_factory() as db:
            ev_row = db.get(CallEvent, c_retry.event_id)
            assert ev_row is not None
            ev_row.claim_generation += 1
            db.commit()
            with pytest.raises(StaleClaimError):
                QueueClaimer.assert_claim_active(ev_row, c_retry)
            # Restore so worker_a can cleanly drain the call.
            ev_row.claim_generation = c_retry.claim_generation
            ev_row.processing_status = ProcessingStatus.PENDING.value
            ev_row.claimed_by = None
            ev_row.claim_token = None
            ev_row.lease_expires_at = None
            db.commit()

        # Competing workers drain multi_cid (0..3 in order), retry_cid (0), and ooo_cid (0 only).
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda w: [w.run_once() for _ in range(10)], [worker_a, worker_b]))

        multi_audit = pg_async_client.get(f"/api/v1/calls/{multi_cid}/audit").json()
        assert [e["processing_status"] for e in multi_audit["events"]] == ["EVALUATED"] * 4

        retry_audit = pg_async_client.get(f"/api/v1/calls/{retry_cid}/audit").json()
        assert retry_audit["events"][0]["processing_status"] == "EVALUATED"

        # ooo_cid seq 0 is EVALUATED; seq 2 remains strictly PENDING while seq 1 is missing.
        ooo_audit = pg_async_client.get(f"/api/v1/calls/{ooo_cid}/audit").json()
        by_seq = {e["sequence_number"]: e["processing_status"] for e in ooo_audit["events"]}
        assert by_seq == {0: "EVALUATED", 2: "PENDING"}

        # Delivering missing seq 1 unblocks seq 1 and seq 2 in contiguous order.
        assert pg_async_client.post("/api/v1/events", json=_ev(ooo_cid, 1)).status_code == 201
        while worker_a.run_once():
            pass
        ooo_final = pg_async_client.get(f"/api/v1/calls/{ooo_cid}/audit").json()
        assert [e["processing_status"] for e in ooo_final["events"]] == ["EVALUATED"] * 3
    finally:
        eng_a.dispose()
        eng_b.dispose()
