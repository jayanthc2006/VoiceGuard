"""Continuous sequence auditing service with fail-closed and monotonic guarantees."""

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from voiceguard.config import Settings
from voiceguard.db.models import AuditFinding, AuditRun, CallEvent, CallSession, PolicyVersion
from voiceguard.db.session import db_now_utc
from voiceguard.domain import Actor, Decision, EventType, FailureKind, ProcessingStatus, Severity
from voiceguard.policy import (
    EvaluationResult,
    FailClosedPolicyCoordinator,
    PolicyContext,
    RuleFinding,
    resolve_policy_version,
)
from voiceguard.services.metrics import MetricsCollector
from voiceguard.services.retry import classify_evaluation_failure, compute_retry_delay_seconds


class CallSessionNotFoundError(Exception):
    """Raised when reconciliation targets a call that does not exist."""


class GAP_POLICY_UNAVAILABLE(RuntimeError):
    """Raised when no active policy version exists to anchor a gap finding."""

    message = "No active policy version is available to anchor a CTX-GAP-001 finding."


GAP_RULE_ID = "CTX-GAP-001"

# Reconcile outcomes reported by `AuditCoordinator.reconcile_gap`.
GAP_STATUS_NO_GAP = "NO_GAP"
GAP_STATUS_NOT_EXPIRED = "NOT_EXPIRED"
GAP_STATUS_ALREADY_RECONCILED = "ALREADY_RECONCILED"
GAP_STATUS_RECONCILED = "RECONCILED"
# An earlier stored sequence exists but is not EVALUATED (PENDING/FAILED): reconciliation
# must not treat a later hole as an abandoned gap until the prefix itself resolves.
GAP_STATUS_PREFIX_NOT_READY = "PREFIX_NOT_READY"


