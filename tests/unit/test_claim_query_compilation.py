"""Unit tests verifying PostgreSQL QueueClaimer compiled SQL structure."""

import uuid

from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from voiceguard.domain import ProcessingStatus
from voiceguard.worker.claimer import QueueClaimer


def _compile_pg_claim(status: ProcessingStatus, *, skipped: list[uuid.UUID] | None = None) -> str:
    engine = create_engine("sqlite:///:memory:")
    claimer = QueueClaimer(sessionmaker(bind=engine))
    stmt = claimer._build_postgres_claim_stmt(
        status=status,
        skipped_session_ids=skipped or [],
    )
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_pending_claim_sql_uses_event_index_order_lateral_prev_and_skip_locked() -> None:
    sql = _compile_pg_claim(ProcessingStatus.PENDING)
    assert (
        "FROM call_events AS ev_elig JOIN call_sessions "
        "ON call_sessions.id = ev_elig.call_session_id" in sql
    )
    assert "LEFT OUTER JOIN LATERAL" in sql
    assert "ev_prev.processing_status = 'EVALUATED'" in sql
    assert "ev_prev.sequence_number = ev_elig.sequence_number - 1" in sql
    assert "ev_elig.processing_status = 'PENDING'" in sql
    assert "ORDER BY ev_elig.processing_status ASC, ev_elig.created_at ASC" in sql
    assert "LIMIT 1 FOR UPDATE OF call_sessions SKIP LOCKED" in sql
    # Must never fall back to sorting call_sessions.updated_at or correlated COUNT(*)
    assert "ORDER BY call_sessions.updated_at" not in sql
    assert "count(" not in sql.lower()


def test_failed_retry_claim_sql_filters_permanent_and_orders_by_next_retry_at() -> None:
    skip_id = uuid.uuid4()
    sql = _compile_pg_claim(ProcessingStatus.FAILED, skipped=[skip_id])
    assert "ev_elig.processing_status = 'FAILED'" in sql
    assert "ev_elig.retry_count <= 3" in sql
    assert "ev_elig.failure_kind != 'PERMANENT'" in sql
    assert "ev_elig.next_retry_at <= clock_timestamp()" in sql
    assert "ORDER BY ev_elig.processing_status ASC, ev_elig.next_retry_at ASC" in sql
    assert "NOT IN" in sql
    assert "LIMIT 1 FOR UPDATE OF call_sessions SKIP LOCKED" in sql
