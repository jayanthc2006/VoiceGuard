"""Idempotent, concurrency-safe event ingestion and ordered call draining."""

import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from voiceguard.db.models import AuditFinding, CallEvent, CallSession, PolicyVersion
from voiceguard.domain import Decision, EventType, ProcessingStatus
from voiceguard.policy import compute_canonical_sha256
from voiceguard.schemas.events import (
    CallAuditResponse,
    CallEventSummary,
    CallListResponse,
    CallSessionListItem,
    EventIngestRequest,
    EventIngestResponse,
    FindingOut,
)
from voiceguard.services.auditing import AuditCoordinator, next_expected_sequence


class IdempotencyConflictError(Exception):
    """Raised when an idempotency_key is reused with a different payload."""


class SequenceConflictError(Exception):
    """Raised when a sequence_number is reused by a different event."""


@dataclass
class IngestOutcome:
    """Ingestion result along with replay flag."""

    response: EventIngestResponse
    is_new: bool


def _serialize_finding(finding: AuditFinding, policy_version_str: str | None) -> FindingOut:
    return FindingOut(
        id=finding.id,
        rule_id=finding.rule_id,
        decision=Decision(finding.decision),
        severity=finding.severity,
        explanation=finding.explanation,
        evidence=finding.evidence_json,
        is_critical=finding.is_critical,
        policy_version=policy_version_str,
        created_at=finding.created_at,
    )


