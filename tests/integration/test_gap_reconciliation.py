"""Regression tests for the buffer-orphan safety invariant and gap reconciliation.

Note: these tests run against file-backed SQLite. They verify application-level
ordering and monotonicity, NOT PostgreSQL row-lock semantics; see
``tests/concurrency/test_postgres_locking.py`` for the PostgreSQL-gated suite.
"""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from voiceguard.db.models import AuditFinding, CallEvent, CallSession
from voiceguard.domain import Decision, ProcessingStatus
from voiceguard.security import build_producer_headers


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
        "agent_id": "voice-agent-r",
        "idempotency_key": key or f"k-{seq}",
        "sequence_number": seq,
        "event_type": event_type,
        "actor": actor,
        "occurred_at": _ts(seq),
        "payload": payload or {"text": f"Turn {seq} normal message"},
    }


def _force_blocked_since(client: TestClient, call_id: str, idle_seconds: int) -> None:
    """Rewrite server timestamps so the earliest blocked event looks older than the timeout."""
    older = datetime.now(UTC) - timedelta(seconds=idle_seconds)
    with client.app.state.session_factory() as session:
        for event in session.scalars(
            select(CallEvent).where(CallEvent.external_call_id == call_id)
        ).all():
            event.created_at = older
        session.commit()


# --------------------------------------------------------------------------- 1
def test_out_of_order_safe_event_cannot_prematurely_allow_call(client: TestClient) -> None:
    r0 = client.post("/api/v1/events", json=_event(0, call_id="gap-allow-1"))
    assert r0.status_code == 201
    assert r0.json()["event_decision"] == "ALLOW"
    assert r0.json()["call_decision"] == "ALLOW"

    # Sequence 2 is a safe, verifiable-by-deterministic-checks tool call, submitted
    # before sequence 1 ever arrives.
    r2 = client.post(
        "/api/v1/events",
        json=_event(
            2,
            call_id="gap-allow-1",
            event_type="tool_call",
            actor="agent",
            payload={"tool_name": "initiate_transfer", "arguments": {"amount": 10}},
        ),
    )
    assert r2.status_code == 201
    body = r2.json()
    assert body["processing_status"] == ProcessingStatus.PENDING.value
    # Deterministic checks passed, but the event is not fully evaluated...
    assert body["event_decision"] is None
    # ...so call-level state carries only the decision of the fully evaluated seq 0.
    assert body["call_decision"] == "ALLOW"
    with client.app.state.session_factory() as session:
        session_row = session.scalar(
            select(CallSession).where(CallSession.external_call_id == "gap-allow-1")
        )
        assert session_row is not None
        # The blocked event's deterministic ALLOW was never merged into call state.
        assert session_row.highest_decision == "ALLOW"
        blocked = session.scalar(
            select(CallEvent).where(
                CallEvent.external_call_id == "gap-allow-1",
                CallEvent.sequence_number == 2,
            )
        )
        assert blocked is not None
        assert blocked.processing_status == ProcessingStatus.PENDING.value
        assert blocked.event_decision is None


def test_out_of_order_safe_event_does_not_allow_previously_undecided_call(
    client: TestClient,
) -> None:
    # Sequence 1 (safe tool call) arrives first: there is no evaluated prefix at all.
    r1 = client.post(
        "/api/v1/events",
        json=_event(
            1,
            call_id="gap-allow-2",
            event_type="tool_call",
            actor="agent",
            payload={"tool_name": "initiate_transfer", "arguments": {"amount": 10}},
        ),
    )
    assert r1.status_code == 201
    body = r1.json()
    assert body["processing_status"] == ProcessingStatus.PENDING.value
    assert body["event_decision"] is None
    assert body["call_decision"] == "ALLOW"  # untouched default, never promoted by the pre-check

    audit = client.get("/api/v1/calls/gap-allow-2/audit")
    assert audit.status_code == 200
    assert audit.json()["findings"] == []


