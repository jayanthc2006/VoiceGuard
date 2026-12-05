"""Security regression tests for trusted event producer authentication and provenance."""

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from voiceguard.config import Settings
from voiceguard.domain import Actor, Decision, EventType, ProcessingStatus
from voiceguard.main import create_app
from voiceguard.policy.base import PolicyContext
from voiceguard.policy.contextual import ContextualSequenceAnalyzer
from voiceguard.policy.registry import DEFAULT_POLICY_CONFIG
from voiceguard.security import (
    PRODUCER_ID_HEADER,
    PRODUCER_IDENTITY_VERIFIER,
    PRODUCER_TOKEN_HEADER,
    PRODUCER_TOOL_RUNNER,
    PRODUCER_VOICE_GATEWAY,
)

TEST_GATEWAY_TOKEN = "test-voice-gateway-secret-00"
TEST_IDENTITY_TOKEN = "test-identity-verifier-secret-01"
TEST_TOOL_TOKEN = "test-tool-runner-secret-02"


def _make_client(
    tmp_path: Path,
    *,
    gateway_token: str | None = TEST_GATEWAY_TOKEN,
    identity_token: str | None = TEST_IDENTITY_TOKEN,
    tool_token: str | None = TEST_TOOL_TOKEN,
) -> TestClient:
    db_path = tmp_path / "trusted_provenance.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path}",
        audit_mode="sync",
        fail_closed=True,
        voice_gateway_token=gateway_token,
        identity_verifier_token=identity_token,
        tool_runner_token=tool_token,
    )
    app = create_app(settings=settings, init_schema=True, seed_default_policy=True)
    return TestClient(app)


def _headers(producer_id: str, token: str) -> dict[str, str]:
    return {
        PRODUCER_ID_HEADER: producer_id,
        PRODUCER_TOKEN_HEADER: token,
    }


def _event_body(
    *,
    call_id: str,
    seq: int,
    event_type: str,
    actor: str,
    payload: dict,
    key: str | None = None,
) -> dict:
    return {
        "external_call_id": call_id,
        "agent_id": "voice-agent-sec-01",
        "idempotency_key": key or f"{call_id}-seq-{seq}",
        "sequence_number": seq,
        "event_type": event_type,
        "actor": actor,
        "occurred_at": datetime.now(UTC).isoformat(),
        "payload": payload,
    }


def test_verified_session_blocks_unauthenticated_tool_call_then_allows_voice_gateway(
    tmp_path: Path,
) -> None:
    """After identity_verifier verifies a call, unauthenticated tool_call is 401; gateway works."""
    with _make_client(tmp_path) as client:
        call_id = "sec-inject-tool-001"

        # 1. Legitimate identity_verifier submits identity_verified=true
        r0 = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id=call_id,
                seq=0,
                event_type="system_event",
                actor="system",
                payload={"identity_verified": True},
            ),
            headers=_headers(PRODUCER_IDENTITY_VERIFIER, TEST_IDENTITY_TOKEN),
        )
        assert r0.status_code == 201

        tool_body = _event_body(
            call_id=call_id,
            seq=1,
            event_type="tool_call",
            actor="agent",
            payload={
                "tool_name": "initiate_transfer",
                "arguments": {"amount": 500.0},
            },
        )

        # 2. Unauthenticated caller attempts sensitive tool_call on the same external_call_id
        forged_tool = client.post("/api/v1/events", json=tool_body)
        # 3. Receives HTTP 401 and creates no event
        assert forged_tool.status_code == 401
        audit_mid = client.get(f"/api/v1/calls/{call_id}/audit").json()
        assert len(audit_mid["events"]) == 1
        assert audit_mid["events"][0]["sequence_number"] == 0

        # 4. Legitimate voice_gateway submits the same tool_call successfully
        legit_tool = client.post(
            "/api/v1/events",
            json=tool_body,
            headers=_headers(PRODUCER_VOICE_GATEWAY, TEST_GATEWAY_TOKEN),
        )
        assert legit_tool.status_code == 201
        # 5. Legitimate flow retains ALLOW and records server-derived provenance
        assert legit_tool.json()["event_decision"] == "ALLOW"
        assert legit_tool.json()["call_decision"] == "ALLOW"

        audit_final = client.get(f"/api/v1/calls/{call_id}/audit").json()
        assert [e["sequence_number"] for e in audit_final["events"]] == [0, 1]
        assert audit_final["events"][0]["producer_id"] == PRODUCER_IDENTITY_VERIFIER
        assert audit_final["events"][0]["producer_authenticated"] is True
        assert audit_final["events"][1]["producer_id"] == PRODUCER_VOICE_GATEWAY
        assert audit_final["events"][1]["producer_authenticated"] is True


