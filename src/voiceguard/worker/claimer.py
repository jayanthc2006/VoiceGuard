"""Durable PostgreSQL queue claiming, per-claim fencing, and atomic stale-lease recovery."""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from voiceguard.db.models import CallEvent, CallSession
from voiceguard.db.session import db_now_utc
from voiceguard.domain import ProcessingStatus
from voiceguard.services.auditing import next_expected_sequence
from voiceguard.services.ingestion import _CallLockPool

logger = logging.getLogger(__name__)


class StaleClaimError(Exception):
    """Raised when a worker attempts to commit against a superseded or expired claim."""


@dataclass(frozen=True)
class ClaimedEvent:
    """Immutable per-claim lease handle with unique fencing token and monotonic generation."""

    event_id: uuid.UUID
    call_session_id: uuid.UUID
    external_call_id: str
    sequence_number: int
    worker_id: str
    claim_token: uuid.UUID
    claim_generation: int
    claimed_at: datetime
    lease_expires_at: datetime


class QueueClaimer:
    """Claims contiguous PENDING call events with leases and recovers expired leases.

    Lock ordering invariant (identical across ingest, claim, completion, and recovery):
        1. Process-local `_CallLockPool` (if provided)
        2. `CallSession` row lock (`SELECT ... FOR UPDATE` on PostgreSQL)
        3. `CallEvent` / child mutations in ascending `sequence_number` order

    M2.1 supports a single active worker instance. Multi-worker `FOR UPDATE SKIP LOCKED`
    hardening is intentionally deferred to M2.3 behind this interface.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        lease_seconds: int = 30,
        call_locks: _CallLockPool | None = None,
        candidate_scan_limit: int = 50,
    ) -> None:
        self.session_factory = session_factory
        self.lease_seconds = lease_seconds
        self.call_locks = call_locks
        self.candidate_scan_limit = candidate_scan_limit

    @staticmethod
    def assert_claim_active(event: CallEvent | None, claim: ClaimedEvent) -> CallEvent:
        """Verify all four per-claim fencing conditions before committing Phase 2."""
        if (
            event is None
            or event.processing_status != ProcessingStatus.PROCESSING.value
            or event.claimed_by != claim.worker_id
            or event.claim_token != claim.claim_token
            or event.claim_generation != claim.claim_generation
        ):
            raise StaleClaimError(
                f"Stale claim for event {claim.event_id} "
                f"(worker={claim.worker_id}, gen={claim.claim_generation}, "
                f"token={claim.claim_token})"
            )
        return event

    def claim_next(self, worker_id: str) -> ClaimedEvent | None:
        """Claim the next contiguous PENDING event across eligible call sessions."""
        candidates = self._list_candidate_sessions()
        for call_session_id, external_call_id in candidates:
            claimed = self._try_claim_for_session(
                call_session_id=call_session_id,
                external_call_id=external_call_id,
                worker_id=worker_id,
            )
            if claimed is not None:
                return claimed
        return None

    def _list_candidate_sessions(self) -> list[tuple[uuid.UUID, str]]:
        """Return candidate calls with PENDING events and no active PROCESSING event."""
        with self.session_factory() as session:
            active_processing_subq = (
                select(CallEvent.call_session_id)
                .where(CallEvent.processing_status == ProcessingStatus.PROCESSING.value)
                .distinct()
            )
            rows = session.execute(
                select(
                    CallEvent.call_session_id,
                    CallEvent.external_call_id,
                    func.min(CallEvent.created_at).label("oldest_pending"),
                )
                .where(
                    CallEvent.processing_status == ProcessingStatus.PENDING.value,
                    CallEvent.call_session_id.notin_(active_processing_subq),
                )
                .group_by(CallEvent.call_session_id, CallEvent.external_call_id)
                .order_by(func.min(CallEvent.created_at).asc())
                .limit(self.candidate_scan_limit)
            ).all()
            return [(row[0], row[1]) for row in rows]

    def _try_claim_for_session(
        self,
        *,
        call_session_id: uuid.UUID,
        external_call_id: str,
        worker_id: str,
    ) -> ClaimedEvent | None:
        """Acquire CallSession lock, verify contiguity, and transition PENDING -> PROCESSING."""
        if self.call_locks is not None:
            with self.call_locks.acquire(external_call_id):
                return self._claim_locked_session(call_session_id, worker_id)
        return self._claim_locked_session(call_session_id, worker_id)

    def _claim_locked_session(
        self,
        call_session_id: uuid.UUID,
        worker_id: str,
    ) -> ClaimedEvent | None:
        with self.session_factory() as session:
            use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
            stmt = select(CallSession).where(CallSession.id == call_session_id)
            if use_for_update:
                stmt = stmt.with_for_update()

            call_session = session.scalar(stmt)
            if call_session is None:
                return None

            # Obtain DB server time AFTER acquiring the CallSession row lock.
            now = db_now_utc(session)

            active_processing = session.scalar(
                select(CallEvent.id)
                .where(
                    CallEvent.call_session_id == call_session.id,
                    CallEvent.processing_status == ProcessingStatus.PROCESSING.value,
                )
                .limit(1)
            )
            if active_processing is not None:
                session.rollback()
                return None

            expected_next = next_expected_sequence(session, call_session.id)
            event = session.scalar(
                select(CallEvent).where(
                    CallEvent.call_session_id == call_session.id,
                    CallEvent.processing_status == ProcessingStatus.PENDING.value,
                    CallEvent.sequence_number == expected_next,
                )
            )
            if event is None:
                # Call is blocked behind a missing sequence gap; skip without spin-locking.
                session.rollback()
                return None

            token = uuid.uuid4()
            generation = event.claim_generation + 1
            lease_expires = now + timedelta(seconds=self.lease_seconds)

            event.processing_status = ProcessingStatus.PROCESSING.value
            event.claimed_by = worker_id
            event.claimed_at = now
            event.lease_expires_at = lease_expires
            event.claim_token = token
            event.claim_generation = generation

            session.commit()
            return ClaimedEvent(
                event_id=event.id,
                call_session_id=call_session.id,
                external_call_id=call_session.external_call_id,
                sequence_number=event.sequence_number,
                worker_id=worker_id,
                claim_token=token,
                claim_generation=generation,
                claimed_at=now,
                lease_expires_at=lease_expires,
            )

    def recover_stale_leases(self) -> int:
        """Atomically reset expired PROCESSING leases back to PENDING per call session.

        Leaves `claim_generation` and `retry_count` untouched so fencing remains
        monotonic and crash recovery does not consume evaluation retries.
        """
        with self.session_factory() as session:
            now = db_now_utc(session)
            rows = session.execute(
                select(CallEvent.call_session_id, CallEvent.external_call_id)
                .where(
                    CallEvent.processing_status == ProcessingStatus.PROCESSING.value,
                    CallEvent.lease_expires_at.is_not(None),
                    CallEvent.lease_expires_at < now,
                )
                .distinct()
                .order_by(CallEvent.call_session_id.asc())
            ).all()
            expired_sessions = [(row[0], row[1]) for row in rows]

        recovered = 0
        for call_session_id, external_call_id in expired_sessions:
            if self.call_locks is not None:
                with self.call_locks.acquire(external_call_id):
                    recovered += self._recover_for_session(call_session_id)
            else:
                recovered += self._recover_for_session(call_session_id)

        if recovered > 0:
            logger.warning("Recovered %d expired PROCESSING lease(s) back to PENDING", recovered)
        return recovered

    def _recover_for_session(self, call_session_id: uuid.UUID) -> int:
        with self.session_factory() as session:
            use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
            stmt = select(CallSession).where(CallSession.id == call_session_id)
            if use_for_update:
                stmt = stmt.with_for_update()

            call_session = session.scalar(stmt)
            if call_session is None:
                return 0

            # Obtain DB server time AFTER acquiring the CallSession row lock.
            now = db_now_utc(session)

            expired_events = session.scalars(
                select(CallEvent)
                .where(
                    CallEvent.call_session_id == call_session.id,
                    CallEvent.processing_status == ProcessingStatus.PROCESSING.value,
                    CallEvent.lease_expires_at.is_not(None),
                    CallEvent.lease_expires_at < now,
                )
                .order_by(CallEvent.sequence_number.asc())
            ).all()
            if not expired_events:
                session.rollback()
                return 0

            for ev in expired_events:
                ev.processing_status = ProcessingStatus.PENDING.value
                ev.claimed_by = None
                ev.claimed_at = None
                ev.lease_expires_at = None
                ev.claim_token = None

            session.commit()
            return len(expired_events)
