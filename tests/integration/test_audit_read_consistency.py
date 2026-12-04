"""Deterministic regression tests for single-snapshot consistency in get_call_audit()."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import event, select, text

from voiceguard.config import Settings
from voiceguard.db.base import Base
from voiceguard.db.models import CallEvent, CallSession
from voiceguard.db.session import build_engine, build_session_factory
from voiceguard.domain import Decision, EventType, ProcessingStatus
from voiceguard.policy import FailClosedPolicyCoordinator, ensure_default_policy_version
from voiceguard.schemas.events import EventIngestRequest
from voiceguard.services import AuditCoordinator, EventIngestionService, MetricsCollector


def _build_services(tmp_path: Path):
    db_path = tmp_path / "audit_consistency.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path}",
        audit_mode="async",
        fail_closed=True,
    )
    engine = build_engine(settings)
    with engine.begin() as conn:
        # Enable WAL in the test DB so a concurrent writer can commit while a reader is active.
        conn.execute(text("PRAGMA journal_mode=WAL"))
    Base.metadata.create_all(bind=engine)
    session_factory = build_session_factory(engine)
    with session_factory() as db:
        ensure_default_policy_version(db, settings)
    metrics = MetricsCollector()
    policy = FailClosedPolicyCoordinator(fail_closed=True)
    audit = AuditCoordinator(settings=settings, policy_coordinator=policy, metrics=metrics)
    ingestion = EventIngestionService(audit_coordinator=audit)
    return engine, session_factory, ingestion


def test_get_call_audit_prevents_torn_read_when_call_ended_commits_mid_query(
    tmp_path: Path,
) -> None:
    """Deterministic reproduction: committing call_ended after SELECT #1 cannot tear the audit."""
    engine, session_factory, ingestion = _build_services(tmp_path)
    try:
        call_id = "consistency-race-001"
        now = datetime.now(UTC)

        with session_factory() as db:
            for seq, ev_type, actor, payload in (
                (0, EventType.USER_UTTERANCE, "user", {"text": "Hello"}),
                (1, EventType.AGENT_UTTERANCE, "agent", {"text": "Hi there"}),
                (2, EventType.CALL_ENDED, "system", {"reason": "completed"}),
            ):
                ingestion.ingest_event(
                    db,
                    EventIngestRequest(
                        external_call_id=call_id,
                        agent_id="voice-agent-retail-01",
                        idempotency_key=f"k-{seq}",
                        sequence_number=seq,
                        event_type=ev_type,
                        actor=actor,
                        occurred_at=now,
                        payload=payload,
                    ),
                )

            # Simulate worker having evaluated seq 0 and seq 1; seq 2 (call_ended) is still PENDING.
            evs = db.scalars(
                select(CallEvent)
                .where(CallEvent.external_call_id == call_id)
                .order_by(CallEvent.sequence_number.asc())
            ).all()
            evs[0].processing_status = ProcessingStatus.EVALUATED.value
            evs[0].event_decision = Decision.ALLOW.value
            evs[1].processing_status = ProcessingStatus.EVALUATED.value
            evs[1].event_decision = Decision.ALLOW.value
            db.commit()

        reader_selects: list[str] = []
        interleaved_commit_fired = False
        in_writer = False

        def _commit_call_ended_after_first_select(
            _conn, _cursor, statement: str, _params, _context, _executemany
        ) -> None:
            nonlocal interleaved_commit_fired, in_writer
            if in_writer:
                return
            if statement.lstrip().upper().startswith("SELECT"):
                reader_selects.append(statement)
                if not interleaved_commit_fired:
                    interleaved_commit_fired = True
                    in_writer = True
                    try:
                        # Separate writer transaction commits seq 2 EVALUATED + CallSession ENDED
                        # immediately after the reader's first SELECT completes. Under the old
                        # multi-SELECT implementation, SELECT #2 would observe seq 2 = EVALUATED
                        # while SELECT #1 had already observed CallSession.status = ACTIVE.
                        with session_factory() as writer:
                            cs = writer.scalar(
                                select(CallSession).where(CallSession.external_call_id == call_id)
                            )
                            ev2 = writer.scalar(
                                select(CallEvent).where(
                                    CallEvent.external_call_id == call_id,
                                    CallEvent.sequence_number == 2,
                                )
                            )
                            assert cs is not None and ev2 is not None
                            ev2.processing_status = ProcessingStatus.EVALUATED.value
                            ev2.event_decision = Decision.ALLOW.value
                            cs.status = "ENDED"
                            cs.ended_at = datetime.now(UTC)
                            writer.commit()
                    finally:
                        in_writer = False

        event.listen(engine, "after_cursor_execute", _commit_call_ended_after_first_select)
        try:
            with session_factory() as reader:
                audit = ingestion.get_call_audit(reader, call_id)
        finally:
            event.remove(engine, "after_cursor_execute", _commit_call_ended_after_first_select)

        assert audit is not None
        # Single-statement snapshot guarantees exactly 1 SELECT and zero cross-statement skew.
        assert len(reader_selects) == 1
        assert interleaved_commit_fired is True
        by_seq = {ev.sequence_number: ev.processing_status for ev in audit.events}
        assert by_seq == {
            0: ProcessingStatus.EVALUATED,
            1: ProcessingStatus.EVALUATED,
            2: ProcessingStatus.PENDING,
        }
        assert audit.status == "ACTIVE"

        # Subsequent read observes the post-commit consistent ENDED + all-EVALUATED snapshot.
        with session_factory() as reader2:
            after = ingestion.get_call_audit(reader2, call_id)
        assert after is not None
        assert after.status == "ENDED"
        assert [ev.processing_status for ev in after.events] == [ProcessingStatus.EVALUATED] * 3
    finally:
        engine.dispose()


def test_get_call_audit_preserves_zero_event_and_missing_calls(tmp_path: Path) -> None:
    """Single-statement LEFT OUTER JOIN must still return zero-event calls and None for missing."""
    engine, session_factory, ingestion = _build_services(tmp_path)
    try:
        with session_factory() as db:
            assert ingestion.get_call_audit(db, "does-not-exist") is None

            empty_session = CallSession(
                external_call_id="empty-call-001",
                agent_id="voice-agent-retail-01",
                highest_decision=Decision.ALLOW.value,
                status="ACTIVE",
            )
            db.add(empty_session)
            db.commit()

            audit = ingestion.get_call_audit(db, "empty-call-001")
            assert audit is not None
            assert audit.external_call_id == "empty-call-001"
            assert audit.status == "ACTIVE"
            assert audit.highest_decision == Decision.ALLOW
            assert audit.events == []
            assert audit.findings == []
    finally:
        engine.dispose()