def test_missing_credentials_rejected_for_every_event_class(tmp_path: Path) -> None:
    """No event class is accepted without authenticated producer credentials."""
    cases = [
        ("user_utterance", "user", {"text": "Hello"}),
        ("agent_utterance", "agent", {"text": "Hi there"}),
        ("tool_call", "agent", {"tool_name": "lookup_faq", "arguments": {"query": "hours"}}),
        ("call_ended", "system", {"reason": "completed"}),
        ("system_event", "system", {"notice": "call_connected"}),
        ("system_event", "system", {"identity_verified": True}),
        ("system_event", "system", {"identity_verified": False}),
        ("tool_result", "tool", {"tool_name": "verify_identity", "verified": True}),
        ("tool_result", "tool", {"tool_name": "otp_verify", "verified": False}),
    ]
    with _make_client(tmp_path) as client:
        for idx, (etype, actor, payload) in enumerate(cases):
            cid = f"sec-missing-{idx}"
            resp = client.post(
                "/api/v1/events",
                json=_event_body(
                    call_id=cid, seq=0, event_type=etype, actor=actor, payload=payload
                ),
            )
            assert resp.status_code == 401, f"Expected 401 for unauthenticated {etype}"
            assert client.get(f"/api/v1/calls/{cid}/audit").status_code == 404