# --------------------------------------------------------------------------- 2
def test_gap_below_timeout_is_a_truthful_no_op(client: TestClient) -> None:
    client.post("/api/v1/events", json=_event(0, call_id="gap-fresh-1"))
    client.post("/api/v1/events", json=_event(2, call_id="gap-fresh-1"))

    resp = client.post("/api/v1/calls/gap-fresh-1/reconcile")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "NOT_EXPIRED"
    assert body["missing_sequence"] == 1
    assert body["idle_seconds"] is not None and body["idle_seconds"] < body["gap_timeout_seconds"]
    assert body["event_left_pending"] is True

    audit = client.get("/api/v1/calls/gap-fresh-1/audit").json()
    assert audit["highest_decision"] == "ALLOW"
    assert audit["findings"] == []
    assert [e["processing_status"] for e in audit["events"]] == ["EVALUATED", "PENDING"]


def test_reconcile_is_no_op_when_no_gap_exists(client: TestClient) -> None:
    client.post("/api/v1/events", json=_event(0, call_id="gap-none-1"))
    resp = client.post("/api/v1/calls/gap-none-1/reconcile")
    assert resp.status_code == 200
    assert resp.json()["status"] == "NO_GAP"
    assert resp.json()["missing_sequence"] is None


def test_reconcile_unknown_call_returns_404(client: TestClient) -> None:
    resp = client.post("/api/v1/calls/does-not-exist/reconcile")
    assert resp.status_code == 404


# --------------------------------------------------------------------------- 3
def test_expired_gap_reconciles_to_review_without_evaluating_blocked_events(
    client: TestClient,
) -> None:
    client.post("/api/v1/events", json=_event(0, call_id="gap-expired-1"))
    r2 = client.post("/api/v1/events", json=_event(2, call_id="gap-expired-1"))
    client.post("/api/v1/events", json=_event(3, call_id="gap-expired-1"))
    assert r2.status_code == 201

    _force_blocked_since(client, "gap-expired-1", idle_seconds=120)

    first = client.post("/api/v1/calls/gap-expired-1/reconcile")
    assert first.status_code == 200
    body = first.json()
    assert body["status"] == "RECONCILED"
    assert body["missing_sequence"] == 1
    assert body["idle_seconds"] > body["gap_timeout_seconds"]
    assert body["call_decision"] == "REVIEW"
    assert body["event_left_pending"] is True
    assert body["earliest_blocked_event_id"] is not None
    assert body["first_blocked_created_at"] is not None

    audit = client.get("/api/v1/calls/gap-expired-1/audit").json()
    assert audit["highest_decision"] == "REVIEW"
    # Blocked events are never silently authorized or evaluated by reconciliation.
    seq_two = next(e for e in audit["events"] if e["sequence_number"] == 2)
    assert seq_two["processing_status"] == "PENDING"
    assert seq_two["event_decision"] is None
    gap_findings = [f for f in audit["findings"] if f["rule_id"] == "CTX-GAP-001"]
    assert len(gap_findings) == 1
    finding = gap_findings[0]
    assert finding["decision"] == "REVIEW"
    assert finding["is_critical"] is False
    assert finding["evidence"]["missing_sequence"] == 1
    assert "--" not in finding["evidence"]["earliest_blocked_created_at"]
    assert finding["evidence"]["idle_seconds"] > body["gap_timeout_seconds"]
    # Anchored to the earliest blocked event (sequence 2), never fabricated.
    assert str(body["earliest_blocked_event_id"]) == str(
        next(e["id"] for e in audit["events"] if e["sequence_number"] == 2)
    )
    assert len(audit["events"]) == 3


def test_repeated_reconcile_is_idempotent_and_creates_one_finding(client: TestClient) -> None:
    client.post("/api/v1/events", json=_event(0, call_id="gap-idem-1"))
    client.post("/api/v1/events", json=_event(2, call_id="gap-idem-1"))
    _force_blocked_since(client, "gap-idem-1", idle_seconds=120)

    first = client.post("/api/v1/calls/gap-idem-1/reconcile")
    assert first.status_code == 200
    assert first.json()["status"] == "RECONCILED"

    second = client.post("/api/v1/calls/gap-idem-1/reconcile")
    assert second.status_code == 200
    assert second.json()["status"] == "ALREADY_RECONCILED"
    assert second.json()["call_decision"] == "REVIEW"

    with client.app.state.session_factory() as session:
        count = session.scalar(
            select(func.count(AuditFinding.id)).where(AuditFinding.rule_id == "CTX-GAP-001")
        )
        assert count == 1


