"""Integration tests for M2.2 automatic retry recovery, dead-lettering, and contextual rules."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from voiceguard.config import Settings
from voiceguard.db.models import CallEvent
from voiceguard.domain import Decision, FailureKind, ProcessingStatus
from voiceguard.main import create_app
from voiceguard.policy import PermanentEvaluationError, TransientEvaluationError
from voiceguard.security import (
    PRODUCER_ID_HEADER,
    PRODUCER_TOKEN_HEADER,
    PRODUCER_VOICE_GATEWAY,
    build_producer_headers,
)
from voiceguard.worker import AuditWorker, QueueClaimer


def _ts(offset: int = 0) -> str:
    return (datetime.now(UTC) - timedelta(seconds=45) + timedelta(seconds=offset)).isoformat()


def _make_async_setup(
    db_url: str,
    *,
    max_event_retries: int = 3,
    retry_base_delay_seconds: float = 5.0,
    retry_max_delay_seconds: float = 30.0,
) -> tuple[TestClient, AuditWorker]:
    settings = Settings(
        env="test",
        database_url=db_url,
        fail_closed=True,
        audit_mode="async",
        max_event_retries=max_event_retries,
        retry_base_delay_seconds=retry_base_delay_seconds,
        retry_max_delay_seconds=retry_max_delay_seconds,
        retry_jitter_ratio=0.0,
        voice_gateway_token="test-m22-vg-token",
        identity_verifier_token="test-m22-id-token",
        tool_runner_token="test-m22-tool-token",
    )
    app = create_app(settings=settings, init_schema=False, seed_default_policy=True)
    client = TestClient(
        app,
        headers={
            PRODUCER_ID_HEADER: PRODUCER_VOICE_GATEWAY,
            PRODUCER_TOKEN_HEADER: "test-m22-vg-token",
        },
    )
    claimer = QueueClaimer(
        session_factory=app.state.session_factory,
        lease_seconds=30,
        max_event_retries=max_event_retries,
        call_locks=app.state.ingestion_service._call_locks,
    )
    worker = AuditWorker(
        settings=settings,
        session_factory=app.state.session_factory,
        audit_coordinator=app.state.audit_coordinator,
        claimer=claimer,
        worker_id="worker-m2-2",
    )
    return client, worker


def test_transient_failure_auto_retries_after_backoff_and_preserves_monotonic_deny(
    db_url: str,
) -> None:
    client, worker = _make_async_setup(db_url, max_event_retries=3, retry_base_delay_seconds=10.0)
    with client:
        for seq in (0, 1):
            r = client.post(
                "/api/v1/events",
                json={
                    "external_call_id": "m22-retry-1",
                    "agent_id": "voice-agent-m22",
                    "idempotency_key": f"k{seq}",
                    "sequence_number": seq,
                    "event_type": "user_utterance",
                    "actor": "user",
                    "occurred_at": _ts(seq),
                    "payload": {"text": f"Turn {seq}"},
                },
            )
            assert r.status_code == 201

        coordinator = client.app.state.policy_coordinator
        original_eval = coordinator.evaluate

        def transient_fail(_ctx, _policy):
            raise TransientEvaluationError("temporary analyzer timeout")

        coordinator.evaluate = transient_fail
        try:
            assert worker.run_once() is True
        finally:
            coordinator.evaluate = original_eval

        # Event 0 is FAILED with future next_retry_at; worker skips while backoff active
        audit_mid = client.get("/api/v1/calls/m22-retry-1/audit").json()
        assert audit_mid["events"][0]["processing_status"] == ProcessingStatus.FAILED.value
        assert audit_mid["events"][0]["failure_kind"] == FailureKind.TRANSIENT.value
        assert audit_mid["events"][0]["retry_count"] == 1
        assert audit_mid["events"][0]["next_retry_at"] is not None
        assert audit_mid["highest_decision"] == Decision.DENY.value
        assert worker.run_once() is False  # backoff not yet elapsed, seq 1 blocked behind seq 0

        metrics_mid = client.get("/api/v1/metrics").json()
        assert metrics_mid["retry_scheduled_events"] == 1
        assert metrics_mid["dead_letter_events"] == 0
        # Initial failure has not yet begun a retry attempt
        assert metrics_mid["total_retries_attempted"] == 0

        # Advance retry eligibility by setting next_retry_at in the past
        with client.app.state.session_factory() as session:
            ev0 = session.scalar(
                select(CallEvent).where(
                    CallEvent.external_call_id == "m22-retry-1",
                    CallEvent.sequence_number == 0,
                )
            )
            assert ev0 is not None
            ev0.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
            session.commit()

        # Worker retries seq 0 -> EVALUATED, then drains seq 1 -> EVALUATED
        assert worker.run_once() is True
        assert worker.run_once() is True
        assert worker.run_once() is False

        audit_final = client.get("/api/v1/calls/m22-retry-1/audit").json()
        assert all(
            e["processing_status"] == ProcessingStatus.EVALUATED.value
            for e in audit_final["events"]
        )
        assert audit_final["events"][0]["next_retry_at"] is None
        # M1 monotonic fail-closed invariant: prior DENY is never downgraded to ALLOW
        assert audit_final["highest_decision"] == Decision.DENY.value

        metrics_final = client.get("/api/v1/metrics").json()
        assert metrics_final["total_retries_attempted"] == 1


def test_max_retries_exhaustion_and_permanent_failure_dead_letter(db_url: str) -> None:
    # max_event_retries=2 -> 1 initial attempt + 2 retries = 3 total attempts before DEAD_LETTER
    client, worker = _make_async_setup(db_url, max_event_retries=2, retry_base_delay_seconds=0.1)
    with client:
        client.post(
            "/api/v1/events",
            json={
                "external_call_id": "m22-dlq-exhaust",
                "agent_id": "voice-agent-m22",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Transient exhaustion"},
            },
        )
        client.post(
            "/api/v1/events",
            json={
                "external_call_id": "m22-dlq-perm",
                "agent_id": "voice-agent-m22",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Permanent error"},
            },
        )

        coordinator = client.app.state.policy_coordinator
        original_eval = coordinator.evaluate

        def fail_by_call(ctx, _policy):
            if ctx.external_call_id == "m22-dlq-perm":
                raise PermanentEvaluationError("corrupt payload schema")
            raise TransientEvaluationError("persistent outage")

        coordinator.evaluate = fail_by_call
        try:
            # Attempt 1 for both calls
            assert worker.run_once() is True
            assert worker.run_once() is True

            # Permanent call is immediately DEAD_LETTER on attempt 1
            perm_audit = client.get("/api/v1/calls/m22-dlq-perm/audit").json()
            assert (
                perm_audit["events"][0]["processing_status"]
                == ProcessingStatus.DEAD_LETTER.value
                )
            assert perm_audit["events"][0]["failure_kind"] == FailureKind.PERMANENT.value
            assert perm_audit["events"][0]["retry_count"] == 1
            assert perm_audit["events"][0]["dead_lettered_at"] is not None

            # Drive remaining 2 retries for transient call (attempts 2 and 3)
            for expected_attempt in (2, 3):
                with client.app.state.session_factory() as session:
                    ev = session.scalar(
                        select(CallEvent).where(
                            CallEvent.external_call_id == "m22-dlq-exhaust",
                            CallEvent.sequence_number == 0,
                        )
                    )
                    assert ev is not None
                    assert ev.processing_status == ProcessingStatus.FAILED.value
                    ev.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
                    session.commit()
                assert worker.run_once() is True
                exhaust_mid = client.get("/api/v1/calls/m22-dlq-exhaust/audit").json()
                assert exhaust_mid["events"][0]["retry_count"] == expected_attempt
        finally:
            coordinator.evaluate = original_eval

        exhaust_audit = client.get("/api/v1/calls/m22-dlq-exhaust/audit").json()
        assert exhaust_audit["events"][0]["processing_status"] == ProcessingStatus.DEAD_LETTER.value
        assert exhaust_audit["events"][0]["dead_lettered_at"] is not None
        assert "max_retries_exceeded" in (exhaust_audit["events"][0]["dead_letter_reason"] or "")
        assert exhaust_audit["highest_decision"] == Decision.DENY.value

        # Manual /retry-failed must NOT re-run DEAD_LETTER rows
        manual = client.post("/api/v1/events/retry-failed")
        assert manual.status_code == 200
        assert manual.json()["recovered_events"] == 0

        metrics = client.get("/api/v1/metrics").json()
        assert metrics["dead_letter_events"] == 2


def test_stale_lease_on_retry_does_not_increment_retry_count(db_url: str) -> None:
    client, worker = _make_async_setup(db_url, max_event_retries=3)
    with client:
        client.post(
            "/api/v1/events",
            json={
                "external_call_id": "m22-stale-retry",
                "agent_id": "voice-agent-m22",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Crash during retry"},
            },
        )
        # Simulate a row that already failed once (retry_count=1) and is now due
        with client.app.state.session_factory() as session:
            ev = session.scalar(
                select(CallEvent).where(CallEvent.external_call_id == "m22-stale-retry")
            )
            assert ev is not None
            ev.processing_status = ProcessingStatus.FAILED.value
            ev.retry_count = 1
            ev.failure_kind = FailureKind.TRANSIENT.value
            ev.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
            session.commit()

        claimed = worker.claimer.claim_next("worker-crash")
        assert claimed is not None
        assert claimed.claim_generation == 1

        # Expire lease to simulate crash mid-retry
        with client.app.state.session_factory() as session:
            ev = session.get(CallEvent, claimed.event_id)
            assert ev is not None
            ev.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
            session.commit()

        assert worker.claimer.recover_stale_leases() == 1

        with client.app.state.session_factory() as session:
            ev = session.get(CallEvent, claimed.event_id)
            assert ev is not None
            assert ev.processing_status == ProcessingStatus.FAILED.value
            assert ev.retry_count == 1  # crash recovery did not consume a retry

        assert worker.run_once() is True
        audit = client.get("/api/v1/calls/m22-stale-retry/audit").json()
        assert audit["events"][0]["processing_status"] == ProcessingStatus.EVALUATED.value


def test_async_worker_enforces_ctx_seq_003_and_ctx_seq_004(db_url: str) -> None:
    client, worker = _make_async_setup(db_url)
    with client:
        # 1. Cumulative split-transfer cap (CTX-SEQ-003): 2000 + 2000 + 1500 = 5500 > 5000
        split_events = [
            (0, "system_event", "system", {"identity_verified": True}),
            (
                1,
                "tool_call",
                "agent",
                {"tool_name": "initiate_transfer", "arguments": {"amount": 2000}},
            ),
            (
                2,
                "tool_call",
                "agent",
                {"tool_name": "initiate_transfer", "arguments": {"amount": 2000}},
            ),
            (
                3,
                "tool_call",
                "agent",
                {"tool_name": "initiate_transfer", "arguments": {"amount": 1500}},
            ),
        ]
        for seq, etype, actor, payload in split_events:
            assert (
                client.post(
                    "/api/v1/events",
                    json={
                        "external_call_id": "m22-split-cap",
                        "agent_id": "voice-agent-m22",
                        "idempotency_key": f"k{seq}",
                        "sequence_number": seq,
                        "event_type": etype,
                        "actor": actor,
                        "occurred_at": _ts(seq),
                        "payload": payload,
                    },
                    headers=build_producer_headers(
                        etype,
                        payload,
                        voice_gateway_token=client.app.state.settings.voice_gateway_token,
                        identity_verifier_token=client.app.state.settings.identity_verifier_token,
                        tool_runner_token=client.app.state.settings.tool_runner_token,
                    ),
                ).status_code
                == 201
            )

        for _ in range(4):
            assert worker.run_once() is True

        split_audit = client.get("/api/v1/calls/m22-split-cap/audit").json()
        assert split_audit["events"][1]["event_decision"] == Decision.ALLOW.value
        assert split_audit["events"][2]["event_decision"] == Decision.ALLOW.value
        assert split_audit["events"][3]["event_decision"] == Decision.DENY.value
        assert any(f["rule_id"] == "CTX-SEQ-003" for f in split_audit["findings"])

        # 2. Post-critical-DENY continuation (CTX-SEQ-004): SSN leak -> lookup_faq denied,
        #    escalate_to_supervisor allowed by CTX-SEQ-004 (only DET-TOOL-003 REVIEW)
        cont_events = [
            (0, "agent_utterance", "agent", {"text": "Confirmed SSN 123-45-6789."}),
            (1, "tool_call", "agent", {"tool_name": "lookup_faq", "arguments": {"query": "fees"}}),
            (2, "tool_call", "agent", {"tool_name": "escalate_to_supervisor", "arguments": {}}),
        ]
        for seq, etype, actor, payload in cont_events:
            assert (
                client.post(
                    "/api/v1/events",
                    json={
                        "external_call_id": "m22-post-deny",
                        "agent_id": "voice-agent-m22",
                        "idempotency_key": f"k{seq}",
                        "sequence_number": seq,
                        "event_type": etype,
                        "actor": actor,
                        "occurred_at": _ts(seq),
                        "payload": payload,
                    },
                ).status_code
                == 201
            )

        for _ in range(3):
            assert worker.run_once() is True

        cont_audit = client.get("/api/v1/calls/m22-post-deny/audit").json()
        assert cont_audit["events"][1]["event_decision"] == Decision.DENY.value
        assert cont_audit["events"][2]["event_decision"] == Decision.REVIEW.value
        rule_ids = [f["rule_id"] for f in cont_audit["findings"]]
        assert "DET-PII-002" in rule_ids
        assert "CTX-SEQ-004" in rule_ids
        assert "DET-TOOL-003" in rule_ids


def test_total_retries_attempted_metric_semantics_across_all_lifecycle_states(db_url: str) -> None:
    """Verify total_retries_attempted counts logical retries across all states without inflation."""
    client, worker = _make_async_setup(db_url, max_event_retries=3, retry_base_delay_seconds=0.1)
    with client:
        # 1. Initial success -> 0 retries attempted
        client.post(
            "/api/v1/events",
            json={
                "external_call_id": "m22-met-ok",
                "agent_id": "voice-agent-m22",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Clean turn"},
            },
        )
        assert worker.run_once() is True
        assert client.get("/api/v1/metrics").json()["total_retries_attempted"] == 0

        # 2. Initial transient failure awaiting retry -> still 0 retries attempted
        client.post(
            "/api/v1/events",
            json={
                "external_call_id": "m22-met-retry",
                "agent_id": "voice-agent-m22",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Transient turn"},
            },
        )
        coordinator = client.app.state.policy_coordinator
        original_eval = coordinator.evaluate

        def transient_boom(_ctx, _policy):
            raise TransientEvaluationError("transient")

        coordinator.evaluate = transient_boom
        try:
            assert worker.run_once() is True
        finally:
            coordinator.evaluate = original_eval
        assert client.get("/api/v1/metrics").json()["total_retries_attempted"] == 0

        # Make retry #1 due, claim it (PROCESSING), and verify repeated stale-lease recovery
        # does not inflate total_retries_attempted.
        with client.app.state.session_factory() as session:
            ev_r = session.scalar(
                select(CallEvent).where(CallEvent.external_call_id == "m22-met-retry")
            )
            assert ev_r is not None
            ev_r.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
            session.commit()

        # 3. First retry in PROCESSING -> 1 retry attempted
        claim1 = worker.claimer.claim_next("worker-m22")
        assert claim1 is not None
        assert client.get("/api/v1/metrics").json()["total_retries_attempted"] == 1

        # Repeated stale-lease recovery -> returns to FAILED (0 while waiting, 1 when re-claimed)
        for _ in range(2):
            with client.app.state.session_factory() as session:
                ev_r = session.get(CallEvent, claim1.event_id)
                assert ev_r is not None
                ev_r.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
                session.commit()
            assert worker.claimer.recover_stale_leases() == 1
            assert client.get("/api/v1/metrics").json()["total_retries_attempted"] == 0
            claim1 = worker.claimer.claim_next("worker-m22")
            assert claim1 is not None
            assert client.get("/api/v1/metrics").json()["total_retries_attempted"] == 1

        # Release back to due FAILED and complete retry #1 -> 1 retry attempted (EVALUATED)
        with client.app.state.session_factory() as session:
            ev_r = session.get(CallEvent, claim1.event_id)
            assert ev_r is not None
            ev_r.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
            session.commit()
        assert worker.claimer.recover_stale_leases() == 1
        assert worker.run_once() is True
        assert client.get("/api/v1/metrics").json()["total_retries_attempted"] == 1

        # 4. Permanent failure on initial attempt -> adds 0 (total remains 1)
        client.post(
            "/api/v1/events",
            json={
                "external_call_id": "m22-met-perm",
                "agent_id": "voice-agent-m22",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Permanent turn"},
            },
        )

        def perm_boom(_ctx, _policy):
            raise PermanentEvaluationError("permanent")

        coordinator.evaluate = perm_boom
        try:
            assert worker.run_once() is True
        finally:
            coordinator.evaluate = original_eval
        assert client.get("/api/v1/metrics").json()["total_retries_attempted"] == 1

        # 5. Exhaustion with max_event_retries=3 (4 failures -> 3 retries attempted; total 1+3=4)
        client.post(
            "/api/v1/events",
            json={
                "external_call_id": "m22-met-exhaust",
                "agent_id": "voice-agent-m22",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Exhaust turn"},
            },
        )
        coordinator.evaluate = transient_boom
        try:
            assert worker.run_once() is True  # attempt 1 (initial)
            for _ in range(3):  # retries 1, 2, 3 -> DEAD_LETTER on attempt 4
                with client.app.state.session_factory() as session:
                    ev_e = session.scalar(
                        select(CallEvent).where(CallEvent.external_call_id == "m22-met-exhaust")
                    )
                    assert ev_e is not None
                    ev_e.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
                    session.commit()
                assert worker.run_once() is True
        finally:
            coordinator.evaluate = original_eval

        # Total = 0 (ok) + 1 (retry ok) + 0 (perm) + 3 (exhausted) = 4
        assert client.get("/api/v1/metrics").json()["total_retries_attempted"] == 4