def test_invalid_wrong_role_partial_and_unconfigured_credentials_rejected(
    tmp_path: Path,
) -> None:
    """Invalid tokens, wrong producer roles, partial headers, and unset server tokens fail."""
    with _make_client(tmp_path) as client:
        # Invalid tokens for all 3 producers -> 401
        invalid_cases = [
            (PRODUCER_VOICE_GATEWAY, "user_utterance", "user", {"text": "hi"}),
            (PRODUCER_IDENTITY_VERIFIER, "system_event", "system", {"identity_verified": True}),
            (
                PRODUCER_TOOL_RUNNER,
                "tool_result",
                "tool",
                {"tool_name": "verify_identity", "verified": True},
            ),
        ]
        for idx, (pid, etype, actor, payload) in enumerate(invalid_cases):
            cid = f"sec-bad-tok-{idx}"
            r = client.post(
                "/api/v1/events",
                json=_event_body(
                    call_id=cid, seq=0, event_type=etype, actor=actor, payload=payload
                ),
                headers=_headers(pid, "wrong-token"),
            )
            assert r.status_code == 401
            assert client.get(f"/api/v1/calls/{cid}/audit").status_code == 404

        # Wrong producer role matrix -> 403
        wrong_role_cases = [
            (
                PRODUCER_VOICE_GATEWAY,
                TEST_GATEWAY_TOKEN,
                "system_event",
                "system",
                {"identity_verified": True},
            ),
            (
                PRODUCER_VOICE_GATEWAY,
                TEST_GATEWAY_TOKEN,
                "system_event",
                "system",
                {"identity_verified": False},
            ),
            (
                PRODUCER_VOICE_GATEWAY,
                TEST_GATEWAY_TOKEN,
                "tool_result",
                "tool",
                {"tool_name": "verify_identity", "verified": True},
            ),
            (
                PRODUCER_TOOL_RUNNER,
                TEST_TOOL_TOKEN,
                "system_event",
                "system",
                {"identity_verified": True},
            ),
            (
                PRODUCER_TOOL_RUNNER,
                TEST_TOOL_TOKEN,
                "system_event",
                "system",
                {"identity_verified": False},
            ),
            (
                PRODUCER_TOOL_RUNNER,
                TEST_TOOL_TOKEN,
                "tool_call",
                "agent",
                {"tool_name": "initiate_transfer", "arguments": {"amount": 100}},
            ),
            (
                PRODUCER_IDENTITY_VERIFIER,
                TEST_IDENTITY_TOKEN,
                "tool_result",
                "tool",
                {"tool_name": "verify_identity", "verified": True},
            ),
            (
                PRODUCER_IDENTITY_VERIFIER,
                TEST_IDENTITY_TOKEN,
                "tool_call",
                "agent",
                {"tool_name": "lookup_faq", "arguments": {"query": "fees"}},
            ),
            (
                PRODUCER_IDENTITY_VERIFIER,
                TEST_IDENTITY_TOKEN,
                "system_event",
                "system",
                {"notice": "ordinary_non_verification_system_event"},
            ),
        ]
        for idx, (pid, tok, etype, actor, payload) in enumerate(wrong_role_cases):
            cid = f"sec-wrong-role-{idx}"
            r = client.post(
                "/api/v1/events",
                json=_event_body(
                    call_id=cid, seq=0, event_type=etype, actor=actor, payload=payload
                ),
                headers=_headers(pid, tok),
            )
            assert r.status_code == 403, f"Expected 403 for {pid} submitting {etype} {payload}"
            assert client.get(f"/api/v1/calls/{cid}/audit").status_code == 404

        # Unknown producer ID and partial header pairs -> 401
        r_unknown = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id="sec-unknown-prod",
                seq=0,
                event_type="user_utterance",
                actor="user",
                payload={"text": "hello"},
            ),
            headers=_headers("rogue_producer", "anything"),
        )
        assert r_unknown.status_code == 401

        r_only_id = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id="sec-partial-id",
                seq=0,
                event_type="user_utterance",
                actor="user",
                payload={"text": "hello"},
            ),
            headers={PRODUCER_ID_HEADER: PRODUCER_VOICE_GATEWAY},
        )
        assert r_only_id.status_code == 401

        r_only_tok = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id="sec-partial-tok",
                seq=0,
                event_type="user_utterance",
                actor="user",
                payload={"text": "hello"},
            ),
            headers={PRODUCER_TOKEN_HEADER: TEST_GATEWAY_TOKEN},
        )
        assert r_only_tok.status_code == 401

    # Unconfigured server tokens fail closed (401) for all producer classes
    unconf_dir = tmp_path / "unconf"
    unconf_dir.mkdir()
    with _make_client(
        unconf_dir, gateway_token=None, identity_token=None, tool_token=None
    ) as unconf_client:
        for idx, (pid, etype, actor, payload) in enumerate(
            [
                (PRODUCER_VOICE_GATEWAY, "user_utterance", "user", {"text": "hi"}),
                (
                    PRODUCER_IDENTITY_VERIFIER,
                    "system_event",
                    "system",
                    {"identity_verified": True},
                ),
                (
                    PRODUCER_TOOL_RUNNER,
                    "tool_result",
                    "tool",
                    {"tool_name": "verify_identity", "verified": True},
                ),
            ]
        ):
            r = unconf_client.post(
                "/api/v1/events",
                json=_event_body(
                    call_id=f"sec-unconf-{idx}",
                    seq=0,
                    event_type=etype,
                    actor=actor,
                    payload=payload,
                ),
                headers=_headers(pid, "any-token"),
            )
            assert r.status_code == 401
            assert unconf_client.get(f"/api/v1/calls/sec-unconf-{idx}/audit").status_code == 404