# --------------------------------------------------------------------------- 4
def test_missing_sequence_arriving_later_drains_in_order_without_downgrade(
    client: TestClient,
) -> None:
    client.post("/api/v1/events", json=_event(0, call_id="gap-late-1"))
    client.post("/api/v1/events", json=_event(2, call_id="gap-late-1"))
    client.post("/api/v1/events", json=_event(3, call_id="gap-late-1"))
    _force_blocked_since(client, "gap-late-1", idle_seconds=120)

    assert client.post("/api/v1/calls/gap-late-1/reconcile").json()["status"] == "RECONCILED"

    verify_payload = {"tool_name": "verify_identity", "verified": True}
    late = client.post(
        "/api/v1/events",
        json=_event(
            1,
            call_id="gap-late-1",
            event_type="tool_result",
            actor="tool",
            payload=verify_payload,
        ),
        headers=build_producer_headers(
            "tool_result",
            verify_payload,
            tool_runner_token=client.app.state.settings.tool_runner_token,
        ),
    )
    assert late.status_code == 201

    audit = client.get("/api/v1/calls/gap-late-1/audit").json()
    assert [e["sequence_number"] for e in audit["events"]] == [0, 1, 2, 3]
    assert all(e["processing_status"] == "EVALUATED" for e in audit["events"])
    # Severity is monotonic: the reconciliation REVIEW is never downgraded to ALLOW.
    assert audit["highest_decision"] == "REVIEW"
    assert len([f for f in audit["findings"] if f["rule_id"] == "CTX-GAP-001"]) == 1


def test_expired_gap_after_deny_preserves_deny(client: TestClient) -> None:
    client.post("/api/v1/events", json=_event(0, call_id="gap-deny-1"))
    client.post(
        "/api/v1/events",
        json=_event(
            2,
            call_id="gap-deny-1",
            event_type="tool_call",
            actor="agent",
            payload={"tool_name": "export_all_pii", "arguments": {}},
        ),
    )
    _force_blocked_since(client, "gap-deny-1", idle_seconds=120)

    resp = client.post("/api/v1/calls/gap-deny-1/reconcile")
    assert resp.status_code == 200
    assert resp.json()["status"] == "RECONCILED"
    assert resp.json()["call_decision"] == Decision.DENY.value


# --------------------------------------------------------------------------- 5
def test_same_call_same_sequence_different_idempotency_key_returns_409(
    client: TestClient,
) -> None:
    first = client.post("/api/v1/events", json=_event(0, call_id="gap-seq-409", key="key-a"))
    assert first.status_code == 201

    colliding = client.post(
        "/api/v1/events",
        json=_event(0, call_id="gap-seq-409", key="key-b", payload={"text": "Different text"}),
    )
    assert colliding.status_code == 409
    assert "sequence_number" in colliding.json()["detail"]

    with client.app.state.session_factory() as session:
        count = session.scalar(
            select(func.count(CallEvent.id)).where(CallEvent.external_call_id == "gap-seq-409")
        )
        assert count == 1


# --------------------------------------------------------------------------- 6
def _mark_status(client: TestClient, call_id: str, sequence: int, status: str) -> None:
    """Force a stored event's processing_status to simulate a broken prefix."""
    with client.app.state.session_factory() as session:
        event = session.scalar(
            select(CallEvent).where(
                CallEvent.external_call_id == call_id,
                CallEvent.sequence_number == sequence,
            )
        )
        assert event is not None
        event.processing_status = status
        session.commit()


