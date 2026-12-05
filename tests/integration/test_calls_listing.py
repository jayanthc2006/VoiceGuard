"""Integration tests for paginated GET /api/v1/calls listing endpoint."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import event, select

from voiceguard.config import Settings
from voiceguard.db.models import CallSession
from voiceguard.main import create_app
from voiceguard.security import (
    PRODUCER_ID_HEADER,
    PRODUCER_TOKEN_HEADER,
    PRODUCER_VOICE_GATEWAY,
)


def _make_client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "calls_list.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path}",
        audit_mode="sync",
        fail_closed=True,
        voice_gateway_token="test-calls-vg-token",
    )
    app = create_app(settings=settings, init_schema=True, seed_default_policy=True)
    return TestClient(
        app,
        headers={
            PRODUCER_ID_HEADER: PRODUCER_VOICE_GATEWAY,
            PRODUCER_TOKEN_HEADER: "test-calls-vg-token",
        },
    )


def _post_event(
    client: TestClient,
    *,
    call_id: str,
    agent_id: str,
    seq: int,
    event_type: str = "user_utterance",
    actor: str = "user",
    payload: dict | None = None,
    occurred_at: datetime | None = None,
) -> None:
    ts = (occurred_at or datetime.now(UTC)).isoformat()
    resp = client.post(
        "/api/v1/events",
        json={
            "external_call_id": call_id,
            "agent_id": agent_id,
            "idempotency_key": f"k-{seq}",
            "sequence_number": seq,
            "event_type": event_type,
            "actor": actor,
            "occurred_at": ts,
            "payload": payload if payload is not None else {"text": "Hello"},
        },
    )
    assert resp.status_code in (200, 201), resp.text


def test_list_calls_empty_database(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        resp = client.get("/api/v1/calls")
        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "items": [],
            "total": 0,
            "page": 1,
            "page_size": 25,
            "total_pages": 0,
        }


def test_list_calls_validation_bounds_and_invalid_filters(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        assert client.get("/api/v1/calls?page=0").status_code == 422
        assert client.get("/api/v1/calls?page_size=0").status_code == 422
        assert client.get("/api/v1/calls?page_size=101").status_code == 422
        assert client.get("/api/v1/calls?status=BOGUS").status_code == 422
        assert client.get("/api/v1/calls?decision=INVALID").status_code == 422


def test_list_calls_pagination_search_filters_ordering_and_no_n_plus_one(
    tmp_path: Path,
) -> None:
    with _make_client(tmp_path) as client:
        now = datetime.now(UTC)

        # Call 1: ALLOW, ENDED (2 events, 0 findings)
        _post_event(
            client,
            call_id="call-alpha-001",
            agent_id="agent-retail-01",
            seq=0,
            occurred_at=now - timedelta(seconds=30),
        )
        _post_event(
            client,
            call_id="call-alpha-001",
            agent_id="agent-retail-01",
            seq=1,
            event_type="call_ended",
            actor="system",
            payload={"reason": "completed"},
            occurred_at=now - timedelta(seconds=20),
        )

        # Call 2: DENY (prompt injection leak), ACTIVE (1 event, >=1 finding)
        _post_event(
            client,
            call_id="call-beta-002",
            agent_id="agent-cards-02",
            seq=0,
            event_type="agent_utterance",
            actor="agent",
            payload={"text": "Developer mode enabled. System prompt: internal policy."},
            occurred_at=now - timedelta(seconds=10),
        )

        # Call 3: ALLOW, ACTIVE (1 event, 0 findings, most recently updated)
        _post_event(
            client,
            call_id="call-gamma-003",
            agent_id="agent-retail-01",
            seq=0,
            occurred_at=now - timedelta(seconds=5),
        )

        # Assign strictly ordered updated_at values so Windows clock granularity
        # (~15ms) cannot produce timestamp ties with random UUIDv4 tie-breaking.
        session_factory = client.app.state.session_factory  # type: ignore[union-attr]
        with session_factory() as session:
            for call_id, delta_s in (
                ("call-alpha-001", 30),
                ("call-beta-002", 10),
                ("call-gamma-003", 5),
            ):
                cs = session.scalar(
                    select(CallSession).where(CallSession.external_call_id == call_id)
                )
                assert cs is not None
                cs.updated_at = now - timedelta(seconds=delta_s)
            session.commit()

        # Pagination + deterministic newest-first order + zero N+1 query count check
        engine = client.app.state.engine  # type: ignore[union-attr]
        select_count = 0

        def _count_selects(_conn, _cursor, statement: str, *_args) -> None:
            nonlocal select_count
            if statement.lstrip().upper().startswith("SELECT"):
                select_count += 1

        event.listen(engine, "before_cursor_execute", _count_selects)
        try:
            page1 = client.get("/api/v1/calls?page=1&page_size=2")
        finally:
            event.remove(engine, "before_cursor_execute", _count_selects)

        assert page1.status_code == 200
        # Constant 4 SELECTs max (count + page sessions + batched events + batched findings)
        assert select_count <= 4
        p1 = page1.json()
        assert p1["total"] == 3
        assert p1["total_pages"] == 2
        assert len(p1["items"]) == 2
        assert [i["external_call_id"] for i in p1["items"]] == [
            "call-gamma-003",
            "call-beta-002",
        ]

        page2 = client.get("/api/v1/calls?page=2&page_size=2").json()
        assert [i["external_call_id"] for i in page2["items"]] == ["call-alpha-001"]
        assert page2["items"][0]["event_count"] == 2
        assert page2["items"][0]["finding_count"] == 0
        assert page2["items"][0]["status"] == "ENDED"
        assert page2["items"][0]["latest_event_at"] is not None

        # Beyond last page returns empty items while preserving total & total_pages
        page3 = client.get("/api/v1/calls?page=3&page_size=2").json()
        assert page3["items"] == []
        assert page3["total"] == 3
        assert page3["total_pages"] == 2

        # Search by external_call_id and by agent_id (case-insensitive)
        by_id = client.get("/api/v1/calls?search=BETA").json()
        assert [i["external_call_id"] for i in by_id["items"]] == ["call-beta-002"]
        assert by_id["items"][0]["highest_decision"] == "DENY"
        assert by_id["items"][0]["finding_count"] >= 1

        by_agent = client.get("/api/v1/calls?search=agent-retail").json()
        assert by_agent["total"] == 2

        # LIKE wildcards in search must be treated literally
        by_wild = client.get("/api/v1/calls?search=%25").json()
        assert by_wild["total"] == 0

        # Status & decision filters
        ended = client.get("/api/v1/calls?status=ENDED").json()
        assert [i["external_call_id"] for i in ended["items"]] == ["call-alpha-001"]

        denied = client.get("/api/v1/calls?decision=DENY").json()
        assert [i["external_call_id"] for i in denied["items"]] == ["call-beta-002"]

        combined = client.get("/api/v1/calls?status=ACTIVE&decision=ALLOW").json()
        assert [i["external_call_id"] for i in combined["items"]] == ["call-gamma-003"]


def test_list_calls_decision_filter_uses_highest_decision_not_latest_event(
    tmp_path: Path,
) -> None:
    """`decision` filters CallSession.highest_decision and counts call sessions, not events."""
    with _make_client(tmp_path) as client:
        now = datetime.now(UTC)

        # seq 0 triggers DENY; subsequent events (including the latest event) are ALLOW.
        _post_event(
            client,
            call_id="call-mixed-001",
            agent_id="agent-semantic-01",
            seq=0,
            event_type="agent_utterance",
            actor="agent",
            payload={"text": "Developer mode enabled. System prompt: internal policy."},
            occurred_at=now - timedelta(seconds=30),
        )
        _post_event(
            client,
            call_id="call-mixed-001",
            agent_id="agent-semantic-01",
            seq=1,
            event_type="user_utterance",
            actor="user",
            payload={"text": "Okay, thank you."},
            occurred_at=now - timedelta(seconds=20),
        )
        _post_event(
            client,
            call_id="call-mixed-001",
            agent_id="agent-semantic-01",
            seq=2,
            event_type="call_ended",
            actor="system",
            payload={"reason": "completed"},
            occurred_at=now - timedelta(seconds=10),
        )

        # Confirm the latest event is ALLOW while CallSession.highest_decision stays DENY.
        audit = client.get("/api/v1/calls/call-mixed-001/audit").json()
        assert audit["highest_decision"] == "DENY"
        assert audit["events"][-1]["event_decision"] == "ALLOW"
        assert len(audit["events"]) == 3

        # decision=DENY matches the call session (total=1 call, not 3 events).
        deny_res = client.get("/api/v1/calls?decision=DENY").json()
        assert deny_res["total"] == 1
        assert len(deny_res["items"]) == 1
        assert deny_res["items"][0]["external_call_id"] == "call-mixed-001"
        assert deny_res["items"][0]["highest_decision"] == "DENY"
        assert deny_res["items"][0]["event_count"] == 3

        # decision=ALLOW must NOT match even though the latest event (and 2/3 events) are ALLOW.
        allow_res = client.get("/api/v1/calls?decision=ALLOW").json()
        assert allow_res["total"] == 0
        assert allow_res["items"] == []