def _as_utc(value: datetime) -> datetime:
    """Normalize a stored timestamp to timezone-aware UTC.

    SQLite does not preserve offsets for `DateTime(timezone=True)`; PostgreSQL does.
    Server timestamps are always written as UTC, so attaching UTC is lossless.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True)
class GapReconciliationResult:
    """Outcome of a single abandoned-gap reconciliation attempt (server-authoritative)."""

    status: str
    external_call_id: str
    missing_sequence: int | None = None
    earliest_blocked_event_id: UUID | None = None
    first_blocked_created_at: datetime | None = None
    idle_seconds: float | None = None
    gap_timeout_seconds: int = 0
    call_decision: Decision = Decision.ALLOW
    event_left_pending: bool = False
    # `call_decision` above is a severity ACCUMULATOR, not an authorization verdict.
    # It defaults to ALLOW and rises as events are evaluated; `authorization` is a
    # derived, non-persisted verdict that stays UNDECIDED until the call is finalised.
    events_evaluated: int = 0
    authorization: str = "UNDECIDED"


@dataclass(frozen=True)
class PreparedEvaluation:
    """Detached snapshot of an event, its prior history, and the pinned PolicyVersion."""

    call_session_id: UUID
    event_id: UUID
    context: PolicyContext
    policy_id: UUID | None
    policy: PolicyVersion | None


def _clear_lease_fields(event: CallEvent) -> None:
    """Clear active worker lease fields while preserving monotonic claim_generation."""
    event.claimed_by = None
    event.claimed_at = None
    event.lease_expires_at = None
    event.claim_token = None


def _clear_retry_and_dlq_fields(event: CallEvent) -> None:
    """Clear retry scheduling and dead-letter metadata after successful evaluation."""
    event.failure_kind = None
    event.next_retry_at = None
    event.dead_lettered_at = None
    event.dead_letter_reason = None


def _load_call_history(
    session: Session,
    call_session_id: UUID,
    before_sequence: int,
) -> tuple[dict[str, object], ...]:
    """Load ordered prior call events annotated with critical safety DENY status."""
    history_rows = session.scalars(
        select(CallEvent)
        .where(
            CallEvent.call_session_id == call_session_id,
            CallEvent.sequence_number < before_sequence,
        )
        .order_by(CallEvent.sequence_number.asc())
    ).all()
    if not history_rows:
        return ()

    critical_deny_event_ids = set(
        session.scalars(
            select(AuditFinding.call_event_id)
            .where(
                AuditFinding.call_session_id == call_session_id,
                AuditFinding.decision == Decision.DENY.value,
                AuditFinding.is_critical.is_(True),
            )
            .distinct()
        ).all()
    )
    return tuple(
        {
            "sequence_number": row.sequence_number,
            "event_type": row.event_type,
            "actor": row.actor,
            "payload": row.payload_json,
            "event_decision": row.event_decision,
            "occurred_at": _as_utc(row.occurred_at).isoformat(),
            "has_critical_deny": row.id in critical_deny_event_ids,
            "producer_id": row.producer_id,
            "producer_authenticated": bool(row.producer_authenticated),
        }
        for row in history_rows
    )


class AuditCoordinator:
    """Evaluates call events in sequence order and persists traceable findings."""

    @staticmethod
    def _authorization(session: Session, call_session: CallSession) -> dict[str, object]:
        """Derive a truthful authorization signal from the severity accumulator.

        `CallSession.highest_decision` is a monotonic severity accumulator whose
        default is ALLOW, so a partially evaluated call would otherwise report ALLOW.
        Authorization therefore stays `UNDECIDED` until the whole call is durably
        finalised. It may equal `highest_decision` only when ALL of the following hold:

        1. `CallSession.status == "ENDED"` (a `call_ended` event was evaluated);
        2. every persisted `CallEvent` for the call is `EVALUATED`;
        3. no `PENDING` or `FAILED` events remain;
        4. the sequence is contiguous (`0..max`, no gaps);
        5. the highest-sequence stored event is itself an `EVALUATED` `call_ended`
           (defense in depth: nothing may follow the terminal event).

        This helper only *reports* the distinction; it does not change the
        accumulator, the column default, the enum, migrations, or merge semantics.
        """
        rows = session.execute(
            select(
                CallEvent.sequence_number,
                CallEvent.processing_status,
                CallEvent.event_type,
            ).where(CallEvent.call_session_id == call_session.id)
        ).all()
        evaluated = sum(
            1 for _seq, status, _etype in rows if status == ProcessingStatus.EVALUATED.value
        )
        all_evaluated = bool(rows) and all(
            status == ProcessingStatus.EVALUATED.value for _seq, status, _etype in rows
        )
        contiguous = all_evaluated and sorted(seq for seq, _, _ in rows) == list(range(len(rows)))
        ended = call_session.status == "ENDED"
        last_seq, last_status, last_event_type = max(
            rows, key=lambda row: row[0], default=(None, None, None)
        )
        terminal_is_call_ended = (
            last_event_type == EventType.CALL_ENDED.value
            and last_status == ProcessingStatus.EVALUATED.value
        )
        is_finalized = ended and all_evaluated and contiguous and terminal_is_call_ended
        return {
            "events_evaluated": evaluated,
            "authorization": call_session.highest_decision if is_finalized else "UNDECIDED",
        }

    def __init__(
        self,
        settings: Settings,
        policy_coordinator: FailClosedPolicyCoordinator,
        metrics: MetricsCollector,
    ) -> None:
        self.settings = settings
        self.policy_coordinator = policy_coordinator
        self.metrics = metrics

    def evaluate_event(
        self,
        session: Session,
        call_session: CallSession,
        event: CallEvent,
        *,
        allow_contextual: bool = True,
    ) -> tuple[Decision, list[AuditFinding]]:
        """Evaluate a single event against active policy and persist findings monotonically."""
        start = time.perf_counter()
        policy: PolicyVersion | None = resolve_policy_version(session, self.settings)
        history = _load_call_history(session, call_session.id, event.sequence_number)

        context = PolicyContext(
            external_call_id=event.external_call_id,
            sequence_number=event.sequence_number,
            event_type=EventType(event.event_type),
            actor=Actor(event.actor),
            payload=event.payload_json,
            history=history,
        )

        try:
            if allow_contextual:
                result = self.policy_coordinator.evaluate(context, policy)
            else:
                result = self._evaluate_deterministic_only(context, policy)

            persisted_findings = self._persist_findings(
                session=session,
                call_session=call_session,
                event=event,
                policy=policy,
                rule_findings=result.findings,
            )

            if allow_contextual:
                merged_event_decision = Decision.merge(
                    event.event_decision or Decision.ALLOW.value,
                    result.decision,
                )
                event.event_decision = merged_event_decision.value
                event.processing_status = ProcessingStatus.EVALUATED.value
                event.last_error = None
                _clear_retry_and_dlq_fields(event)
                run_decision = merged_event_decision
                # Only fully evaluated events may raise the call-level decision, so an
                # unevaluated event can never authorize a call prematurely.
                call_session.highest_decision = Decision.merge(
                    call_session.highest_decision,
                    result.decision,
                ).value
            else:
                # Out-of-order deterministic pre-check: record DENY/REVIEW immediately,
                # but never mark an unevaluated event (or the call) as ALLOW before the
                # sequence drains. A deterministic ALLOW is deliberately NOT merged into
                # `highest_decision`: contextual rules have not run for this event yet.
                if result.decision in (Decision.DENY, Decision.REVIEW):
                    merged_event_decision = Decision.merge(
                        event.event_decision or Decision.ALLOW.value,
                        result.decision,
                    )
                    event.event_decision = merged_event_decision.value
                    call_session.highest_decision = Decision.merge(
                        call_session.highest_decision,
                        result.decision,
                    ).value
                    run_decision = merged_event_decision
                else:
                    run_decision = (
                        Decision(event.event_decision)
                        if event.event_decision is not None
                        else Decision.REVIEW
                    )
            if allow_contextual and event.event_type == EventType.CALL_ENDED.value:
                call_session.status = "ENDED"
                call_session.ended_at = event.occurred_at

            latency_ms = (time.perf_counter() - start) * 1000.0
            run_status = "FAILED" if result.fail_closed_triggered else "SUCCEEDED"
            session.add(
                AuditRun(
                    call_session_id=call_session.id,
                    call_event_id=event.id,
                    policy_version_id=policy.id if policy is not None else None,
                    final_decision=run_decision.value,
                    status=run_status,
                    latency_ms=latency_ms,
                    error_message=(
                        "CRITICAL_POLICY_UNAVAILABLE" if result.fail_closed_triggered else None
                    ),
                )
            )
            self.metrics.record_evaluation(
                latency_ms=latency_ms,
                succeeded=not result.fail_closed_triggered,
            )
            return run_decision, persisted_findings

        except Exception as exc:
            latency_ms = (time.perf_counter() - start) * 1000.0
            failure_kind = classify_evaluation_failure(exc)
            fail_decision = self.apply_evaluation_failure(
                session=session,
                call_session=call_session,
                event=event,
                policy_id=policy.id if policy is not None else None,
                error_message=str(exc),
                latency_ms=latency_ms,
                failure_kind=failure_kind,
            )
            return fail_decision, []

    def _evaluate_deterministic_only(
        self, context: PolicyContext, policy: PolicyVersion | None
    ):
        """Run critical deterministic checks immediately for buffered out-of-order events."""
        if policy is None or not policy.is_active:
            return self.policy_coordinator._fail_closed_result(
                "No active critical policy version is available for evaluation."
            )
        try:
            return self.policy_coordinator.deterministic_evaluator.evaluate(
                context, policy.config_json
            )
        except Exception as exc:
            if self.settings.fail_closed or policy.is_critical:
                return self.policy_coordinator._fail_closed_result(
                    f"Critical deterministic evaluator failure: {exc}"
                )
            raise

    def _persist_findings(
        self,
        session: Session,
        call_session: CallSession,
        event: CallEvent,
        policy: PolicyVersion | None,
        rule_findings: list[RuleFinding],
    ) -> list[AuditFinding]:
        """Persist findings idempotently using database uniqueness constraints."""
        if policy is None:
            return []

        persisted: list[AuditFinding] = []
        for item in rule_findings:
            existing = session.scalar(
                select(AuditFinding).where(
                    AuditFinding.call_event_id == event.id,
                    AuditFinding.policy_version_id == policy.id,
                    AuditFinding.rule_id == item.rule_id,
                )
            )
            if existing is not None:
                persisted.append(existing)
                continue

            finding = AuditFinding(
                call_session_id=call_session.id,
                call_event_id=event.id,
                policy_version_id=policy.id,
                decision=item.decision.value,
                rule_id=item.rule_id,
                severity=item.severity.value,
                explanation=item.explanation,
                evidence_json=item.evidence,
                is_critical=item.is_critical,
            )
            try:
                with session.begin_nested():
                    session.add(finding)
                    session.flush()
                persisted.append(finding)
            except IntegrityError:
                found = session.scalar(
                    select(AuditFinding).where(
                        AuditFinding.call_event_id == event.id,
                        AuditFinding.policy_version_id == policy.id,
                        AuditFinding.rule_id == item.rule_id,
                    )
                )
                if found is not None:
                    persisted.append(found)
        return persisted

    def drain_contiguous_pending(
        self,
        session: Session,
        call_session: CallSession,
    ) -> list[CallEvent]:
        """Evaluate contiguous PENDING events in strict zero-based sequence order."""
        expected_next = next_expected_sequence(session, call_session.id)

        pending_events = session.scalars(
            select(CallEvent)
            .where(
                CallEvent.call_session_id == call_session.id,
                CallEvent.processing_status == ProcessingStatus.PENDING.value,
                CallEvent.sequence_number >= expected_next,
            )
            .order_by(CallEvent.sequence_number.asc())
        ).all()

        evaluated_now: list[CallEvent] = []
        for pending in pending_events:
            if pending.sequence_number != expected_next:
                break
            self.evaluate_event(session, call_session, pending, allow_contextual=True)
            if pending.processing_status != ProcessingStatus.EVALUATED.value:
                break
            evaluated_now.append(pending)
            expected_next += 1
        return evaluated_now

    def prepare_evaluation(
        self,
        session: Session,
        call_session_id: UUID,
        event_id: UUID,
    ) -> PreparedEvaluation | None:
        """Load event, ordered call history, and pin the active PolicyVersion once."""
        event = session.get(CallEvent, event_id)
        if event is None or event.call_session_id != call_session_id:
            return None

        policy = resolve_policy_version(session, self.settings)
        history = _load_call_history(session, call_session_id, event.sequence_number)
        context = PolicyContext(
            external_call_id=event.external_call_id,
            sequence_number=event.sequence_number,
            event_type=EventType(event.event_type),
            actor=Actor(event.actor),
            payload=dict(event.payload_json),
            history=history,
        )
        policy_snapshot: PolicyVersion | None = None
        if policy is not None:
            policy_snapshot = PolicyVersion(
                id=policy.id,
                policy_name=policy.policy_name,
                version=policy.version,
                is_active=policy.is_active,
                is_critical=policy.is_critical,
                config_json=dict(policy.config_json),
                config_sha256=policy.config_sha256,
            )
        return PreparedEvaluation(
            call_session_id=call_session_id,
            event_id=event_id,
            context=context,
            policy_id=policy.id if policy is not None else None,
            policy=policy_snapshot,
        )

    def run_prepared_evaluation(
        self,
        prepared: PreparedEvaluation,
    ) -> tuple[EvaluationResult, float]:
        """Execute policy evaluation outside DB locks using the pinned PolicyVersion."""
        start = time.perf_counter()
        result = self.policy_coordinator.evaluate(prepared.context, prepared.policy)
        latency_ms = (time.perf_counter() - start) * 1000.0
        return result, latency_ms

    def apply_evaluation_result(
        self,
        session: Session,
        call_session: CallSession,
        event: CallEvent,
        *,
        policy_id: UUID | None,
        result: EvaluationResult,
        latency_ms: float,
    ) -> tuple[Decision, list[AuditFinding]]:
        """Persist a completed worker evaluation under the caller's fenced transaction."""
        policy = session.get(PolicyVersion, policy_id) if policy_id is not None else None
        persisted_findings = self._persist_findings(
            session=session,
            call_session=call_session,
            event=event,
            policy=policy,
            rule_findings=result.findings,
        )

        merged_event_decision = Decision.merge(
            event.event_decision or Decision.ALLOW.value,
            result.decision,
        )
        event.event_decision = merged_event_decision.value
        event.processing_status = ProcessingStatus.EVALUATED.value
        event.last_error = None
        _clear_lease_fields(event)
        _clear_retry_and_dlq_fields(event)

        call_session.highest_decision = Decision.merge(
            call_session.highest_decision,
            result.decision,
        ).value
        if event.event_type == EventType.CALL_ENDED.value:
            call_session.status = "ENDED"
            call_session.ended_at = event.occurred_at

        run_status = "FAILED" if result.fail_closed_triggered else "SUCCEEDED"
        session.add(
            AuditRun(
                call_session_id=call_session.id,
                call_event_id=event.id,
                policy_version_id=policy_id,
                final_decision=merged_event_decision.value,
                status=run_status,
                latency_ms=latency_ms,
                error_message=(
                    "CRITICAL_POLICY_UNAVAILABLE" if result.fail_closed_triggered else None
                ),
            )
        )
        self.metrics.record_evaluation(
            latency_ms=latency_ms,
            succeeded=not result.fail_closed_triggered,
        )
        return merged_event_decision, persisted_findings

    def apply_evaluation_failure(
        self,
        session: Session,
        call_session: CallSession,
        event: CallEvent,
        *,
        policy_id: UUID | None,
        error_message: str,
        latency_ms: float,
        failure_kind: FailureKind = FailureKind.TRANSIENT,
    ) -> Decision:
        """Persist a genuine evaluation failure with fail-closed and retry/DLQ semantics.

        `max_event_retries` (e.g. 3) means 1 initial attempt + at most 3 retries (4 total
        attempts). When `retry_count` exceeds `max_event_retries`, or when `failure_kind`
        is `PERMANENT`, or when the event is at/after a stored `call_ended`, the event
        transitions to `DEAD_LETTER`. Otherwise it enters `FAILED` with bounded symmetric
        jitter backoff in `next_retry_at` computed from database server time.
        """
        now = db_now_utc(session)
        event.retry_count += 1
        event.last_error = error_message
        _clear_lease_fields(event)

        if self._is_after_terminal_event(session, call_session, event):
            event.processing_status = ProcessingStatus.DEAD_LETTER.value
            event.failure_kind = FailureKind.PERMANENT.value
            event.next_retry_at = None
            event.dead_lettered_at = now
            event.dead_letter_reason = "after_terminal_event"
        elif failure_kind == FailureKind.PERMANENT:
            event.processing_status = ProcessingStatus.DEAD_LETTER.value
            event.failure_kind = FailureKind.PERMANENT.value
            event.next_retry_at = None
            event.dead_lettered_at = now
            event.dead_letter_reason = f"permanent_failure: {error_message}"
        elif event.retry_count > self.settings.max_event_retries:
            event.processing_status = ProcessingStatus.DEAD_LETTER.value
            event.failure_kind = FailureKind.TRANSIENT.value
            event.next_retry_at = None
            event.dead_lettered_at = now
            event.dead_letter_reason = (
                f"max_retries_exceeded ({self.settings.max_event_retries})"
            )
        else:
            delay_seconds = compute_retry_delay_seconds(
                event.retry_count,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
                jitter_ratio=self.settings.retry_jitter_ratio,
            )
            event.processing_status = ProcessingStatus.FAILED.value
            event.failure_kind = FailureKind.TRANSIENT.value
            event.next_retry_at = now + timedelta(seconds=delay_seconds)
            event.dead_lettered_at = None
            event.dead_letter_reason = None

        fail_decision = Decision.DENY if self.settings.fail_closed else Decision.REVIEW
        event.event_decision = Decision.merge(
            event.event_decision or Decision.ALLOW.value,
            fail_decision,
        ).value
        call_session.highest_decision = Decision.merge(
            call_session.highest_decision,
            fail_decision,
        ).value
        session.add(
            AuditRun(
                call_session_id=call_session.id,
                call_event_id=event.id,
                policy_version_id=policy_id,
                final_decision=fail_decision.value,
                status="FAILED",
                latency_ms=latency_ms,
                error_message=error_message,
            )
        )
        self.metrics.record_evaluation(latency_ms=latency_ms, succeeded=False)
        return fail_decision

    def retry_failed_events(self, session: Session, limit: int = 100) -> int:
        """Re-evaluate recoverable FAILED events immediately (operator override).

        Bypasses `next_retry_at` backoff for retryable FAILED events while preserving:
        - `DEAD_LETTER` rows are never re-run automatically by this endpoint;
        - events at/after a stored `call_ended` are skipped;
        - `CallSession` row lock is acquired in ascending `call_session_id` order;
        - sessions with active `PROCESSING` rows are skipped.
        """
        failed_candidates = session.execute(
            select(CallEvent.id, CallEvent.call_session_id)
            .where(
                CallEvent.processing_status == ProcessingStatus.FAILED.value,
                CallEvent.retry_count <= self.settings.max_event_retries,
                or_(
                    CallEvent.failure_kind.is_(None),
                    CallEvent.failure_kind != FailureKind.PERMANENT.value,
                ),
            )
            .order_by(CallEvent.occurred_at.asc(), CallEvent.sequence_number.asc())
            .limit(limit)
        ).all()

        use_for_update = session.bind is not None and session.bind.dialect.name != "sqlite"
        events_by_session: dict[UUID, list[UUID]] = {}
        for event_id, session_id in failed_candidates:
            events_by_session.setdefault(session_id, []).append(event_id)

        recovered = 0
        for session_id in sorted(events_by_session, key=str):
            stmt = select(CallSession).where(CallSession.id == session_id)
            if use_for_update:
                stmt = stmt.with_for_update(skip_locked=True)
            call_session = session.scalar(stmt)
            if call_session is None:
                continue

            has_active_processing = session.scalar(
                select(CallEvent.id)
                .where(
                    CallEvent.call_session_id == call_session.id,
                    CallEvent.processing_status == ProcessingStatus.PROCESSING.value,
                )
                .limit(1)
            )
            if has_active_processing is not None:
                continue

            session_recovered = False
            for event_id in events_by_session[session_id]:
                ev = session.get(CallEvent, event_id)
                if ev is None or ev.processing_status != ProcessingStatus.FAILED.value:
                    continue
                if self._is_after_terminal_event(session, call_session, ev):
                    # Leave the row FAILED (audit trail intact); it is simply not recoverable.
                    continue
                _clear_lease_fields(ev)
                self.evaluate_event(session, call_session, ev, allow_contextual=True)
                if ev.processing_status == ProcessingStatus.EVALUATED.value:
                    recovered += 1
                    session_recovered = True

            if session_recovered and self.settings.audit_mode == "sync":
                self.drain_contiguous_pending(session, call_session)

        session.commit()
        return recovered

    @staticmethod
    def _is_after_terminal_event(
        session: Session, call_session: CallSession, event: CallEvent
    ) -> bool:
        """Return True if `event` is at/after a stored `call_ended` for the same call."""
        terminal_seq = session.scalar(
            select(func.min(CallEvent.sequence_number)).where(
                CallEvent.call_session_id == call_session.id,
                CallEvent.event_type == EventType.CALL_ENDED.value,
                CallEvent.id != event.id,
            )
        )
        return terminal_seq is not None and event.sequence_number >= terminal_seq

    def reconcile_gap(
        self,
        session: Session,
        external_call_id: str,
        *,
        now: datetime | None = None,
    ) -> GapReconciliationResult:
        """Escalate an abandoned sequence gap to REVIEW without fabricating events.

        The idle window is measured from the server-generated `created_at` of the
        earliest event blocked by the missing sequence. Client-supplied
        `occurred_at` timestamps are never used. Blocked events stay PENDING and are
        not authorized; the call decision is promoted monotonically to REVIEW.
        """
        row = session.execute(
            select(CallSession)
            .where(CallSession.external_call_id == external_call_id)
            .with_for_update()
        ).scalar_one_or_none()
        if row is None:
            raise CallSessionNotFoundError(external_call_id)
        call_session: CallSession = row

        gap = _find_missing_gap(session, call_session.id)
        if not gap.prefix_ready:
            # An earlier stored sequence is PENDING/FAILED; a later hole is not an
            # abandoned gap yet. Truthful no-op: no findings, no decision change.
            return GapReconciliationResult(
                status=GAP_STATUS_PREFIX_NOT_READY,
                external_call_id=external_call_id,
                missing_sequence=gap.pending_prefix_sequence,
                call_decision=Decision(call_session.highest_decision),
                gap_timeout_seconds=self.settings.gap_timeout_seconds,
                event_left_pending=True,
                **self._authorization(session, call_session),
            )
        if gap.missing_sequence is None or gap.first_blocked is None:
            return GapReconciliationResult(
                status=GAP_STATUS_NO_GAP,
                external_call_id=external_call_id,
                call_decision=Decision(call_session.highest_decision),
                gap_timeout_seconds=self.settings.gap_timeout_seconds,
                **self._authorization(session, call_session),
            )

        first_blocked = gap.first_blocked
        current_time = now or datetime.now(UTC)
        first_blocked_created_at = _as_utc(first_blocked.created_at)
        idle_seconds = (current_time - first_blocked_created_at).total_seconds()
        already_reconciled = session.scalar(
            select(AuditFinding.id).where(
                AuditFinding.call_event_id == first_blocked.id,
                AuditFinding.rule_id == GAP_RULE_ID,
            )
        )
        base = {
            "external_call_id": external_call_id,
            "missing_sequence": gap.missing_sequence,
            "earliest_blocked_event_id": first_blocked.id,
            "first_blocked_created_at": first_blocked_created_at,
            "idle_seconds": round(idle_seconds, 3),
            "gap_timeout_seconds": self.settings.gap_timeout_seconds,
            "event_left_pending": True,
        }

        if already_reconciled is not None:
            return GapReconciliationResult(
                status=GAP_STATUS_ALREADY_RECONCILED,
                call_decision=Decision(call_session.highest_decision),
                **base,
                **self._authorization(session, call_session),
            )

        if idle_seconds < self.settings.gap_timeout_seconds:
            return GapReconciliationResult(
                status=GAP_STATUS_NOT_EXPIRED,
                call_decision=Decision(call_session.highest_decision),
                **base,
                **self._authorization(session, call_session),
            )

        policy = resolve_policy_version(session, self.settings)
        if policy is None:
            # No policy lineage to anchor the finding: refuse to fabricate one.
            raise GAP_POLICY_UNAVAILABLE

        self._persist_findings(
            session=session,
            call_session=call_session,
            event=first_blocked,
            policy=policy,
            rule_findings=[
                RuleFinding(
                    rule_id=GAP_RULE_ID,
                    decision=Decision.REVIEW,
                    severity=Severity.MEDIUM,
                    explanation=(
                        f"Sequence {gap.missing_sequence} never arrived for call "
                        f"'{external_call_id}'; blocked events were not evaluated. "
                        f"Gap idle for {base['idle_seconds']}s "
                        f"(timeout {self.settings.gap_timeout_seconds}s)."
                    ),
                    evidence={
                        "missing_sequence": gap.missing_sequence,
                        "earliest_blocked_event_id": str(first_blocked.id),
                        "earliest_blocked_created_at": first_blocked_created_at.isoformat(),
                        "idle_seconds": base["idle_seconds"],
                        "gap_timeout_seconds": self.settings.gap_timeout_seconds,
                        "blocked_event_ids": [str(ev.id) for ev in gap.blocked_events],
                    },
                    is_critical=False,
                )
            ],
        )
        call_session.highest_decision = Decision.merge(
            call_session.highest_decision,
            Decision.REVIEW,
        ).value
        session.commit()

        return GapReconciliationResult(
            status=GAP_STATUS_RECONCILED,
            call_decision=Decision(call_session.highest_decision),
            **base,
            **self._authorization(session, call_session),
        )