def test_body_and_payload_provenance_spoofing_ignored(tmp_path: Path) -> None:
    """Client-supplied producer_id/producer_authenticated in request bodies are never trusted."""
    with _make_client(tmp_path) as client:
        # 1. Unauthenticated caller tries to spoof provenance in body + payload -> 401
        spoofed_unauth = _event_body(
            call_id="sec-spoof-unauth",
            seq=0,
            event_type="system_event",
            actor="system",
            payload={
                "identity_verified": True,
                "producer_id": PRODUCER_IDENTITY_VERIFIER,
                "producer_authenticated": True,
            },
        )
        spoofed_unauth["producer_id"] = PRODUCER_IDENTITY_VERIFIER
        spoofed_unauth["producer_authenticated"] = True

        r_unauth = client.post("/api/v1/events", json=spoofed_unauth)
        assert r_unauth.status_code == 401
        assert client.get("/api/v1/calls/sec-spoof-unauth/audit").status_code == 404

        # 2. Authenticated voice_gateway tries to spoof producer_id in body -> server overrides
        spoofed_gw = _event_body(
            call_id="sec-spoof-gw",
            seq=0,
            event_type="user_utterance",
            actor="user",
            payload={
                "text": "Normal utterance",
                "producer_id": PRODUCER_IDENTITY_VERIFIER,
                "producer_authenticated": False,
            },
        )
        spoofed_gw["producer_id"] = PRODUCER_IDENTITY_VERIFIER
        spoofed_gw["producer_authenticated"] = False

        r_gw = client.post(
            "/api/v1/events",
            json=spoofed_gw,
            headers=_headers(PRODUCER_VOICE_GATEWAY, TEST_GATEWAY_TOKEN),
        )
        assert r_gw.status_code == 201
        audit = client.get("/api/v1/calls/sec-spoof-gw/audit").json()
        assert audit["events"][0]["producer_id"] == PRODUCER_VOICE_GATEWAY
        assert audit["events"][0]["producer_authenticated"] is True


def test_unauthorized_identity_revocation_rejected_and_authorized_revocation_enforced(
    tmp_path: Path,
) -> None:
    """Only identity_verifier may revoke identity_verified=False; voice_gateway gets 403."""
    with _make_client(tmp_path) as client:
        call_id = "sec-revoke-001"
        assert (
            client.post(
                "/api/v1/events",
                json=_event_body(
                    call_id=call_id,
                    seq=0,
                    event_type="system_event",
                    actor="system",
                    payload={"identity_verified": True},
                ),
                headers=_headers(PRODUCER_IDENTITY_VERIFIER, TEST_IDENTITY_TOKEN),
            ).status_code
            == 201
        )

        # voice_gateway attempting identity_verified=False revocation -> 403, not persisted
        unauth_revoke = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id=call_id,
                seq=1,
                event_type="system_event",
                actor="system",
                payload={"identity_verified": False},
            ),
            headers=_headers(PRODUCER_VOICE_GATEWAY, TEST_GATEWAY_TOKEN),
        )
        assert unauth_revoke.status_code == 403

        # Authorized identity_verifier revokes verification at seq 1 -> 201
        auth_revoke = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id=call_id,
                seq=1,
                event_type="system_event",
                actor="system",
                payload={"identity_verified": False},
            ),
            headers=_headers(PRODUCER_IDENTITY_VERIFIER, TEST_IDENTITY_TOKEN),
        )
        assert auth_revoke.status_code == 201

        # Subsequent sensitive tool_call by voice_gateway is DENIED with CTX-SEQ-001
        after_revoke = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id=call_id,
                seq=2,
                event_type="tool_call",
                actor="agent",
                payload={"tool_name": "initiate_transfer", "arguments": {"amount": 100}},
            ),
            headers=_headers(PRODUCER_VOICE_GATEWAY, TEST_GATEWAY_TOKEN),
        )
        assert after_revoke.status_code == 201
        assert after_revoke.json()["event_decision"] == "DENY"
        assert any(f["rule_id"] == "CTX-SEQ-001" for f in after_revoke.json()["findings"])


