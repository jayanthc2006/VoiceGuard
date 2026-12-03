"""Terminal-event (`call_ended`) enforcement and authorization finalization tests.

Run against file-backed SQLite; these assert application-level ordering only, not
PostgreSQL row-lock semantics.  NOT YET EXECUTED.
"""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func

from voiceguard.domain import ProcessingStatus


def _ts(offset: int = 0) -> str:
    return (datetime.now(UTC) - timedelta(seconds=60) + timedelta(seconds=offset)).isoformat()


def _event(
    seq: int,
    *,
    call_id: str,
    event_type: str = "user_utterance",
    actor: str = "user",
    payload: dict | None = None,
    key: str | None = None,
) -> dict:
    return {
        "external_call_id": call_id,
        "agent_id": "voice-agent-t",
        "idempotency_key": key or f"k-{seq}",
        "sequence_number": seq,
        "event_type": event_type,
        "actor": actor,
        "occurred_at": _ts(seq),
        "payload": payload or {"text": f"Turn {seq} normal message"},
    }


def _ended_call(client: TestClient, call_id: str) -> None:
    """Create a contiguous, fully evaluated call terminated at sequence 1."""
    assert client.post("/api/v1/events", json=_event(0, call_id=call_id)).status_code == 201
    resp = client.post(
        "/api/v1/events",
        json=_event(1, call_id=call_id, event_type="call_ended", actor="system",
                    payload={"reason": "completed"}),
    )
    assert resp.status_code == 201
    assert client.get(f"/api/v1/calls/{call_id}/audit").json()["status"] == "ENDED"


# ---------------------------------------------------------------- 1. after ENDED
def test_new_event_after_evaluated_call_ended_returns_409(client: TestClient) -> None:
    _ended_call(client, "term-after-end-1")

    resp = client.post("/api/v1/events", json=_event(2, call_id="term-after-end-1"))
    assert resp.status_code == 409
    assert "ended" in resp.json()["detail"]

    audit = client.get("/api/v1/calls/term-after-end-1/audit").json()
    assert [e["sequence_number"] for e in audit["events"]] == [0, 1]
    assert audit["highest_decision"] == "ALLOW"


def test_second_call_ended_after_ended_returns_409(client: TestClient) -> None:
    _ended_call(client, "term-double-end-1")
    resp = client.post(
        "/api/v1/events",
        json=_event(2, call_id="term-double-end-1", event_type="call_ended", actor="system",
                    payload={"reason": "completed"}),
    )
    assert resp.status_code == 409


# ------------------------------------------- 2. after out-of-order PENDING call_ended
def test_event_after_pending_out_of_order_call_ended_returns_409(client: TestClient) -> None:
    # call_ended arrives first at sequence 3 (out of order) and stays PENDING.
    r3 = client.post(
        "/api/v1/events",
        json=_event(3, call_id="term-pending-end-1", event_type="call_ended", actor="system",
                    payload={"reason": "completed"}),
    )
    assert r3.status_code == 201
    assert r3.json()["processing_status"] == ProcessingStatus.PENDING.value

    # Anything after the reserved terminal sequence is rejected.
    late = client.post("/api/v1/events", json=_event(4, call_id="term-pending-end-1"))
    assert late.status_code == 409
    assert "terminal call_ended" in late.json()["detail"]

    audit = client.get("/api/v1/calls/term-pending-end-1/audit").json()
    assert [e["sequence_number"] for e in audit["events"]] == [3]


# ------------------------------------------- 3. earlier missing sequence can arrive
def test_missing_earlier_sequence_still_accepted_before_pending_call_ended(
    client: TestClient,
) -> None:
    call_id = "term-gap-drain-1"
    r3 = client.post(
        "/api/v1/events",
        json=_event(3, call_id=call_id, event_type="call_ended", actor="system",
                    payload={"reason": "completed"}),
    )
    assert r3.status_code == 201
    assert r3.json()["processing_status"] == ProcessingStatus.PENDING.value

    # Earlier sequences are below the terminal sequence and must remain insertable.
    for seq in (0, 1, 2):
        resp = client.post("/api/v1/events", json=_event(seq, call_id=call_id))
        assert resp.status_code == 201

    audit = client.get(f"/api/v1/calls/{call_id}/audit").json()
    assert [e["sequence_number"] for e in audit["events"]] == [0, 1, 2, 3]
    assert all(e["processing_status"] == "EVALUATED" for e in audit["events"])
    assert audit["status"] == "ENDED"


def test_call_ended_rejected_behind_greater_stored_sequence(client: TestClient) -> None:
    call_id = "term-behind-1"
    # Sequence 2 is stored first; a call_ended at 1 would be behind it.
    assert client.post("/api/v1/events", json=_event(2, call_id=call_id)).status_code == 201
    resp = client.post(
        "/api/v1/events",
        json=_event(1, call_id=call_id, event_type="call_ended", actor="system",
                    payload={"reason": "completed"}),
    )
    assert resp.status_code == 409
    assert "behind stored sequence" in resp.json()["detail"]


# --------------------------------------------------- 4. replay after termination
def test_idempotent_replay_still_valid_after_call_terminated(client: TestClient) -> None:
    _ended_call(client, "term-replay-1")

    replay = client.post(
        "/api/v1/events",
        json=_event(0, call_id="term-replay-1"),
    )
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["processing_status"] == ProcessingStatus.EVALUATED.value

    replay_end = client.post(
        "/api/v1/events",
        json=_event(1, call_id="term-replay-1", event_type="call_ended", actor="system",
                    payload={"reason": "completed"}),
    )
    assert replay_end.status_code == 200
    assert replay_end.json()["idempotent_replay"] is True

    audit = client.get("/api/v1/calls/term-replay-1/audit").json()
    assert [e["sequence_number"] for e in audit["events"]] == [0, 1]


