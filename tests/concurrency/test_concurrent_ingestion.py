"""Concurrency tests for duplicate idempotency keys, in-flight duplicates, and parallel events."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from voiceguard.db.models import AuditFinding, CallEvent
from voiceguard.domain import ProcessingStatus


def _ts(offset: int = 0) -> str:
    return (datetime.now(UTC) - timedelta(seconds=30) + timedelta(seconds=offset)).isoformat()


def test_concurrent_duplicate_submissions_produce_single_audit_record(client: TestClient) -> None:
    payload = {
        "external_call_id": "conc-dup-1",
        "agent_id": "voice-agent-c",
        "idempotency_key": "shared-key",
        "sequence_number": 0,
        "event_type": "agent_utterance",
        "actor": "agent",
        "occurred_at": _ts(0),
        "payload": {"text": "Your SSN is 123-45-6789."},
    }

    def submit(_idx: int):
        return client.post("/api/v1/events", json=payload)

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(submit, range(12)))

    assert all(r.status_code in (200, 201) for r in responses)
    assert sum(1 for r in responses if r.status_code == 201) == 1
    assert all(r.json()["processing_status"] == ProcessingStatus.EVALUATED.value for r in responses)
    assert all(r.json()["event_decision"] == "DENY" for r in responses)
    assert client.app.state.ingestion_service._call_locks._locks == {}

    with client.app.state.session_factory() as session:
        events = session.scalar(
            select(func.count(CallEvent.id)).where(CallEvent.external_call_id == "conc-dup-1")
        )
        findings = session.scalar(select(func.count(AuditFinding.id)))
        assert events == 1
        assert findings == 1


def test_duplicate_request_during_in_flight_evaluation_waits_for_authoritative_decision(
    client: TestClient,
) -> None:
    coordinator = client.app.state.policy_coordinator
    original_eval = coordinator.evaluate
    entered_eval = threading.Event()
    release_eval = threading.Event()

    def slow_eval(ctx, policy):
        entered_eval.set()
        release_eval.wait(timeout=5)
        return original_eval(ctx, policy)

    coordinator.evaluate = slow_eval
    payload = {
        "external_call_id": "conc-inflight-1",
        "agent_id": "voice-agent-c",
        "idempotency_key": "inflight-key",
        "sequence_number": 0,
        "event_type": "agent_utterance",
        "actor": "agent",
        "occurred_at": _ts(0),
        "payload": {"text": "Your SSN is 123-45-6789."},
    }

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(client.post, "/api/v1/events", json=payload)
            assert entered_eval.wait(timeout=5)

            second_future = pool.submit(client.post, "/api/v1/events", json=payload)
            threading.Event().wait(0.05)
            release_eval.set()

            first_resp = first_future.result(timeout=5)
            second_resp = second_future.result(timeout=5)
    finally:
        coordinator.evaluate = original_eval

    assert first_resp.status_code == 201
    assert second_resp.status_code == 200
    assert second_resp.json()["idempotent_replay"] is True
    assert second_resp.json()["processing_status"] == ProcessingStatus.EVALUATED.value
    assert second_resp.json()["event_decision"] == "DENY"


def test_same_idempotency_key_different_payload_returns_409(client: TestClient) -> None:
    base_payload = {
        "external_call_id": "conc-conflict-1",
        "agent_id": "voice-agent-c",
        "idempotency_key": "k-conflict",
        "sequence_number": 0,
        "event_type": "user_utterance",
        "actor": "user",
        "occurred_at": _ts(0),
        "payload": {"text": "Initial message"},
    }
    first = client.post("/api/v1/events", json=base_payload)
    assert first.status_code == 201

    mutated = dict(base_payload, payload={"text": "Tampered message"})
    second = client.post("/api/v1/events", json=mutated)
    assert second.status_code == 409


def test_concurrent_distinct_events_preserve_monotonic_deny(client: TestClient) -> None:
    events = [
        {
            "external_call_id": "conc-call-2",
            "agent_id": "voice-agent-c",
            "idempotency_key": f"k-{i}",
            "sequence_number": i,
            "event_type": "tool_call" if i == 3 else "user_utterance",
            "actor": "agent" if i == 3 else "user",
            "occurred_at": _ts(i),
            "payload": (
                {"tool_name": "export_all_pii", "arguments": {}}
                if i == 3
                else {"text": f"Turn {i} normal message"}
            ),
        }
        for i in range(6)
    ]

    def submit(ev):
        return client.post("/api/v1/events", json=ev)

    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(submit, events))

    assert all(r.status_code == 201 for r in responses)

    audit = client.get("/api/v1/calls/conc-call-2/audit")
    assert audit.status_code == 200
    body = audit.json()
    assert len(body["events"]) == 6
    assert [e["sequence_number"] for e in body["events"]] == [0, 1, 2, 3, 4, 5]
    assert all(e["processing_status"] == "EVALUATED" for e in body["events"])
    assert body["highest_decision"] == "DENY"
    assert len(body["findings"]) == 1
    assert body["findings"][0]["rule_id"] == "DET-TOOL-001"