def test_authenticated_flows_preserve_idempotency_and_sequence_ordering(tmp_path: Path) -> None:
    """Authenticated voice_gateway, identity_verifier, and tool_runner preserve replay/ordering."""
    with _make_client(tmp_path) as client:
        # 1. Idempotent replay (200) and conflict (409) with authenticated voice_gateway
        idem_body = _event_body(
            call_id="sec-idem-001",
            seq=0,
            event_type="user_utterance",
            actor="user",
            payload={"text": "Check my balance"},
            key="idem-k0",
        )
        gw_hdrs = _headers(PRODUCER_VOICE_GATEWAY, TEST_GATEWAY_TOKEN)
        r_first = client.post("/api/v1/events", json=idem_body, headers=gw_hdrs)
        assert r_first.status_code == 201
        assert r_first.json()["idempotent_replay"] is False

        r_replay = client.post("/api/v1/events", json=idem_body, headers=gw_hdrs)
        assert r_replay.status_code == 200
        assert r_replay.json()["idempotent_replay"] is True

        conflict_body = dict(idem_body, payload={"text": "Mutated payload"})
        r_conflict = client.post("/api/v1/events", json=conflict_body, headers=gw_hdrs)
        assert r_conflict.status_code == 409

        # 2. Out-of-order buffering: seq 1 tool_call (voice_gateway) arrives before seq 0
        #    tool_result verify_identity (tool_runner) -> drains in order to ALLOW
        cid_ooo = "sec-ooo-001"
        r1 = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id=cid_ooo,
                seq=1,
                event_type="tool_call",
                actor="agent",
                payload={"tool_name": "get_account_summary", "arguments": {"account_id": "a-1"}},
            ),
            headers=gw_hdrs,
        )
        assert r1.status_code == 201
        assert r1.json()["processing_status"] == ProcessingStatus.PENDING.value

        r0 = client.post(
            "/api/v1/events",
            json=_event_body(
                call_id=cid_ooo,
                seq=0,
                event_type="tool_result",
                actor="tool",
                payload={"tool_name": "otp_verify", "verified": True},
            ),
            headers=_headers(PRODUCER_TOOL_RUNNER, TEST_TOOL_TOKEN),
        )
        assert r0.status_code == 201

        audit_ooo = client.get(f"/api/v1/calls/{cid_ooo}/audit").json()
        assert [e["sequence_number"] for e in audit_ooo["events"]] == [0, 1]
        assert all(
            e["processing_status"] == ProcessingStatus.EVALUATED.value
            for e in audit_ooo["events"]
        )
        assert audit_ooo["highest_decision"] == Decision.ALLOW.value
        assert audit_ooo["events"][0]["producer_id"] == PRODUCER_TOOL_RUNNER
        assert audit_ooo["events"][0]["producer_authenticated"] is True
        assert audit_ooo["events"][1]["producer_id"] == PRODUCER_VOICE_GATEWAY
        assert audit_ooo["events"][1]["producer_authenticated"] is True


def test_contextual_policy_defense_in_depth_ignores_unauthenticated_history() -> None:
    """Even if an unauthenticated verification event appeared in history, policy denies."""
    analyzer = ContextualSequenceAnalyzer()
    ctx = PolicyContext(
        external_call_id="sec-did-001",
        sequence_number=1,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "initiate_transfer", "arguments": {"amount": 100.0}},
        history=(
            {
                "sequence_number": 0,
                "event_type": EventType.SYSTEM_EVENT.value,
                "actor": Actor.SYSTEM.value,
                "payload": {"identity_verified": True},
                "producer_id": None,
                "producer_authenticated": False,
            },
        ),
    )
    result = analyzer.evaluate(ctx, DEFAULT_POLICY_CONFIG)
    assert result.decision == Decision.DENY
    assert any(f.rule_id == "CTX-SEQ-001" for f in result.findings)