# ------------------------------------- 5. authorization terminal-event defense
def test_event_persisted_after_terminal_event_prevents_final_authorization(
    client: TestClient,
) -> None:
    """Defense in depth: a stored event above the call_ended forces UNDECIDED.

    Ingestion now rejects such events, so this test writes one directly through the
    session factory to prove the authorization predicate itself refuses to finalise.
    """
    from sqlalchemy import select

    from voiceguard.db.models import CallEvent

    call_id = "term-authz-1"
    _ended_call(client, call_id)

    with client.app.state.session_factory() as session:
        session_row = session.scalar(
            select(CallEvent.call_session_id).where(CallEvent.external_call_id == call_id)
        )
        session.add(
            CallEvent(
                call_session_id=session_row,
                external_call_id=call_id,
                idempotency_key="forced-after-terminal",
                sequence_number=2,
                event_type="user_utterance",
                actor="user",
                payload_json={"text": "Injected after call_ended"},
                payload_sha256="0" * 64,
                occurred_at=datetime.now(UTC),
                processing_status=ProcessingStatus.EVALUATED.value,
                event_decision="ALLOW",
            )
        )
        session.commit()

    resp = client.post(f"/api/v1/calls/{call_id}/reconcile")
    assert resp.status_code == 200
    body = resp.json()
    # Everything is EVALUATED and contiguous 0..2 and the call is ENDED, but the
    # highest-sequence event is not the call_ended -> never reported as final ALLOW.
    assert body["events_evaluated"] == 3
    assert body["call_decision"] == "ALLOW"
    assert body["authorization"] == "UNDECIDED"


# ---------------------------------------------------------------- 6. retry vs terminal
def _mark_failed(client: TestClient, call_id: str, sequence: int) -> None:
    """Force a stored event into FAILED without going through evaluation."""
    from sqlalchemy import select

    from voiceguard.db.models import CallEvent

    with client.app.state.session_factory() as session:
        event = session.scalar(
            select(CallEvent).where(
                CallEvent.external_call_id == call_id,
                CallEvent.sequence_number == sequence,
            )
        )
        assert event is not None
        event.processing_status = ProcessingStatus.FAILED.value
        event.retry_count = 0
        event.last_error = "forced failure for retry test"
        session.commit()


def test_retry_does_not_reopen_call_after_terminal_event(client: TestClient) -> None:
    """A FAILED event at/after a stored call_ended is never retried into EVALUATED.

    Ingestion refuses to create an event above a stored `call_ended`, so this writes
    the FAILED row directly to prove `retry_failed_events` itself refuses to reopen a
    finished call. The row stays FAILED and the terminal decision is untouched.
    """
    from sqlalchemy import select

    from voiceguard.db.models import AuditFinding, CallEvent

    call_id = "retry-terminal-1"
    _ended_call(client, call_id)  # seq 0 evaluated, seq 1 call_ended evaluated

    with client.app.state.session_factory() as session:
        session_row = session.scalar(
            select(CallEvent.call_session_id).where(CallEvent.external_call_id == call_id)
        )
        session.add(
            CallEvent(
                call_session_id=session_row,
                external_call_id=call_id,
                idempotency_key="failed-after-terminal",
                sequence_number=2,
                event_type="user_utterance",
                actor="user",
                payload_json={"text": "straggler"},
                payload_sha256="1" * 64,
                occurred_at=datetime.now(UTC),
                processing_status=ProcessingStatus.FAILED.value,
                retry_count=0,
                last_error="forced",
            )
        )
        session.commit()

    retry = client.post("/api/v1/events/retry-failed")
    assert retry.status_code == 200
    assert retry.json()["recovered_events"] == 0

    with client.app.state.session_factory() as session:
        straggler = session.scalar(
            select(CallEvent).where(
                CallEvent.external_call_id == call_id,
                CallEvent.sequence_number == 2,
            )
        )
        assert straggler is not None
        assert straggler.processing_status == ProcessingStatus.FAILED.value
        assert straggler.retry_count == 0
        # No new findings were created by the refused retry.
        assert (
            session.scalar(
                select(func.count(AuditFinding.id)).where(
                    AuditFinding.call_event_id == straggler.id
                )
            )
            == 0
        )

    audit = client.get(f"/api/v1/calls/{call_id}/audit").json()
    assert audit["status"] == "ENDED"
    assert audit["highest_decision"] == "ALLOW"
    assert [e["processing_status"] for e in audit["events"]] == ["EVALUATED", "EVALUATED", "FAILED"]


def test_retry_still_recovers_failed_event_before_terminal(client: TestClient) -> None:
    """The terminal guard must not block legitimate retries below the terminal sequence.

    Rewinds seq 1 from EVALUATED to FAILED (a realistic transient-failure shape: the
    event was accepted, then a downstream re-evaluation failed) and asserts the retry
    path still recovers it. This is the direct test of `_is_after_terminal_event`
    returning False for an event below the stored `call_ended`.
    """
    call_id = "retry-preterm-1"
    assert client.post("/api/v1/events", json=_event(0, call_id=call_id)).status_code == 201
    assert (
        client.post(
            "/api/v1/events",
            json=_event(1, call_id=call_id, event_type="call_ended", actor="system",
                        payload={"reason": "completed"}),
        ).status_code
        == 201
    )
    _mark_failed(client, call_id, 1)

    retry = client.post("/api/v1/events/retry-failed")
    assert retry.status_code == 200
    assert retry.json()["recovered_events"] == 1

    audit = client.get(f"/api/v1/calls/{call_id}/audit").json()
    assert all(e["processing_status"] == "EVALUATED" for e in audit["events"])
    assert audit["status"] == "ENDED"