class _CallLockPool:
    """Reference-counted per-call lock pool for in-process / SQLite serialization.

    Intentional layering: this pool serializes ingestion **within one process** (the
    only thing that works on SQLite, and the cheapest guard on PostgreSQL), while the
    database-level `SELECT ... FOR UPDATE` on `CallSession` (see
    `_get_or_create_call_session`) serializes across processes. Neither alone is
    sufficient:

    * the pool is process-local, so two uvicorn workers do not see each other's locks;
    * `FOR UPDATE` is a no-op on SQLite, and per-request thread interleaving within a
      process would otherwise race on the idempotency/sequence checks.

    Together they give strict per-call ordering without a broker. Do not remove one
    assuming the other covers it.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, tuple[threading.RLock, int]] = {}

    @contextmanager
    def acquire(self, external_call_id: str) -> Iterator[None]:
        """Acquire a per-call reentrant lock and clean up when no waiters remain."""
        with self._guard:
            lock, count = self._locks.get(external_call_id, (threading.RLock(), 0))
            self._locks[external_call_id] = (lock, count + 1)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._guard:
                cur_lock, count = self._locks[external_call_id]
                if count <= 1:
                    self._locks.pop(external_call_id, None)
                else:
                    self._locks[external_call_id] = (cur_lock, count - 1)


class EventIngestionService:
    """Coordinates idempotent ingestion, call-level locking, and ordered auditing."""

    def __init__(self, audit_coordinator: AuditCoordinator) -> None:
        self.audit_coordinator = audit_coordinator
        self._call_locks = _CallLockPool()

    def ingest_event(
        self,
        session: Session,
        request: EventIngestRequest,
        *,
        producer_id: str | None = None,
        producer_authenticated: bool = False,
    ) -> IngestOutcome:
        """Persist and audit a normalized call event idempotently under call-level locking."""
        payload_sha256 = compute_canonical_sha256(request.payload)

        with self._call_locks.acquire(request.external_call_id):
            call_session = self._get_or_create_call_session(session, request)

            existing = session.scalar(
                select(CallEvent).where(
                    CallEvent.external_call_id == request.external_call_id,
                    CallEvent.idempotency_key == request.idempotency_key,
                )
            )
            if existing is not None:
                return self._handle_existing_event(session, existing, payload_sha256)

            # `call_ended` is terminal: reject any new event once the call has ended or once
            # a stored (possibly still PENDING) call_ended already reserves a sequence slot.
            self._assert_terminal_event_allows_insert(session, call_session, request)

            event = CallEvent(
                call_session_id=call_session.id,
                external_call_id=request.external_call_id,
                idempotency_key=request.idempotency_key,
                sequence_number=request.sequence_number,
                event_type=request.event_type.value,
                actor=request.actor.value,
                payload_json=request.payload,
                payload_sha256=payload_sha256,
                occurred_at=request.occurred_at,
                processing_status=ProcessingStatus.PENDING.value,
                producer_id=producer_id,
                producer_authenticated=producer_authenticated,
            )

            try:
                with session.begin_nested():
                    session.add(event)
                    session.flush()
            except IntegrityError as exc:
                replay_event = session.scalar(
                    select(CallEvent).where(
                        CallEvent.external_call_id == request.external_call_id,
                        CallEvent.idempotency_key == request.idempotency_key,
                    )
                )
                if replay_event is not None:
                    return self._handle_existing_event(session, replay_event, payload_sha256)

                seq_collision = session.scalar(
                    select(CallEvent).where(
                        CallEvent.external_call_id == request.external_call_id,
                        CallEvent.sequence_number == request.sequence_number,
                    )
                )
                if seq_collision is not None:
                    raise SequenceConflictError(
                        f"sequence_number {request.sequence_number} already exists for call "
                        f"'{request.external_call_id}'"
                    ) from exc
                raise

            self._evaluate_in_order(session, call_session, event)
            session.commit()
            session.refresh(event)
            session.refresh(call_session)

            return IngestOutcome(
                response=self._build_ingest_response(
                    session=session,
                    call_session=call_session,
                    event=event,
                    idempotent_replay=False,
                ),
                is_new=True,
            )

    def _assert_terminal_event_allows_insert(
        self,
        session: Session,
        call_session: CallSession,
        request: EventIngestRequest,
    ) -> None:
        """Enforce `call_ended` as a call-terminal event.

        Rejection rules (each raises `SequenceConflictError` -> HTTP 409):

        * the call has already been marked `ENDED` (an evaluated `call_ended` exists);
        * a stored `call_ended` (PENDING or EVALUATED) reserves a sequence lower than
          this new event — nothing may be appended after the terminal event;
        * this event is itself `call_ended` while any stored event has a greater
          sequence number (this also prevents a second `call_ended`).

        Earlier missing sequence numbers remain insertable: they are always below the
        terminal sequence, so the contiguous drain can still complete afterwards.

        Idempotent replays never reach this method — they return from
        `_handle_existing_event` above, before the call has ended.
        """
        if call_session.status == "ENDED":
            raise SequenceConflictError(
                f"call '{request.external_call_id}' has ended; cannot accept a new event"
            )

        terminal_seq = session.scalar(
            select(func.min(CallEvent.sequence_number)).where(
                CallEvent.call_session_id == call_session.id,
                CallEvent.event_type == EventType.CALL_ENDED.value,
            )
        )
        if terminal_seq is not None and request.sequence_number > terminal_seq:
            raise SequenceConflictError(
                f"sequence_number {request.sequence_number} exceeds the terminal call_ended "
                f"sequence {terminal_seq} for call '{request.external_call_id}'"
            )

        if request.event_type == EventType.CALL_ENDED:
            max_stored = session.scalar(
                select(func.max(CallEvent.sequence_number)).where(
                    CallEvent.call_session_id == call_session.id,
                )
            )
            if max_stored is not None and max_stored > request.sequence_number:
                raise SequenceConflictError(
                    f"call_ended sequence {request.sequence_number} is behind stored sequence "
                    f"{max_stored} for call '{request.external_call_id}'"
                )

    def _get_or_create_call_session(
        self, session: Session, request: EventIngestRequest
    ) -> CallSession:
        """Acquire or create CallSession with row-level lock on PostgreSQL."""
        use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"

        stmt = select(CallSession).where(
            CallSession.external_call_id == request.external_call_id
        )
        if use_for_update:
            stmt = stmt.with_for_update()

        call_session = session.scalar(stmt)
        if call_session is not None:
            return call_session

        call_session = CallSession(
            external_call_id=request.external_call_id,
            agent_id=request.agent_id,
            started_at=request.occurred_at,
            highest_decision=Decision.ALLOW.value,
        )
        try:
            with session.begin_nested():
                session.add(call_session)
                session.flush()
            return call_session
        except IntegrityError:
            stmt = select(CallSession).where(
                CallSession.external_call_id == request.external_call_id
            )
            if use_for_update:
                stmt = stmt.with_for_update()
            found = session.scalar(stmt)
            if found is None:
                raise
            return found

    def _evaluate_in_order(
        self,
        session: Session,
        call_session: CallSession,
        target_event: CallEvent,
    ) -> None:
        """Evaluate contiguous events in ascending zero-based sequence_number order.

        In `async` audit mode, ingestion runs only critical deterministic pre-checks
        synchronously (so unsafe actions are never silently authorized) and leaves the
        event in `PENDING` for the background auditing worker to drain in sequence order.

        In `sync` audit mode (default), out-of-order events undergo immediate
        deterministic critical checks while contiguous events drain synchronously.
        """
        if self.audit_coordinator.settings.audit_mode == "async":
            self.audit_coordinator.evaluate_event(
                session, call_session, target_event, allow_contextual=False
            )
            return

        expected_next = next_expected_sequence(session, call_session.id)

        if target_event.sequence_number != expected_next:
            # Run critical deterministic checks immediately without advancing sequence cursor
            self.audit_coordinator.evaluate_event(
                session, call_session, target_event, allow_contextual=False
            )
            return

        self.audit_coordinator.drain_contiguous_pending(session, call_session)

    def _handle_existing_event(
        self, session: Session, existing: CallEvent, payload_sha256: str
    ) -> IngestOutcome:
        if existing.payload_sha256 != payload_sha256:
            raise IdempotencyConflictError(
                f"idempotency_key '{existing.idempotency_key}' was already used with a "
                "different payload for this call"
            )
        call_session = session.get(CallSession, existing.call_session_id)
        if call_session is None:
            # Unreachable in practice: the FK is non-nullable with RESTRICT delete, so a
            # stored event always has a live session. Fail loudly rather than tripping an
            # `assert` that `python -O` would strip.
            raise RuntimeError(
                f"call session {existing.call_session_id} missing for event {existing.id}"
            )
        return IngestOutcome(
            response=self._build_ingest_response(
                session=session,
                call_session=call_session,
                event=existing,
                idempotent_replay=True,
            ),
            is_new=False,
        )

    def _build_ingest_response(
        self,
        session: Session,
        call_session: CallSession,
        event: CallEvent,
        idempotent_replay: bool,
    ) -> EventIngestResponse:
        rows = session.execute(
            select(AuditFinding, PolicyVersion.version)
            .join(PolicyVersion, AuditFinding.policy_version_id == PolicyVersion.id)
            .where(AuditFinding.call_event_id == event.id)
            .order_by(AuditFinding.created_at.asc())
        ).all()
        findings_out = [_serialize_finding(finding, ver) for finding, ver in rows]

        return EventIngestResponse(
            event_id=event.id,
            call_session_id=call_session.id,
            external_call_id=event.external_call_id,
            sequence_number=event.sequence_number,
            processing_status=ProcessingStatus(event.processing_status),
            event_decision=Decision(event.event_decision) if event.event_decision else None,
            call_decision=Decision(call_session.highest_decision),
            idempotent_replay=idempotent_replay,
            findings=findings_out,
        )

    def get_call_audit(self, session: Session, external_call_id: str) -> CallAuditResponse | None:
        """Return a single-snapshot ordered audit trail for a call session.

        Retrieves `CallSession`, `CallEvent`, and `(AuditFinding, PolicyVersion.version)`
        in one `LEFT OUTER JOIN` statement so concurrent worker commits (e.g. `call_ended`
        updating both `CallEvent.processing_status` and `CallSession.status`) can never
        produce a torn cross-statement view under PostgreSQL `READ COMMITTED` or SQLite.
        """
        rows = (
            session.execute(
                select(CallSession, CallEvent, AuditFinding, PolicyVersion.version)
                .outerjoin(CallEvent, CallEvent.call_session_id == CallSession.id)
                .outerjoin(AuditFinding, AuditFinding.call_event_id == CallEvent.id)
                .outerjoin(PolicyVersion, AuditFinding.policy_version_id == PolicyVersion.id)
                .where(CallSession.external_call_id == external_call_id)
                .order_by(CallEvent.sequence_number.asc(), AuditFinding.created_at.asc())
                .execution_options(populate_existing=True)
            )
            .all()
        )
        if not rows:
            return None

        call_session = rows[0][0]
        seen_event_ids = set()
        events: list[CallEvent] = []
        seen_finding_ids = set()
        finding_rows: list[tuple[AuditFinding, str | None]] = []

        for _cs, ev, finding, policy_ver in rows:
            if ev is not None and ev.id not in seen_event_ids:
                seen_event_ids.add(ev.id)
                events.append(ev)
            if finding is not None and finding.id not in seen_finding_ids:
                seen_finding_ids.add(finding.id)
                finding_rows.append((finding, policy_ver))

        finding_rows.sort(key=lambda item: (item[0].created_at, item[0].id))

        return CallAuditResponse(
            call_session_id=call_session.id,
            external_call_id=call_session.external_call_id,
            agent_id=call_session.agent_id,
            highest_decision=Decision(call_session.highest_decision),
            status=call_session.status,
            events=[
                CallEventSummary(
                    id=ev.id,
                    sequence_number=ev.sequence_number,
                    event_type=ev.event_type,
                    actor=ev.actor,
                    occurred_at=ev.occurred_at,
                    processing_status=ProcessingStatus(ev.processing_status),
                    event_decision=Decision(ev.event_decision) if ev.event_decision else None,
                    retry_count=ev.retry_count,
                    last_error=ev.last_error,
                    failure_kind=ev.failure_kind,
                    next_retry_at=ev.next_retry_at,
                    dead_lettered_at=ev.dead_lettered_at,
                    dead_letter_reason=ev.dead_letter_reason,
                    producer_id=ev.producer_id,
                    producer_authenticated=bool(ev.producer_authenticated),
                )
                for ev in events
            ],
            findings=[_serialize_finding(f, ver) for f, ver in finding_rows],
        )

    def list_calls(
        self,
        session: Session,
        *,
        page: int = 1,
        page_size: int = 25,
        search: str | None = None,
        status: str | None = None,
        decision: Decision | None = None,
    ) -> CallListResponse:
        """Return a paginated, filtered list of call sessions without N+1 queries."""
        filters = []
        if search is not None and search.strip():
            escaped = (
                search.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            filters.append(
                or_(
                    CallSession.external_call_id.ilike(pattern, escape="\\"),
                    CallSession.agent_id.ilike(pattern, escape="\\"),
                )
            )
        if status is not None:
            filters.append(CallSession.status == status)
        if decision is not None:
            filters.append(CallSession.highest_decision == decision.value)

        total = int(
            session.scalar(select(func.count(CallSession.id)).where(*filters)) or 0
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        offset = (page - 1) * page_size

        if total == 0 or offset >= total:
            return CallListResponse(
                items=[],
                total=total,
                page=page,
                page_size=page_size,
                total_pages=total_pages,
            )

        sessions = session.scalars(
            select(CallSession)
            .where(*filters)
            .order_by(CallSession.updated_at.desc(), CallSession.id.desc())
            .offset(offset)
            .limit(page_size)
        ).all()

        session_ids = [cs.id for cs in sessions]
        event_stats_rows = session.execute(
            select(
                CallEvent.call_session_id,
                func.count(CallEvent.id),
                func.max(CallEvent.occurred_at),
            )
            .where(CallEvent.call_session_id.in_(session_ids))
            .group_by(CallEvent.call_session_id)
        ).all()
        event_stats = {
            row[0]: (int(row[1]), row[2]) for row in event_stats_rows
        }

        finding_count_rows = session.execute(
            select(AuditFinding.call_session_id, func.count(AuditFinding.id))
            .where(AuditFinding.call_session_id.in_(session_ids))
            .group_by(AuditFinding.call_session_id)
        ).all()
        finding_counts = {row[0]: int(row[1]) for row in finding_count_rows}

        items = [
            CallSessionListItem(
                call_session_id=cs.id,
                external_call_id=cs.external_call_id,
                agent_id=cs.agent_id,
                status=cs.status,
                highest_decision=Decision(cs.highest_decision),
                event_count=event_stats.get(cs.id, (0, None))[0],
                finding_count=finding_counts.get(cs.id, 0),
                started_at=cs.started_at,
                ended_at=cs.ended_at,
                created_at=cs.created_at,
                updated_at=cs.updated_at,
                latest_event_at=event_stats.get(cs.id, (0, None))[1],
            )
            for cs in sessions
        ]

        return CallListResponse(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
