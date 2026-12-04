"""Background auditing worker loop, fenced completion, and heartbeat reporting."""

import logging
import os
import socket
import threading
import time
import uuid

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from voiceguard.config import Settings
from voiceguard.db.models import CallEvent, CallSession, WorkerHeartbeat
from voiceguard.db.session import db_now_utc
from voiceguard.domain import FailureKind
from voiceguard.policy import ensure_default_policy_version
from voiceguard.services.auditing import AuditCoordinator
from voiceguard.services.retry import classify_evaluation_failure
from voiceguard.worker.claimer import ClaimedEvent, QueueClaimer, StaleClaimError

logger = logging.getLogger(__name__)


def default_worker_id() -> str:
    """Build a unique, human-readable worker instance identifier."""
    host = socket.gethostname()[:48]
    return f"worker-{host}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


class AuditWorker:
    """Single-worker durable queue processor with fenced commits and heartbeats."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        audit_coordinator: AuditCoordinator,
        claimer: QueueClaimer,
        worker_id: str | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.audit_coordinator = audit_coordinator
        self.claimer = claimer
        self.worker_id = worker_id or default_worker_id()
        self.stop_event = stop_event or threading.Event()
        self.processed_count = 0
        self.failed_count = 0
        self._started_at = None

    def request_stop(self) -> None:
        """Signal the worker loop to stop after finishing any in-flight event."""
        logger.info("Graceful shutdown requested for worker %s", self.worker_id)
        self.stop_event.set()

    def write_heartbeat(self, status: str, *, last_error: str | None = None) -> None:
        """Upsert worker liveness and counters using database server time."""
        with self.session_factory() as session:
            now = db_now_utc(session)
            if self._started_at is None:
                self._started_at = now
            row = session.get(WorkerHeartbeat, self.worker_id)
            if row is None:
                row = WorkerHeartbeat(
                    worker_id=self.worker_id,
                    status=status,
                    started_at=self._started_at,
                    last_heartbeat_at=now,
                    processed_count=self.processed_count,
                    failed_count=self.failed_count,
                    last_error=last_error,
                )
                session.add(row)
            else:
                row.status = status
                row.last_heartbeat_at = now
                row.processed_count = self.processed_count
                row.failed_count = self.failed_count
                row.last_error = last_error
            session.commit()

    def run_once(self) -> bool:
        """Claim and process a single contiguous PENDING event.

        Returns True if an event was claimed (even if aborted as stale or failed),
        or False when no eligible work is currently available.
        """
        claim = self.claimer.claim_next(self.worker_id)
        if claim is None:
            return False

        # Short read-only transaction to load context and pin the exact PolicyVersion.
        with self.session_factory() as session:
            prepared = self.audit_coordinator.prepare_evaluation(
                session, claim.call_session_id, claim.event_id
            )
        if prepared is None:
            logger.warning("Claimed event %s disappeared before evaluation", claim.event_id)
            return True

        # Evaluate outside any DB transaction / row lock.
        eval_start = time.perf_counter()
        try:
            result, latency_ms = self.audit_coordinator.run_prepared_evaluation(prepared)
        except Exception as eval_exc:
            latency_ms = (time.perf_counter() - eval_start) * 1000.0
            failure_kind = classify_evaluation_failure(eval_exc)
            logger.exception(
                "Policy evaluation error (%s) for event %s (call=%s): %s",
                failure_kind.value,
                claim.event_id,
                claim.external_call_id,
                eval_exc,
            )
            self._persist_evaluation_failure(
                claim=claim,
                policy_id=prepared.policy_id,
                error_message=str(eval_exc),
                latency_ms=latency_ms,
                failure_kind=failure_kind,
            )
            return True

        self._persist_evaluation_success(
            claim=claim,
            policy_id=prepared.policy_id,
            result=result,
            latency_ms=latency_ms,
        )
        return True

    def _persist_evaluation_success(
        self,
        *,
        claim: ClaimedEvent,
        policy_id: uuid.UUID | None,
        result,
        latency_ms: float,
    ) -> None:
        if self.claimer.call_locks is not None:
            with self.claimer.call_locks.acquire(claim.external_call_id):
                self._commit_success_locked(
                    claim=claim,
                    policy_id=policy_id,
                    result=result,
                    latency_ms=latency_ms,
                )
        else:
            self._commit_success_locked(
                claim=claim,
                policy_id=policy_id,
                result=result,
                latency_ms=latency_ms,
            )

    def _commit_success_locked(
        self,
        *,
        claim: ClaimedEvent,
        policy_id: uuid.UUID | None,
        result,
        latency_ms: float,
    ) -> None:
        with self.session_factory() as session:
            try:
                call_session = self._lock_call_session(session, claim.call_session_id)
                if call_session is None:
                    session.rollback()
                    return
                event = session.get(CallEvent, claim.event_id)
                active_event = QueueClaimer.assert_claim_active(event, claim)

                self.audit_coordinator.apply_evaluation_result(
                    session=session,
                    call_session=call_session,
                    event=active_event,
                    policy_id=policy_id,
                    result=result,
                    latency_ms=latency_ms,
                )
                session.commit()
                self.processed_count += 1
            except StaleClaimError as exc:
                session.rollback()
                logger.warning("stale_claim_aborted: %s", exc)
            except SQLAlchemyError:
                # Database/transaction failure: roll back cleanly and leave lease
                # recoverable via stale-lease sweep. Never claim FAILED was persisted.
                session.rollback()
                raise

    def _persist_evaluation_failure(
        self,
        *,
        claim: ClaimedEvent,
        policy_id: uuid.UUID | None,
        error_message: str,
        latency_ms: float,
        failure_kind: FailureKind = FailureKind.TRANSIENT,
    ) -> None:
        if self.claimer.call_locks is not None:
            with self.claimer.call_locks.acquire(claim.external_call_id):
                self._commit_failure_locked(
                    claim=claim,
                    policy_id=policy_id,
                    error_message=error_message,
                    latency_ms=latency_ms,
                    failure_kind=failure_kind,
                )
        else:
            self._commit_failure_locked(
                claim=claim,
                policy_id=policy_id,
                error_message=error_message,
                latency_ms=latency_ms,
                failure_kind=failure_kind,
            )

    def _commit_failure_locked(
        self,
        *,
        claim: ClaimedEvent,
        policy_id: uuid.UUID | None,
        error_message: str,
        latency_ms: float,
        failure_kind: FailureKind = FailureKind.TRANSIENT,
    ) -> None:
        with self.session_factory() as session:
            try:
                call_session = self._lock_call_session(session, claim.call_session_id)
                if call_session is None:
                    session.rollback()
                    return
                event = session.get(CallEvent, claim.event_id)
                active_event = QueueClaimer.assert_claim_active(event, claim)

                self.audit_coordinator.apply_evaluation_failure(
                    session=session,
                    call_session=call_session,
                    event=active_event,
                    policy_id=policy_id,
                    error_message=error_message,
                    latency_ms=latency_ms,
                    failure_kind=failure_kind,
                )
                session.commit()
                self.failed_count += 1
            except StaleClaimError as exc:
                session.rollback()
                logger.warning("stale_claim_aborted during failure commit: %s", exc)
            except SQLAlchemyError:
                # DB unavailable while persisting FAILED: roll back and leave lease
                # to stale-lease recovery instead of pretending FAILED succeeded.
                session.rollback()
                raise

    @staticmethod
    def _lock_call_session(session: Session, call_session_id: uuid.UUID) -> CallSession | None:
        use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
        stmt = select(CallSession).where(CallSession.id == call_session_id)
        if use_for_update:
            stmt = stmt.with_for_update()
        return session.scalar(stmt)

    def _wait_for_schema_ready(self) -> bool:
        """Wait boundedly for Alembic migrations to create required worker tables.

        Prevents scaled workers from crashing during cold start while the API container
        is running `alembic upgrade head`. Returns False if shutdown was requested first.
        """
        deadline = time.monotonic() + self.settings.worker_startup_wait_seconds
        last_exc: SQLAlchemyError | None = None

        while not self.stop_event.is_set():
            try:
                with self.session_factory() as session:
                    session.scalar(select(WorkerHeartbeat.worker_id).limit(1))
                    ensure_default_policy_version(session, self.settings)
                return True
            except SQLAlchemyError as exc:
                last_exc = exc
                if time.monotonic() >= deadline:
                    raise
                logger.info(
                    "Worker %s waiting for database schema readiness (%s)",
                    self.worker_id,
                    type(exc).__name__,
                )
                self.stop_event.wait(0.5)

        if last_exc is not None and not self.stop_event.is_set():
            raise last_exc
        return False

    def run_forever(self) -> None:
        """Start worker lifecycle, poll until stop_event is set, and shut down cleanly."""
        if not self._wait_for_schema_ready():
            return

        self.write_heartbeat("STARTING")
        self.claimer.recover_stale_leases()
        self.write_heartbeat("RUNNING")
        logger.info("Worker %s started (poll=%dms, lease=%ds)",
                    self.worker_id,
                    self.settings.worker_poll_interval_ms,
                    self.settings.worker_lease_seconds)

        poll_seconds = self.settings.worker_poll_interval_ms / 1000.0
        last_heartbeat = time.monotonic()
        last_sweep = time.monotonic()

        try:
            while not self.stop_event.is_set():
                now_mono = time.monotonic()
                try:
                    if now_mono - last_sweep >= self.settings.worker_stale_lease_sweep_seconds:
                        self.claimer.recover_stale_leases()
                        last_sweep = now_mono

                    if now_mono - last_heartbeat >= self.settings.worker_heartbeat_interval_seconds:
                        self.write_heartbeat("RUNNING")
                        last_heartbeat = now_mono

                    did_work = self.run_once()
                    if not did_work:
                        self.stop_event.wait(poll_seconds)
                except SQLAlchemyError as db_exc:
                    logger.error("Worker %s database error: %s", self.worker_id, db_exc)
                    try:
                        self.write_heartbeat("RUNNING", last_error=str(db_exc))
                        last_heartbeat = time.monotonic()
                    except SQLAlchemyError:
                        pass
                    self.stop_event.wait(poll_seconds)
        finally:
            try:
                self.write_heartbeat("STOPPING")
                self.write_heartbeat("STOPPED")
            except SQLAlchemyError as exc:
                logger.warning("Worker %s failed to record STOPPED heartbeat: %s",
                               self.worker_id, exc)
            logger.info(
                "Worker %s stopped cleanly (processed=%d, failed=%d)",
                self.worker_id,
                self.processed_count,
                self.failed_count,
            )
