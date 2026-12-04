"""Durable PostgreSQL queue claiming (SKIP LOCKED), per-claim fencing, and stale-lease recovery."""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.orm import Session, aliased, sessionmaker

from voiceguard.db.models import CallEvent, CallSession
from voiceguard.db.session import db_now_utc
from voiceguard.domain import EventType, FailureKind, ProcessingStatus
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
    """Claims contiguous eligible call events with leases and recovers expired leases.

    Lock ordering invariant (identical across ingest, claim, completion, and recovery):
        1. Process-local `_CallLockPool` (when configured for SQLite / in-process tests)
        2. `CallSession` row lock (`FOR UPDATE OF call_sessions SKIP LOCKED` on PostgreSQL)
        3. `db_now_utc(session)` (`clock_timestamp()` on PostgreSQL) after lock acquisition
        4. `CallEvent` / child mutations in ascending `sequence_number` order

    On PostgreSQL, `claim_next()` executes a single atomic `FOR UPDATE SKIP LOCKED`
    transaction enforcing contiguous-prefix eligibility directly in the candidate
    predicate so multiple workers process distinct calls in parallel without blocking or
    starving behind gapped calls. On SQLite, `claim_next()` uses a deterministic
    fallback path serialized via `_CallLockPool`.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        lease_seconds: int = 30,
        max_event_retries: int = 3,
        call_locks: _CallLockPool | None = None,
        candidate_scan_limit: int = 50,
    ) -> None:
        self.session_factory = session_factory
        self.lease_seconds = lease_seconds
        self.max_event_retries = max_event_retries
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
        """Claim the next contiguous eligible event using PG SKIP LOCKED or SQLite fallback."""
        if self._is_sqlite():
            return self._claim_sqlite_fallback(worker_id)
        return self._claim_postgres_skip_locked(worker_id)

    def _is_sqlite(self) -> bool:
        bind = self.session_factory.kw.get("bind")
        return bind is not None and bind.dialect.name == "sqlite"

    def _eligible_row_filter_for(self, model: Any, now_expr: Any):
        """Return SQLAlchemy predicate for PENDING or retry-due FAILED rows on `model`."""
        retry_due_failed = and_(
            model.processing_status == ProcessingStatus.FAILED.value,
            model.retry_count <= self.max_event_retries,
            or_(
                model.failure_kind.is_(None),
                model.failure_kind != FailureKind.PERMANENT.value,
            ),
            or_(
                model.next_retry_at.is_(None),
                model.next_retry_at <= now_expr,
            ),
        )
        return or_(
            model.processing_status == ProcessingStatus.PENDING.value,
            retry_due_failed,
        )

    def _eligible_row_filter(self, now: datetime):
        """Return SQLAlchemy predicate for PENDING or retry-due FAILED CallEvent rows."""
        return self._eligible_row_filter_for(CallEvent, now)

    def _build_postgres_claim_stmt(
        self,
        *,
        status: ProcessingStatus,
        skipped_session_ids: list[uuid.UUID],
    ):
        """Build an index-ordered PostgreSQL `FOR UPDATE OF call_sessions SKIP LOCKED` claim query.

        Drives from `call_events` (`ix_call_events_status_created` for PENDING or
        `ix_call_events_status_next_retry` for retry-due FAILED) rather than scanning
        `call_sessions`, avoiding O(total_historical_sessions) sequential scans and sorts.

        Contiguous-prefix eligibility uses `sequence_number = 0` or a `LEFT JOIN LATERAL`
        exact-key Index-Only lookup for `(call_session_id, 'EVALUATED', sequence_number - 1)`
        on `ix_call_events_session_status_seq` (equivalent to `COUNT(EVALUATED < seq) == seq`
        under INV-4, and always re-verified by `next_expected_sequence()` under the
        `CallSession FOR UPDATE` lock in `_finalize_claim_on_locked_session()`).
        """
        ev_elig = aliased(CallEvent, name="ev_elig")
        ev_prev = aliased(CallEvent, name="ev_prev")
        ev_proc = aliased(CallEvent, name="ev_proc")

        prev_evaluated_lateral = (
            select(literal(1).label("prev_ok"))
            .where(
                ev_prev.call_session_id == ev_elig.call_session_id,
                ev_prev.processing_status == ProcessingStatus.EVALUATED.value,
                ev_prev.sequence_number == ev_elig.sequence_number - 1,
            )
            .limit(1)
            .lateral("ev_prev_check")
        )
        active_processing_exists = (
            select(literal(1))
            .select_from(ev_proc)
            .where(
                ev_proc.call_session_id == ev_elig.call_session_id,
                ev_proc.processing_status == ProcessingStatus.PROCESSING.value,
            )
            .correlate(ev_elig)
            .exists()
        )

        stmt = (
            select(CallSession)
            .select_from(ev_elig)
            .join(CallSession, CallSession.id == ev_elig.call_session_id)
            .outerjoin(prev_evaluated_lateral, ev_elig.sequence_number > 0)
            .where(
                or_(
                    ev_elig.sequence_number == 0,
                    prev_evaluated_lateral.c.prev_ok.is_not(None),
                ),
                ~active_processing_exists,
            )
        )

        if status == ProcessingStatus.FAILED:
            stmt = stmt.where(
                ev_elig.processing_status == ProcessingStatus.FAILED.value,
                ev_elig.retry_count <= self.max_event_retries,
                or_(
                    ev_elig.failure_kind.is_(None),
                    ev_elig.failure_kind != FailureKind.PERMANENT.value,
                ),
                or_(
                    ev_elig.next_retry_at.is_(None),
                    ev_elig.next_retry_at <= func.clock_timestamp(),
                ),
            ).order_by(ev_elig.processing_status.asc(), ev_elig.next_retry_at.asc())
        else:
            stmt = stmt.where(
                ev_elig.processing_status == ProcessingStatus.PENDING.value,
            ).order_by(ev_elig.processing_status.asc(), ev_elig.created_at.asc())

        if skipped_session_ids:
            stmt = stmt.where(ev_elig.call_session_id.notin_(skipped_session_ids))

        return stmt.limit(1).with_for_update(of=CallSession, skip_locked=True)

    def _claim_postgres_skip_locked(self, worker_id: str) -> ClaimedEvent | None:
        """Atomically select, lock (`FOR UPDATE SKIP LOCKED`), and claim one eligible event."""
        skipped_session_ids: list[uuid.UUID] = []
        max_attempts = 5

        for _ in range(max_attempts):
            with self.session_factory() as session:
                # Probe retry-due FAILED first (near-zero cost when empty; prevents retry
                # starvation behind continuous PENDING arrivals), then PENDING in FIFO order.
                call_session = session.scalar(
                    self._build_postgres_claim_stmt(
                        status=ProcessingStatus.FAILED,
                        skipped_session_ids=skipped_session_ids,
                    )
                )
                if call_session is None:
                    call_session = session.scalar(
                        self._build_postgres_claim_stmt(
                            status=ProcessingStatus.PENDING,
                            skipped_session_ids=skipped_session_ids,
                        )
                    )
                if call_session is None:
                    session.rollback()
                    return None

                claimed = self._finalize_claim_on_locked_session(session, call_session, worker_id)
                if claimed is not None:
                    return claimed

                skipped_session_ids.append(call_session.id)
                session.rollback()

        return None

    def _claim_sqlite_fallback(self, worker_id: str) -> ClaimedEvent | None:
        """Deterministic SQLite fallback claiming using contiguous-prefix filtering."""
        candidates = self._list_sqlite_candidate_sessions()
        for call_session_id, external_call_id in candidates:
            if self.call_locks is not None:
                with self.call_locks.acquire(external_call_id):
                    claimed = self._claim_locked_session_sqlite(call_session_id, worker_id)
            else:
                claimed = self._claim_locked_session_sqlite(call_session_id, worker_id)
            if claimed is not None:
                return claimed
        return None

    def _list_sqlite_candidate_sessions(self) -> list[tuple[uuid.UUID, str]]:
        """Return SQLite candidate sessions with contiguous eligible events and no PROCESSING."""
        ev_elig = aliased(CallEvent)
        ev_eval = aliased(CallEvent)
        ev_proc = aliased(CallEvent)

        with self.session_factory() as session:
            now = db_now_utc(session)
            evaluated_prefix_count = (
                select(func.count(ev_eval.id))
                .where(
                    ev_eval.call_session_id == CallSession.id,
                    ev_eval.processing_status == ProcessingStatus.EVALUATED.value,
                    ev_eval.sequence_number < ev_elig.sequence_number,
                )
                .correlate(CallSession, ev_elig)
                .scalar_subquery()
            )
            eligible_event_exists = (
                select(literal(1))
                .select_from(ev_elig)
                .where(
                    ev_elig.call_session_id == CallSession.id,
                    self._eligible_row_filter_for(ev_elig, now),
                    evaluated_prefix_count == ev_elig.sequence_number,
                )
                .correlate(CallSession)
                .exists()
            )
            active_processing_exists = (
                select(literal(1))
                .select_from(ev_proc)
                .where(
                    ev_proc.call_session_id == CallSession.id,
                    ev_proc.processing_status == ProcessingStatus.PROCESSING.value,
                )
                .correlate(CallSession)
                .exists()
            )
            rows = session.execute(
                select(CallSession.id, CallSession.external_call_id)
                .where(eligible_event_exists, ~active_processing_exists)
                .order_by(CallSession.updated_at.asc(), CallSession.id.asc())
                .limit(self.candidate_scan_limit)
            ).all()
            return [(row[0], row[1]) for row in rows]

    def _claim_locked_session_sqlite(
        self,
        call_session_id: uuid.UUID,
        worker_id: str,
    ) -> ClaimedEvent | None:
        with self.session_factory() as session:
            call_session = session.get(CallSession, call_session_id)
            if call_session is None:
                return None
            claimed = self._finalize_claim_on_locked_session(session, call_session, worker_id)
            if claimed is None:
                session.rollback()
            return claimed

    def _finalize_claim_on_locked_session(
        self,
        session: Session,
        call_session: CallSession,
        worker_id: str,
    ) -> ClaimedEvent | None:
        """Re-verify eligibility under an already-held CallSession lock and commit the lease."""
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
            return None

        expected_next = next_expected_sequence(session, call_session.id)
        event = session.scalar(
            select(CallEvent).where(
                CallEvent.call_session_id == call_session.id,
                CallEvent.sequence_number == expected_next,
                self._eligible_row_filter(now),
            )
        )
        if event is None:
            return None

        # Terminal-event guard: never claim a FAILED retry at/after a stored call_ended.
        if event.processing_status == ProcessingStatus.FAILED.value:
            terminal_seq = session.scalar(
                select(func.min(CallEvent.sequence_number)).where(
                    CallEvent.call_session_id == call_session.id,
                    CallEvent.event_type == EventType.CALL_ENDED.value,
                    CallEvent.id != event.id,
                )
            )
            if terminal_seq is not None and event.sequence_number >= terminal_seq:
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
        """Atomically reset expired PROCESSING leases back to eligible queue states.

        Uses `FOR UPDATE SKIP LOCKED` on PostgreSQL so concurrent worker sweeps never
        block each other. Leaves `claim_generation` and `retry_count` untouched so fencing
        remains monotonic and external worker crashes do not consume evaluation retries:
        - rows with `retry_count == 0` return to `PENDING`;
        - rows with `retry_count > 0` return to `FAILED` with `next_retry_at = now`
          so an interrupted retry remains accurately classified and immediately claimable.

        Repeated-crash boundary: because crash recovery does not increment `retry_count`,
        persistent external host/process crashes before Phase 2 commit will continue to
        recover after each `worker_lease_seconds` window; operators can monitor high
        `claim_generation` values to detect crash-looping infrastructure.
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
            logger.warning("Recovered %d expired PROCESSING lease(s)", recovered)
        return recovered

    def _recover_for_session(self, call_session_id: uuid.UUID) -> int:
        with self.session_factory() as session:
            use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
            stmt = select(CallSession).where(CallSession.id == call_session_id)
            if use_for_update:
                stmt = stmt.with_for_update(skip_locked=True)

            call_session = session.scalar(stmt)
            if call_session is None:
                session.rollback()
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
                if ev.retry_count > 0:
                    ev.processing_status = ProcessingStatus.FAILED.value
                    ev.next_retry_at = now
                else:
                    ev.processing_status = ProcessingStatus.PENDING.value
                ev.claimed_by = None
                ev.claimed_at = None
                ev.lease_expires_at = None
                ev.claim_token = None

            session.commit()
            return len(expired_events)