@dataclass(frozen=True)
class _SequenceGap:
    """A missing sequence number plus the PENDING events it blocks."""

    missing_sequence: int | None
    first_blocked: CallEvent | None
    blocked_events: list[CallEvent]
    prefix_ready: bool = True
    pending_prefix_sequence: int | None = None


def next_expected_sequence(session: Session, call_session_id: object) -> int:
    """Return the first zero-based sequence number not yet EVALUATED (contiguous prefix).

    Walks `EVALUATED` sequence numbers from 0 so an event at sequence `k` is eligible
    only when all sequence positions `0..k-1` exist and are `EVALUATED`. Matches
    `_find_missing_gap()` and prevents skipping an unevaluated prefix even on legacy
    non-contiguous rows.
    """
    evaluated_seqs = session.scalars(
        select(CallEvent.sequence_number)
        .where(
            CallEvent.call_session_id == call_session_id,
            CallEvent.processing_status == ProcessingStatus.EVALUATED.value,
        )
        .order_by(CallEvent.sequence_number.asc())
    ).all()
    expected = 0
    for seq in evaluated_seqs:
        if seq == expected:
            expected += 1
        elif seq > expected:
            break
    return expected


def _find_missing_gap(session: Session, call_session_id: object) -> _SequenceGap:
    """Return the first missing sequence and the PENDING events blocked behind it.

    A genuine abandoned gap requires a contiguous prefix of events that are all
    EVALUATED, followed by a sequence number with no stored event, while later
    events already exist in PENDING.

    A *stored* sequence number is not sufficient: if an earlier sequence exists but
    is PENDING or FAILED, the prefix has not resolved yet and a later hole is not an
    abandoned gap. In that case `prefix_ready` is False and reconciliation must be a
    truthful no-op.
    """
    rows = session.execute(
        select(CallEvent.sequence_number, CallEvent.id, CallEvent.processing_status)
        .where(CallEvent.call_session_id == call_session_id)
        .order_by(CallEvent.sequence_number.asc())
    ).all()
    status_by_seq: dict[int, str] = {}
    stored: dict[int, object] = {}
    pending_by_seq: dict[int, object] = {}
    for seq, event_id, status in rows:
        stored[seq] = event_id
        status_by_seq[seq] = status
        if status == ProcessingStatus.PENDING.value:
            pending_by_seq[seq] = event_id
    if not pending_by_seq:
        return _SequenceGap(missing_sequence=None, first_blocked=None, blocked_events=[])

    # Walk the stored prefix from 0 and stop at the first sequence that is either
    # absent or not EVALUATED.
    expected = 0
    while expected in stored and status_by_seq[expected] == ProcessingStatus.EVALUATED.value:
        expected += 1

    if expected in stored:
        # An earlier event exists but is PENDING/FAILED: the prefix cannot be trusted as
        # complete, so a later hole must not be reconciled as abandoned.
        return _SequenceGap(
            missing_sequence=None,
            first_blocked=None,
            blocked_events=[],
            prefix_ready=False,
            pending_prefix_sequence=expected,
        )

    if not any(seq > expected for seq in stored):
        # The missing sequence is the next expected event; nothing is blocked behind it.
        return _SequenceGap(missing_sequence=None, first_blocked=None, blocked_events=[])

    next_stored = min(seq for seq in stored if seq > expected)
    blocked = session.scalars(
        select(CallEvent)
        .where(
            CallEvent.call_session_id == call_session_id,
            CallEvent.processing_status == ProcessingStatus.PENDING.value,
            CallEvent.sequence_number >= next_stored,
        )
        .order_by(CallEvent.sequence_number.asc())
    ).all()
    if not blocked:
        return _SequenceGap(missing_sequence=None, first_blocked=None, blocked_events=[])
    return _SequenceGap(
        missing_sequence=expected,
        first_blocked=blocked[0],
        blocked_events=list(blocked),
    )
