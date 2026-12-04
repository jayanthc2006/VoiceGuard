"""Unit tests for QueueClaimer selection, per-claim fencing, ABA prevention, and lease recovery."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from voiceguard.config import Settings
from voiceguard.db.models import CallEvent, CallSession
from voiceguard.db.session import build_engine, build_session_factory
from voiceguard.domain import Actor, Decision, EventType, ProcessingStatus
from voiceguard.policy import compute_canonical_sha256
from voiceguard.services.auditing import next_expected_sequence
from voiceguard.worker.claimer import QueueClaimer, StaleClaimError


def _seed_call_event(
    session_factory,
    *,
    external_call_id: str,
    sequence_number: int,
    status: ProcessingStatus = ProcessingStatus.PENDING,
    lease_expires_at: datetime | None = None,
    claimed_by: str | None = None,
    claim_generation: int = 0,
) -> tuple[CallSession, CallEvent]:
    now = datetime.now(UTC)
    payload = {"text": f"Turn {sequence_number}"}
    with session_factory() as session:
        call_session = session.scalar(
            select(CallSession).where(CallSession.external_call_id == external_call_id)
        )
        if call_session is None:
            call_session = CallSession(
                external_call_id=external_call_id,
                agent_id="agent-unit",
                highest_decision=Decision.ALLOW.value,
                started_at=now,
            )
            session.add(call_session)
            session.flush()

        ev = CallEvent(
            call_session_id=call_session.id,
            external_call_id=external_call_id,
            idempotency_key=f"k-{sequence_number}",
            sequence_number=sequence_number,
            event_type=EventType.USER_UTTERANCE.value,
            actor=Actor.USER.value,
            payload_json=payload,
            payload_sha256=compute_canonical_sha256(payload),
            occurred_at=now,
            processing_status=status.value,
            claimed_by=claimed_by,
            lease_expires_at=lease_expires_at,
            claim_generation=claim_generation,
        )
        session.add(ev)
        session.commit()
        session.refresh(call_session)
        session.refresh(ev)
        return call_session, ev


def test_claim_next_skips_gapped_call_and_claims_contiguous_event(db_url: str) -> None:
    engine = build_engine(Settings(env="test", database_url=db_url))
    session_factory = build_session_factory(engine)
    try:
        # Call A is blocked on missing sequence 0 (only seq 1 stored)
        _seed_call_event(session_factory, external_call_id="call-gapped", sequence_number=1)
        # Call B has ready sequence 0
        _, ready_ev = _seed_call_event(
            session_factory, external_call_id="call-ready", sequence_number=0
        )

        claimer = QueueClaimer(session_factory, lease_seconds=30)
        claimed = claimer.claim_next("worker-1")
        assert claimed is not None
        assert claimed.event_id == ready_ev.id
        assert claimed.external_call_id == "call-ready"
        assert claimed.sequence_number == 0
        assert claimed.worker_id == "worker-1"
        assert claimed.claim_generation == 1
        assert claimed.claim_token is not None

        with session_factory() as session:
            row = session.get(CallEvent, ready_ev.id)
            assert row is not None
            assert row.processing_status == ProcessingStatus.PROCESSING.value
            assert row.claimed_by == "worker-1"
            assert row.claim_token == claimed.claim_token
            assert row.claim_generation == 1
            assert row.lease_expires_at is not None

        # No further eligible event should be claimed while call-gapped is still missing seq 0
        assert claimer.claim_next("worker-1") is None
    finally:
        engine.dispose()


def test_same_worker_aba_prevented_by_claim_token_and_generation(db_url: str) -> None:
    """If the same worker re-claims an event after lease expiry, the old attempt is fenced out."""
    engine = build_engine(Settings(env="test", database_url=db_url))
    session_factory = build_session_factory(engine)
    try:
        _, ev = _seed_call_event(session_factory, external_call_id="call-aba", sequence_number=0)
        claimer = QueueClaimer(session_factory, lease_seconds=30)

        attempt_1 = claimer.claim_next("worker-same")
        assert attempt_1 is not None
        assert attempt_1.claim_generation == 1

        # Simulate lease expiration while Attempt 1 is stalled
        with session_factory() as session:
            row = session.get(CallEvent, ev.id)
            assert row is not None
            row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
            session.commit()

        recovered = claimer.recover_stale_leases()
        assert recovered == 1

        # Same worker claims Attempt 2
        attempt_2 = claimer.claim_next("worker-same")
        assert attempt_2 is not None
        assert attempt_2.worker_id == "worker-same"
        assert attempt_2.claim_generation == 2
        assert attempt_2.claim_token != attempt_1.claim_token

        with session_factory() as session:
            current_row = session.get(CallEvent, ev.id)
            # Attempt 1 MUST fail fencing even though claimed_by == "worker-same"
            with pytest.raises(StaleClaimError):
                QueueClaimer.assert_claim_active(current_row, attempt_1)

            # Attempt 2 passes fencing
            active = QueueClaimer.assert_claim_active(current_row, attempt_2)
            assert active.id == ev.id
            assert active.retry_count == 0  # Stale-lease recovery did not consume retries
    finally:
        engine.dispose()


def test_recover_stale_leases_only_resets_expired_processing_rows(db_url: str) -> None:
    engine = build_engine(Settings(env="test", database_url=db_url))
    session_factory = build_session_factory(engine)
    try:
        _, expired_ev = _seed_call_event(
            session_factory, external_call_id="call-exp", sequence_number=0
        )
        _, active_ev = _seed_call_event(
            session_factory, external_call_id="call-live", sequence_number=0
        )
        claimer = QueueClaimer(session_factory, lease_seconds=60)

        c1 = claimer.claim_next("worker-a")
        c2 = claimer.claim_next("worker-a")
        assert c1 is not None and c2 is not None

        with session_factory() as session:
            row = session.get(CallEvent, expired_ev.id)
            assert row is not None
            row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=10)
            session.commit()

        recovered = claimer.recover_stale_leases()
        assert recovered == 1

        with session_factory() as session:
            r_exp = session.get(CallEvent, expired_ev.id)
            r_live = session.get(CallEvent, active_ev.id)
            assert r_exp is not None and r_live is not None
            assert r_exp.processing_status == ProcessingStatus.PENDING.value
            assert r_exp.claimed_by is None
            assert r_exp.claim_token is None
            assert r_exp.claim_generation == 1
            assert r_live.processing_status == ProcessingStatus.PROCESSING.value
            assert r_live.claimed_by == "worker-a"
    finally:
        engine.dispose()


def test_claim_next_automatically_claims_legacy_failed_row_with_null_failure_kind(
    db_url: str,
) -> None:
    """Pre-M2.2 FAILED rows (failure_kind=None, next_retry_at=None) are automatically retryable."""
    engine = build_engine(Settings(env="test", database_url=db_url))
    session_factory = build_session_factory(engine)
    try:
        _, legacy_ev = _seed_call_event(
            session_factory,
            external_call_id="call-legacy-failed",
            sequence_number=0,
            status=ProcessingStatus.FAILED,
        )
        _, perm_ev = _seed_call_event(
            session_factory,
            external_call_id="call-perm-failed",
            sequence_number=0,
            status=ProcessingStatus.FAILED,
        )
        with session_factory() as session:
            row_legacy = session.get(CallEvent, legacy_ev.id)
            row_perm = session.get(CallEvent, perm_ev.id)
            assert row_legacy is not None and row_perm is not None
            row_legacy.retry_count = 1
            row_legacy.failure_kind = None
            row_legacy.next_retry_at = None

            row_perm.retry_count = 1
            row_perm.failure_kind = "PERMANENT"
            row_perm.next_retry_at = None
            session.commit()

        claimer = QueueClaimer(session_factory, lease_seconds=30, max_event_retries=3)
        claimed = claimer.claim_next("worker-legacy")
        assert claimed is not None
        assert claimed.event_id == legacy_ev.id
        assert claimed.external_call_id == "call-legacy-failed"
        assert claimed.claim_generation == 1

        # PERMANENT row remains excluded from automatic claiming
        assert claimer.claim_next("worker-legacy") is None
    finally:
        engine.dispose()


def test_sqlite_partial_unique_index_blocks_two_processing_events_per_call(db_url: str) -> None:
    """Partial unique index uq_call_events_one_processing_per_session is enforced on SQLite."""
    engine = build_engine(Settings(env="test", database_url=db_url))
    session_factory = build_session_factory(engine)
    try:
        _seed_call_event(
            session_factory,
            external_call_id="call-one-proc",
            sequence_number=0,
            status=ProcessingStatus.PROCESSING,
        )
        with pytest.raises(IntegrityError):
            _seed_call_event(
                session_factory,
                external_call_id="call-one-proc",
                sequence_number=1,
                status=ProcessingStatus.PROCESSING,
            )
    finally:
        engine.dispose()


def test_contiguous_prefix_blocks_later_events_when_seq_zero_pending(db_url: str) -> None:
    """Non-contiguous legacy state (seq 0 PENDING, seq 1 EVALUATED) must claim seq 0, not 2."""
    engine = build_engine(Settings(env="test", database_url=db_url))
    session_factory = build_session_factory(engine)
    try:
        call_session, ev0 = _seed_call_event(
            session_factory,
            external_call_id="call-legacy-prefix",
            sequence_number=0,
            status=ProcessingStatus.PENDING,
        )
        _seed_call_event(
            session_factory,
            external_call_id="call-legacy-prefix",
            sequence_number=1,
            status=ProcessingStatus.EVALUATED,
        )
        _seed_call_event(
            session_factory,
            external_call_id="call-legacy-prefix",
            sequence_number=2,
            status=ProcessingStatus.PENDING,
        )

        with session_factory() as session:
            assert next_expected_sequence(session, call_session.id) == 0

        claimer = QueueClaimer(session_factory, lease_seconds=30)
        claimed = claimer.claim_next("worker-prefix")
        assert claimed is not None
        assert claimed.event_id == ev0.id
        assert claimed.sequence_number == 0
    finally:
        engine.dispose()