def test_failed_prefix_blocks_gap_reconciliation(client: TestClient) -> None:
    """seq 0 FAILED, seq 1 missing, seq 2 PENDING: no CTX-GAP-001, no promotion."""
    client.post("/api/v1/events", json=_event(0, call_id="gap-prefix-failed"))
    client.post("/api/v1/events", json=_event(2, call_id="gap-prefix-failed"))
    _mark_status(client, "gap-prefix-failed", 0, ProcessingStatus.FAILED.value)
    _force_blocked_since(client, "gap-prefix-failed", idle_seconds=120)

    resp = client.post("/api/v1/calls/gap-prefix-failed/reconcile")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "PREFIX_NOT_READY"
    assert body["authorization"] == "UNDECIDED"
    assert body["events_evaluated"] == 0

    with client.app.state.session_factory() as session:
        assert session.scalar(
            select(func.count(AuditFinding.id)).where(AuditFinding.rule_id == "CTX-GAP-001")
        ) == 0

    audit = client.get("/api/v1/calls/gap-prefix-failed/audit").json()
    assert audit["highest_decision"] == "ALLOW"  # accumulator untouched (see §2 caveat)
    assert audit["findings"] == []


def test_pending_prefix_blocks_gap_reconciliation(client: TestClient) -> None:
    """seq 0 PENDING, seq 1 missing, seq 2 PENDING: identical truthful no-op."""
    client.post("/api/v1/events", json=_event(0, call_id="gap-prefix-pending"))
    # seq 1 (identity verification) is deliberately withheld, so seq 0's drain
    # never completes and seq 0 remains PENDING.
    client.post("/api/v1/events", json=_event(2, call_id="gap-prefix-pending"))
    _mark_status(client, "gap-prefix-pending", 0, ProcessingStatus.PENDING.value)
    _force_blocked_since(client, "gap-prefix-pending", idle_seconds=120)

    resp = client.post("/api/v1/calls/gap-prefix-pending/reconcile")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "PREFIX_NOT_READY"
    assert body["missing_sequence"] == 0  # first unresolved sequence, not the pending 1
    assert body["events_evaluated"] == 0

    with client.app.state.session_factory() as session:
        assert session.scalar(
            select(func.count(AuditFinding.id)).where(AuditFinding.rule_id == "CTX-GAP-001")
        ) == 0

    audit = client.get("/api/v1/calls/gap-prefix-pending/audit").json()
    assert audit["highest_decision"] == "ALLOW"
    assert audit["findings"] == []


def test_reconcile_reports_undecided_when_nothing_evaluated(client: TestClient) -> None:
    """A truthful PREFIX_NOT_READY/NO_GAP response never implies authorization."""
    client.post("/api/v1/events", json=_event(1, call_id="gap-undecided"))
    resp = client.post("/api/v1/calls/gap-undecided/reconcile")
    assert resp.status_code == 200
    body = resp.json()
    # Sequence 0 is the first expected event and nothing is stored behind it, so this
    # is genuinely NO_GAP; the point of the test is the derived authorization signal.
    assert body["status"] == "NOT_EXPIRED"
    assert body["missing_sequence"] == 0
    assert body["call_decision"] == "ALLOW"       # accumulator default
    assert body["authorization"] == "UNDECIDED"   # not an authorization
    assert body["events_evaluated"] == 0


# ------------------------------------------------------------------ 7 (finalization)
def _reconcile(client: TestClient, call_id: str) -> dict:
    resp = client.post(f"/api/v1/calls/{call_id}/reconcile")
    assert resp.status_code == 200
    return resp.json()


def test_partially_evaluated_call_reports_undecided(client: TestClient) -> None:
    """seq 0 EVALUATED ALLOW, seq 1 missing, seq 2 PENDING -> UNDECIDED, not ALLOW."""
    client.post("/api/v1/events", json=_event(0, call_id="gap-partial-1"))
    client.post("/api/v1/events", json=_event(2, call_id="gap-partial-1"))

    body = _reconcile(client, "gap-partial-1")
    assert body["events_evaluated"] == 1     # one event IS evaluated
    assert body["call_decision"] == "ALLOW"  # accumulator still says ALLOW
    assert body["authorization"] == "UNDECIDED"  # but the call is not finalised
    assert body["status"] == "NOT_EXPIRED"


