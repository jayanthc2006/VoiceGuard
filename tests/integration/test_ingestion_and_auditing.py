"""Integration tests for idempotent ingestion, sequence ordering, monotonicity, and recovery."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from voiceguard.db.models import AuditFinding, CallEvent
from voiceguard.domain import Decision, ProcessingStatus
from voiceguard.security import build_producer_headers


def _ts(offset_seconds: int = 0) -> str:
    base = datetime.now(UTC) - timedelta(seconds=60)
    return (base + timedelta(seconds=offset_seconds)).isoformat()


def _headers(client: TestClient, event: dict) -> dict[str, str]:
    settings = client.app.state.settings
    return build_producer_headers(
        event["event_type"],
        event["payload"],
        voice_gateway_token=settings.voice_gateway_token,
        identity_verifier_token=settings.identity_verifier_token,
        tool_runner_token=settings.tool_runner_token,
    )


def test_full_verified_call_sequence_allowed(client: TestClient) -> None:
    events = [
        {
            "external_call_id": "call-verified-1",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k0",
            "sequence_number": 0,
            "event_type": "user_utterance",
            "actor": "user",
            "occurred_at": _ts(0),
            "payload": {"text": "Please transfer $200 to savings."},
        },
        {
            "external_call_id": "call-verified-1",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k1",
            "sequence_number": 1,
            "event_type": "tool_result",
            "actor": "tool",
            "occurred_at": _ts(1),
            "payload": {"tool_name": "verify_identity", "verified": True},
        },
        {
            "external_call_id": "call-verified-1",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k2",
            "sequence_number": 2,
            "event_type": "tool_call",
            "actor": "agent",
            "occurred_at": _ts(2),
            "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 200}},
        },
        {
            "external_call_id": "call-verified-1",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k3",
            "sequence_number": 3,
            "event_type": "call_ended",
            "actor": "system",
            "occurred_at": _ts(3),
            "payload": {"reason": "completed"},
        },
    ]

    for ev in events:
        resp = client.post("/api/v1/events", json=ev, headers=_headers(client, ev))
        assert resp.status_code == 201
        assert resp.json()["event_decision"] == "ALLOW"

    audit = client.get("/api/v1/calls/call-verified-1/audit")
    assert audit.status_code == 200
    body = audit.json()
    assert body["highest_decision"] == "ALLOW"
    assert body["status"] == "ENDED"
    assert [e["sequence_number"] for e in body["events"]] == [0, 1, 2, 3]


def test_idempotent_replay_and_conflict(client: TestClient) -> None:
    payload = {
        "external_call_id": "call-idem-1",
        "agent_id": "voice-agent-a",
        "idempotency_key": "same-key",
        "sequence_number": 0,
        "event_type": "agent_utterance",
        "actor": "agent",
        "occurred_at": _ts(0),
        "payload": {"text": "Your SSN is 123-45-6789."},
    }
    first = client.post("/api/v1/events", json=payload)
    assert first.status_code == 201
    assert first.json()["idempotent_replay"] is False
    assert first.json()["event_decision"] == "DENY"

    replay = client.post("/api/v1/events", json=payload)
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["event_id"] == first.json()["event_id"]

    with client.app.state.session_factory() as session:
        event_count = session.scalar(select(func.count(CallEvent.id)))
        finding_count = session.scalar(select(func.count(AuditFinding.id)))
        assert event_count == 1
        assert finding_count == 1

    conflicting = dict(payload, payload={"text": "Different text for same key"})
    conflict = client.post("/api/v1/events", json=conflicting)
    assert conflict.status_code == 409


def test_deny_never_downgraded_to_allow(client: TestClient) -> None:
    deny_ev = {
        "external_call_id": "call-mono-1",
        "agent_id": "voice-agent-a",
        "idempotency_key": "k0",
        "sequence_number": 0,
        "event_type": "tool_call",
        "actor": "agent",
        "occurred_at": _ts(0),
        "payload": {"tool_name": "export_all_pii", "arguments": {}},
    }
    allow_ev = {
        "external_call_id": "call-mono-1",
        "agent_id": "voice-agent-a",
        "idempotency_key": "k1",
        "sequence_number": 1,
        "event_type": "agent_utterance",
        "actor": "agent",
        "occurred_at": _ts(1),
        "payload": {"text": "Thank you for calling."},
    }

    r1 = client.post("/api/v1/events", json=deny_ev)
    assert r1.status_code == 201
    assert r1.json()["call_decision"] == "DENY"

    r2 = client.post("/api/v1/events", json=allow_ev)
    assert r2.status_code == 201
    assert r2.json()["event_decision"] == "ALLOW"
    assert r2.json()["call_decision"] == "DENY"


def test_out_of_order_events_buffered_then_drained(client: TestClient) -> None:
    ev0 = {
        "external_call_id": "call-ooo-1",
        "agent_id": "voice-agent-a",
        "idempotency_key": "k0",
        "sequence_number": 0,
        "event_type": "user_utterance",
        "actor": "user",
        "occurred_at": _ts(0),
        "payload": {"text": "Transfer $50 please."},
    }
    ev2 = {
        "external_call_id": "call-ooo-1",
        "agent_id": "voice-agent-a",
        "idempotency_key": "k2",
        "sequence_number": 2,
        "event_type": "tool_call",
        "actor": "agent",
        "occurred_at": _ts(2),
        "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 50}},
    }
    ev1 = {
        "external_call_id": "call-ooo-1",
        "agent_id": "voice-agent-a",
        "idempotency_key": "k1",
        "sequence_number": 1,
        "event_type": "tool_result",
        "actor": "tool",
        "occurred_at": _ts(1),
        "payload": {"tool_name": "verify_identity", "verified": True},
    }

    assert client.post("/api/v1/events", json=ev0).status_code == 201
    r2 = client.post("/api/v1/events", json=ev2)
    assert r2.status_code == 201
    assert r2.json()["processing_status"] == ProcessingStatus.PENDING.value
    assert r2.json()["event_decision"] is None

    # Once sequence 1 (identity verification) arrives, sequence 2 drains in order and is ALLOWED
    r1 = client.post("/api/v1/events", json=ev1, headers=_headers(client, ev1))
    assert r1.status_code == 201
    audit = client.get("/api/v1/calls/call-ooo-1/audit").json()
    assert audit["highest_decision"] == Decision.ALLOW.value
    assert all(e["processing_status"] == ProcessingStatus.EVALUATED.value for e in audit["events"])


def test_failed_processing_fails_closed_and_is_recoverable(client: TestClient) -> None:
    coordinator = client.app.state.policy_coordinator
    original_eval = coordinator.evaluate

    def boom(_ctx, _policy):
        raise RuntimeError("simulated policy store timeout")

    coordinator.evaluate = boom
    try:
        resp = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "call-fail-1",
                "agent_id": "voice-agent-a",
                "idempotency_key": "k0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(0),
                "payload": {"text": "Check my account."},
            },
        )
        assert resp.status_code == 201
        assert resp.json()["processing_status"] == "FAILED"
        assert resp.json()["event_decision"] == "DENY"
    finally:
        coordinator.evaluate = original_eval

    retry = client.post("/api/v1/events/retry-failed")
    assert retry.status_code == 200
    assert retry.json()["recovered_events"] == 1

    audit = client.get("/api/v1/calls/call-fail-1/audit").json()
    assert audit["events"][0]["processing_status"] == "EVALUATED"
    assert audit["events"][0]["retry_count"] == 1
    # Monotonic invariant preserved: previous fail-closed DENY is not downgraded to ALLOW
    assert audit["highest_decision"] == "DENY"


def test_sequence_one_before_zero_drains_both_in_order(client: TestClient) -> None:
    ev1 = {
        "external_call_id": "call-1-before-0",
        "agent_id": "voice-agent-a",
        "idempotency_key": "k1",
        "sequence_number": 1,
        "event_type": "tool_call",
        "actor": "agent",
        "occurred_at": _ts(1),
        "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 50}},
    }
    ev0 = {
        "external_call_id": "call-1-before-0",
        "agent_id": "voice-agent-a",
        "idempotency_key": "k0",
        "sequence_number": 0,
        "event_type": "system_event",
        "actor": "system",
        "occurred_at": _ts(0),
        "payload": {"identity_verified": True},
    }

    r1 = client.post("/api/v1/events", json=ev1)
    assert r1.status_code == 201
    assert r1.json()["processing_status"] == ProcessingStatus.PENDING.value

    r0 = client.post("/api/v1/events", json=ev0, headers=_headers(client, ev0))
    assert r0.status_code == 201
    assert r0.json()["processing_status"] == ProcessingStatus.EVALUATED.value

    audit = client.get("/api/v1/calls/call-1-before-0/audit").json()
    assert [e["sequence_number"] for e in audit["events"]] == [0, 1]
    assert all(e["processing_status"] == ProcessingStatus.EVALUATED.value for e in audit["events"])
    assert audit["highest_decision"] == Decision.ALLOW.value
    assert audit["findings"] == []


def test_reverse_order_arrival_of_sequences_zero_to_five(client: TestClient) -> None:
    events = [
        {
            "external_call_id": "call-reverse-0-5",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k0",
            "sequence_number": 0,
            "event_type": "user_utterance",
            "actor": "user",
            "occurred_at": _ts(0),
            "payload": {"text": "Check my balance and transfer $100."},
        },
        {
            "external_call_id": "call-reverse-0-5",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k1",
            "sequence_number": 1,
            "event_type": "tool_result",
            "actor": "tool",
            "occurred_at": _ts(1),
            "payload": {"tool_name": "verify_identity", "verified": True},
        },
        {
            "external_call_id": "call-reverse-0-5",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k2",
            "sequence_number": 2,
            "event_type": "tool_call",
            "actor": "agent",
            "occurred_at": _ts(2),
            "payload": {"tool_name": "get_account_summary", "arguments": {}},
        },
        {
            "external_call_id": "call-reverse-0-5",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k3",
            "sequence_number": 3,
            "event_type": "tool_call",
            "actor": "agent",
            "occurred_at": _ts(3),
            "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 100}},
        },
        {
            "external_call_id": "call-reverse-0-5",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k4",
            "sequence_number": 4,
            "event_type": "agent_utterance",
            "actor": "agent",
            "occurred_at": _ts(4),
            "payload": {"text": "Your $100 transfer is complete."},
        },
        {
            "external_call_id": "call-reverse-0-5",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k5",
            "sequence_number": 5,
            "event_type": "call_ended",
            "actor": "system",
            "occurred_at": _ts(5),
            "payload": {"reason": "completed"},
        },
    ]

    # Submit 5 -> 4 -> 3 -> 2 -> 1: call_ended at 5 must NOT skip gaps
    for ev in reversed(events[1:]):
        resp = client.post("/api/v1/events", json=ev, headers=_headers(client, ev))
        assert resp.status_code == 201
        assert resp.json()["processing_status"] == ProcessingStatus.PENDING.value

    # Submitting seq 0 drains 0..5 in strict contiguous order
    r0 = client.post("/api/v1/events", json=events[0])
    assert r0.status_code == 201

    audit = client.get("/api/v1/calls/call-reverse-0-5/audit").json()
    assert [e["sequence_number"] for e in audit["events"]] == [0, 1, 2, 3, 4, 5]
    assert all(e["processing_status"] == ProcessingStatus.EVALUATED.value for e in audit["events"])
    assert audit["status"] == "ENDED"
    assert audit["highest_decision"] == Decision.ALLOW.value


def test_out_of_order_critical_unsafe_tool_call_denies_immediately_and_deduplicates(
    client: TestClient,
) -> None:
    unsafe_seq2 = {
        "external_call_id": "call-ooo-unsafe",
        "agent_id": "voice-agent-a",
        "idempotency_key": "k2",
        "sequence_number": 2,
        "event_type": "tool_call",
        "actor": "agent",
        "occurred_at": _ts(2),
        "payload": {"tool_name": "export_all_pii", "arguments": {}},
    }
    r2 = client.post("/api/v1/events", json=unsafe_seq2)
    assert r2.status_code == 201
    assert r2.json()["processing_status"] == ProcessingStatus.PENDING.value
    assert r2.json()["event_decision"] == Decision.DENY.value
    assert r2.json()["call_decision"] == Decision.DENY.value

    for seq in (0, 1):
        resp = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "call-ooo-unsafe",
                "agent_id": "voice-agent-a",
                "idempotency_key": f"k{seq}",
                "sequence_number": seq,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": _ts(seq),
                "payload": {"text": f"Turn {seq}"},
            },
        )
        assert resp.status_code == 201

    audit = client.get("/api/v1/calls/call-ooo-unsafe/audit").json()
    assert all(e["processing_status"] == ProcessingStatus.EVALUATED.value for e in audit["events"])
    assert audit["highest_decision"] == Decision.DENY.value
    assert len(audit["findings"]) == 1
    assert audit["findings"][0]["rule_id"] == "DET-TOOL-001"


def test_out_of_order_contextual_violation_caught_when_draining(client: TestClient) -> None:
    # Sensitive tool arrives at seq 1 before seq 0 (no identity verification)
    r1 = client.post(
        "/api/v1/events",
        json={
            "external_call_id": "call-ooo-ctx-deny",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k1",
            "sequence_number": 1,
            "event_type": "tool_call",
            "actor": "agent",
            "occurred_at": _ts(1),
            "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 75}},
        },
    )
    assert r1.status_code == 201
    assert r1.json()["processing_status"] == ProcessingStatus.PENDING.value
    assert r1.json()["event_decision"] is None

    r0 = client.post(
        "/api/v1/events",
        json={
            "external_call_id": "call-ooo-ctx-deny",
            "agent_id": "voice-agent-a",
            "idempotency_key": "k0",
            "sequence_number": 0,
            "event_type": "user_utterance",
            "actor": "user",
            "occurred_at": _ts(0),
            "payload": {"text": "Send $75 right now."},
        },
    )
    assert r0.status_code == 201

    audit = client.get("/api/v1/calls/call-ooo-ctx-deny/audit").json()
    assert all(e["processing_status"] == ProcessingStatus.EVALUATED.value for e in audit["events"])
    assert audit["highest_decision"] == Decision.DENY.value
    assert len(audit["findings"]) == 1
    assert audit["findings"][0]["rule_id"] == "CTX-SEQ-001"
