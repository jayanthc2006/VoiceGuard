"""Integration tests for M2.1 async ingestion, background worker lifecycle, and invariants."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from voiceguard.config import Settings
from voiceguard.db.models import AuditFinding, AuditRun, CallEvent, PolicyVersion, WorkerHeartbeat
from voiceguard.domain import Decision, ProcessingStatus
from voiceguard.main import create_app
from voiceguard.policy import DEFAULT_POLICY_CONFIG, compute_canonical_sha256
from voiceguard.security import (
    PRODUCER_ID_HEADER,
    PRODUCER_TOKEN_HEADER,
    PRODUCER_VOICE_GATEWAY,
)
from voiceguard.worker import AuditWorker, QueueClaimer


def _ts(offset: int = 0) -> str:
    return (datetime.now(UTC) - timedelta(seconds=45) + timedelta(seconds=offset)).isoformat()


def _make_async_client_and_worker(
    db_url: str,
    *,
    worker_id: str = "worker-test-1",
    lease_seconds: int = 30,
) -> tuple[TestClient, AuditWorker]:
    settings = Settings(
        env="test",
        database_url=db_url,
        fail_closed=True,
        audit_mode="async",
        worker_poll_interval_ms=20,
        worker_lease_seconds=lease_seconds,
        worker_heartbeat_interval_seconds=5,
        worker_heartbeat_stale_seconds=15,
        voice_gateway_token="test-worker-vg-token",
    )
    app = create_app(settings=settings, init_schema=False, seed_default_policy=True)
    client = TestClient(
        app,
        headers={
            PRODUCER_ID_HEADER: PRODUCER_VOICE_GATEWAY,
            PRODUCER_TOKEN_HEADER: "test-worker-vg-token",
        },
    )
    claimer = QueueClaimer(
        session_factory=app.state.session_factory,
        lease_seconds=lease_seconds,
        call_locks=app.state.ingestion_service._call_locks,
    )
    worker = AuditWorker(
        settings=settings,
        session_factory=app.state.session_factory,
        audit_coordinator=app.state.audit_coordinator,
        claimer=claimer,
        worker_id=worker_id,
    )
    return client, worker


def test_async_ingestion_and_worker_draining_preserve_invariants(db_url: str) -> None:
    client, worker = _make_async_client_and_worker(db_url)
    with client:
        # 1. Clean event stays PENDING with event_decision=None (no provisional ALLOW)
        r0 = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "async-call-1",
                "agent_id": "voice-agent-async",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Please transfer $50."},
            },
        )
        assert r0.status_code == 201
        assert r0.json()["processing_status"] == ProcessingStatus.PENDING.value
        assert r0.json()["event_decision"] is None

        # 2. Critical unsafe tool call returns DENY immediately at ingest while PENDING
        r1 = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "async-call-1",
                "agent_id": "voice-agent-async",
                "idempotency_key": "k1",
                "sequence_number": 1,
                "event_type": "tool_call",
                "actor": "agent",
                "occurred_at": _ts(1),
                "payload": {"tool_name": "export_all_pii", "arguments": {}},
            },
        )
        assert r1.status_code == 201
        assert r1.json()["processing_status"] == ProcessingStatus.PENDING.value
        assert r1.json()["event_decision"] == Decision.DENY.value
        assert r1.json()["call_decision"] == Decision.DENY.value

        # 3. Safe follow-up + call_ended
        r2 = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "async-call-1",
                "agent_id": "voice-agent-async",
                "idempotency_key": "k2",
                "sequence_number": 2,
                "event_type": "call_ended",
                "actor": "system",
                "occurred_at": _ts(2),
                "payload": {"reason": "completed"},
            },
        )
        assert r2.status_code == 201
        assert r2.json()["processing_status"] == ProcessingStatus.PENDING.value

        # Worker drains 0 -> 1 -> 2 in strict order
        assert worker.run_once() is True
        assert worker.run_once() is True
        assert worker.run_once() is True
        assert worker.run_once() is False

        audit = client.get("/api/v1/calls/async-call-1/audit").json()
        assert audit["highest_decision"] == Decision.DENY.value
        assert audit["status"] == "ENDED"
        assert [e["sequence_number"] for e in audit["events"]] == [0, 1, 2]
        assert all(
            e["processing_status"] == ProcessingStatus.EVALUATED.value for e in audit["events"]
        )
        # Finding persisted once (deduplicated across ingest pre-check and worker completion)
        assert len(audit["findings"]) == 1
        assert audit["findings"][0]["rule_id"] == "DET-TOOL-001"

        with client.app.state.session_factory() as session:
            runs = session.scalar(select(func.count(AuditRun.id)))
            assert runs >= 3


def test_policy_version_pinned_for_reproducibility_during_worker_evaluation(db_url: str) -> None:
    client, worker = _make_async_client_and_worker(db_url)
    with client:
        resp = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "async-policy-pin",
                "agent_id": "voice-agent-async",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "tool_call",
                "actor": "agent",
                "occurred_at": _ts(0),
                "payload": {"tool_name": "delete_customer_account", "arguments": {}},
            },
        )
        assert resp.status_code == 201

        coordinator = client.app.state.policy_coordinator
        original_eval = coordinator.evaluate

        def eval_while_activating_v2(ctx, policy):
            # Activate a newer PolicyVersion v2.0.0 mid-evaluation
            with client.app.state.session_factory() as s:
                v2_cfg = dict(DEFAULT_POLICY_CONFIG, max_autonomous_transfer_amount=1000.0)
                s.add(
                    PolicyVersion(
                        policy_name="voiceguard-core",
                        version="v2.0.0",
                        is_active=True,
                        is_critical=True,
                        config_json=v2_cfg,
                        config_sha256=compute_canonical_sha256(v2_cfg),
                    )
                )
                s.commit()
            return original_eval(ctx, policy)

        coordinator.evaluate = eval_while_activating_v2
        try:
            assert worker.run_once() is True
        finally:
            coordinator.evaluate = original_eval

        with client.app.state.session_factory() as session:
            v1 = session.scalar(
                select(PolicyVersion).where(PolicyVersion.version == "v1.0.0")
            )
            assert v1 is not None
            runs = session.scalars(select(AuditRun).order_by(AuditRun.created_at.desc())).all()
            assert runs[0].policy_version_id == v1.id
            findings = session.scalars(select(AuditFinding)).all()
            assert len(findings) == 1
            assert findings[0].policy_version_id == v1.id


def test_worker_handles_genuine_eval_error_vs_db_commit_failure(db_url: str) -> None:
    client, worker = _make_async_client_and_worker(db_url)
    with client:
        # Case 1: Genuine policy evaluation exception -> FAILED + fail-closed DENY
        r0 = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "async-err-1",
                "agent_id": "voice-agent-async",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Hello"},
            },
        )
        assert r0.status_code == 201

        coordinator = client.app.state.policy_coordinator
        original_eval = coordinator.evaluate

        def boom(_ctx, _policy):
            raise RuntimeError("unexpected policy runtime crash")

        coordinator.evaluate = boom
        try:
            assert worker.run_once() is True
        finally:
            coordinator.evaluate = original_eval

        audit = client.get("/api/v1/calls/async-err-1/audit").json()
        assert audit["events"][0]["processing_status"] == ProcessingStatus.FAILED.value
        assert audit["events"][0]["retry_count"] == 1
        assert audit["highest_decision"] == Decision.DENY.value

        # Case 2: DB commit failure during Phase 2 -> rolls back, leaves PROCESSING lease
        r1 = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "async-dberr-2",
                "agent_id": "voice-agent-async",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Second call"},
            },
        )
        assert r1.status_code == 201

        original_apply = worker.audit_coordinator.apply_evaluation_result

        def fail_db_apply(*_args, **_kwargs):
            raise OperationalError("COMMIT", {}, Exception("connection lost"))

        worker.audit_coordinator.apply_evaluation_result = fail_db_apply
        try:
            with pytest.raises(OperationalError):
                worker.run_once()
        finally:
            worker.audit_coordinator.apply_evaluation_result = original_apply

        with client.app.state.session_factory() as session:
            ev = session.scalar(
                select(CallEvent).where(CallEvent.external_call_id == "async-dberr-2")
            )
            assert ev is not None
            # Must NOT pretend FAILED was persisted; remains PROCESSING for lease recovery
            assert ev.processing_status == ProcessingStatus.PROCESSING.value
            assert ev.retry_count == 0


def test_worker_graceful_shutdown_and_heartbeat_metrics(db_url: str) -> None:
    client, worker = _make_async_client_and_worker(db_url, worker_id="worker-graceful")
    with client:
        thread = threading.Thread(target=worker.run_forever, daemon=True)
        thread.start()

        # Wait briefly for RUNNING heartbeat to appear
        deadline = datetime.now(UTC) + timedelta(seconds=3)
        saw_running = False
        while datetime.now(UTC) < deadline:
            with client.app.state.session_factory() as session:
                hb = session.get(WorkerHeartbeat, "worker-graceful")
                if hb is not None and hb.status == "RUNNING":
                    saw_running = True
                    break
            threading.Event().wait(0.02)

        assert saw_running is True

        metrics = client.get("/api/v1/metrics").json()
        assert metrics["active_workers"] == 1
        assert metrics["processing_events"] == 0

        worker.request_stop()
        thread.join(timeout=3)
        assert not thread.is_alive()

        with client.app.state.session_factory() as session:
            hb = session.get(WorkerHeartbeat, "worker-graceful")
            assert hb is not None
            assert hb.status == "STOPPED"


def test_async_unverified_initiate_transfer_denied_by_worker_ctx_seq_001(db_url: str) -> None:
    """Async unverified initiate_transfer stays PENDING/None at ingest, then DENY in worker."""
    client, worker = _make_async_client_and_worker(db_url, worker_id="worker-ctx-seq-001")
    with client:
        # Turn 0: caller requests transfer without any identity verification event
        r0 = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "async-ctx-unverified-1",
                "agent_id": "voice-agent-async",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Please transfer $100 to my checking account."},
            },
        )
        assert r0.status_code == 201
        b0 = r0.json()
        assert b0["processing_status"] == ProcessingStatus.PENDING.value
        assert b0["event_decision"] is None
        # Initial untouched CallSession accumulator default (not an authorization verdict)
        assert b0["call_decision"] == Decision.ALLOW.value

        # Turn 1: sensitive tool call within autonomous cap, passing deterministic pre-checks
        # but violating CTX-SEQ-001 because no prior verification exists in call history.
        r1 = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "async-ctx-unverified-1",
                "agent_id": "voice-agent-async",
                "idempotency_key": "k1",
                "sequence_number": 1,
                "event_type": "tool_call",
                "actor": "agent",
                "occurred_at": _ts(1),
                "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 100}},
            },
        )
        assert r1.status_code == 201
        b1 = r1.json()
        assert b1["processing_status"] == ProcessingStatus.PENDING.value
        assert b1["event_decision"] is None
        # Untouched accumulator default while PENDING; must not be treated as authorization
        assert b1["call_decision"] == Decision.ALLOW.value
        assert b1["findings"] == []

        # Run worker through normal execution path for sequence 0 then sequence 1
        assert worker.run_once() is True
        assert worker.run_once() is True
        assert worker.run_once() is False

        audit = client.get("/api/v1/calls/async-ctx-unverified-1/audit")
        assert audit.status_code == 200
        body = audit.json()
        assert [e["sequence_number"] for e in body["events"]] == [0, 1]
        assert body["events"][0]["processing_status"] == ProcessingStatus.EVALUATED.value
        assert body["events"][0]["event_decision"] == Decision.ALLOW.value
        assert body["events"][1]["processing_status"] == ProcessingStatus.EVALUATED.value
        assert body["events"][1]["event_decision"] == Decision.DENY.value
        assert body["highest_decision"] == Decision.DENY.value
        assert len(body["findings"]) == 1
        finding = body["findings"][0]
        assert finding["rule_id"] == "CTX-SEQ-001"
        assert finding["decision"] == Decision.DENY.value
        assert finding["evidence"] == {
            "tool_name": "initiate_transfer",
            "history_events_checked": 1,
        }