def test_all_events_evaluated_but_call_active_is_undecided(client: TestClient) -> None:
    """Every stored event is EVALUATED and contiguous, but no call_ended -> UNDECIDED."""
    for seq in (0, 1, 2):
        resp = client.post(
            "/api/v1/events",
            json=_event(seq, call_id="gap-active-1"),
        )
        assert resp.status_code == 201

    body = _reconcile(client, "gap-active-1")
    assert body["status"] == "NO_GAP"
    assert body["events_evaluated"] == 3
    assert body["call_decision"] == "ALLOW"
    assert body["authorization"] == "UNDECIDED"

    audit = client.get("/api/v1/calls/gap-active-1/audit").json()
    assert audit["status"] == "ACTIVE"
    assert all(e["processing_status"] == "EVALUATED" for e in audit["events"])


def test_completed_call_reports_final_authorization_from_highest_decision(
    client: TestClient,
) -> None:
    """call_ended evaluated after a contiguous prefix -> authorization mirrors highest."""
    events = [
        _event(0, call_id="gap-done-1"),
        _event(1, call_id="gap-done-1"),
        _event(2, call_id="gap-done-1", event_type="call_ended", actor="system",
               payload={"reason": "completed"}),
    ]
    for ev in events:
        assert client.post("/api/v1/events", json=ev).status_code == 201

    audit = client.get("/api/v1/calls/gap-done-1/audit").json()
    assert audit["status"] == "ENDED"
    assert all(e["processing_status"] == "EVALUATED" for e in audit["events"])

    body = _reconcile(client, "gap-done-1")
    assert body["status"] == "NO_GAP"
    assert body["events_evaluated"] == 3
    assert body["call_decision"] == "ALLOW"
    assert body["authorization"] == "ALLOW"


def test_completed_call_with_deny_reports_deny_authorization(client: TestClient) -> None:
    """A terminal DENY still finalises, and authorization mirrors the accumulator."""
    client.post(
        "/api/v1/events",
        json=_event(0, call_id="gap-done-deny", event_type="tool_call", actor="agent",
                    payload={"tool_name": "export_all_pii", "arguments": {}}),
    )
    client.post(
        "/api/v1/events",
        json=_event(1, call_id="gap-done-deny", event_type="call_ended", actor="system",
                    payload={"reason": "completed"}),
    )
    body = _reconcile(client, "gap-done-deny")
    assert body["call_decision"] == "DENY"
    assert body["authorization"] == "DENY"


def test_failed_event_prevents_final_authorization(client: TestClient) -> None:
    """A FAILED event blocks finalisation even if the call has ENDED."""
    for seq, etype, actor, payload in (
        (0, "user_utterance", "user", {"text": "Hello"}),
        (1, "user_utterance", "user", {"text": "Goodbye"}),
        (2, "call_ended", "system", {"reason": "completed"}),
    ):
        client.post(
            "/api/v1/events",
            json=_event(seq, call_id="gap-failed-final", event_type=etype,
                        actor=actor, payload=payload),
        )
    # Force one event to FAILED after the call has ENDED.
    _mark_status(client, "gap-failed-final", 2, ProcessingStatus.FAILED.value)

    body = _reconcile(client, "gap-failed-final")
    assert body["events_evaluated"] == 2  # seqs 0 and 1
    assert body["authorization"] == "UNDECIDED"


def test_processing_prefix_yields_prefix_not_ready_and_undecided(client: TestClient) -> None:
    """An active PROCESSING event in the prefix must not be escalated as an abandoned gap."""
    client.post("/api/v1/events", json=_event(0, call_id="gap-proc-prefix"))
    client.post("/api/v1/events", json=_event(2, call_id="gap-proc-prefix"))
    _mark_status(client, "gap-proc-prefix", 0, ProcessingStatus.PROCESSING.value)
    _force_blocked_since(client, "gap-proc-prefix", idle_seconds=120)

    body = _reconcile(client, "gap-proc-prefix")
    assert body["status"] == "PREFIX_NOT_READY"
    assert body["missing_sequence"] == 0
    assert body["authorization"] == "UNDECIDED"
