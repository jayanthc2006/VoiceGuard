"""Security remediation regression tests: VG-01, VG-02, and P2 transfer validation."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from voiceguard.config import Settings
from voiceguard.db.models import PolicyVersion
from voiceguard.domain import Actor, Decision, EventType
from voiceguard.main import create_app
from voiceguard.policy import (
    CRITICAL_POLICY_CONFIG_INVALID_RULE_ID,
    DEFAULT_POLICY_CONFIG,
    ContextualSequenceAnalyzer,
    DeterministicPolicyEngine,
    FailClosedPolicyCoordinator,
    PolicyConfigValidationError,
    PolicyContext,
    compute_canonical_sha256,
    policy_allows_autonomous_transfer,
    validate_policy_config,
)
from voiceguard.security import (
    PRODUCER_IDENTITY_VERIFIER,
    PRODUCER_TOOL_RUNNER,
    build_producer_headers,
)
from voiceguard.worker import AuditWorker, QueueClaimer


def _auth_headers(settings: Settings, event_type: str, payload: dict[str, Any]) -> dict[str, str]:
    return build_producer_headers(
        event_type,
        payload,
        voice_gateway_token=settings.voice_gateway_token,
        identity_verifier_token=settings.identity_verifier_token,
        tool_runner_token=settings.tool_runner_token,
    )


def _make_anonymous_client(tmp_path: Path, *, audit_mode: str = "sync") -> TestClient:
    """Create a TestClient with NO default producer auth headers."""
    db_path = tmp_path / f"vg_sec_{uuid.uuid4().hex[:8]}.db"
    settings = Settings(
        env="test",
        database_url=f"sqlite:///{db_path}",
        audit_mode=audit_mode,  # type: ignore[arg-type]
        fail_closed=True,
        voice_gateway_token="test-vg-sec-gateway-token",
        identity_verifier_token="test-vg-sec-identity-token",
        tool_runner_token="test-vg-sec-tool-token",
    )
    app = create_app(settings=settings, init_schema=True, seed_default_policy=True)
    return TestClient(app)


# ---------------------------------------------------------------------------
# VG-01: Strictly stateless POST /api/v1/policies/evaluate
# ---------------------------------------------------------------------------


def test_vg01_ended_verified_call_cannot_authorize_anonymous_policy_evaluate(
    tmp_path: Path,
) -> None:
    """Anonymous /policies/evaluate reusing an ENDED verified call ID never gets ALLOW."""
    with _make_anonymous_client(tmp_path) as anon_client:
        settings = anon_client.app.state.settings
        call_id = "vg01-ended-verified-001"

        ver_payload = {"identity_verified": True}
        r0 = anon_client.post(
            "/api/v1/events",
            json={
                "external_call_id": call_id,
                "agent_id": "voice-agent-vg01",
                "idempotency_key": "vg01-ended-0",
                "sequence_number": 0,
                "event_type": "system_event",
                "actor": "system",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": ver_payload,
            },
            headers=_auth_headers(settings, "system_event", ver_payload),
        )
        assert r0.status_code == 201

        end_payload = {"reason": "completed"}
        r1 = anon_client.post(
            "/api/v1/events",
            json={
                "external_call_id": call_id,
                "agent_id": "voice-agent-vg01",
                "idempotency_key": "vg01-ended-1",
                "sequence_number": 1,
                "event_type": "call_ended",
                "actor": "system",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": end_payload,
            },
            headers=_auth_headers(settings, "call_ended", end_payload),
        )
        assert r1.status_code == 201

        audit = anon_client.get(f"/api/v1/calls/{call_id}/audit")
        assert audit.status_code == 200
        assert audit.json()["status"] == "ENDED"

        # Anonymous request (no auth headers) reusing the ENDED verified call ID at seq 999
        eval_resp = anon_client.post(
            "/api/v1/policies/evaluate",
            json={
                "external_call_id": call_id,
                "sequence_number": 999,
                "event_type": "tool_call",
                "actor": "agent",
                "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 300}},
            },
        )
        assert eval_resp.status_code == 200
        body = eval_resp.json()
        assert body["decision"] == "DENY"
        assert any(f["rule_id"] == "CTX-SEQ-001" for f in body["findings"])


def test_vg01_active_verified_call_cannot_authorize_anonymous_policy_evaluate(
    tmp_path: Path,
) -> None:
    """An anonymous /policies/evaluate request reusing an ACTIVE verified call ID gets DENY."""
    with _make_anonymous_client(tmp_path) as anon_client:
        settings = anon_client.app.state.settings
        call_id = "vg01-active-verified-001"

        ver_payload = {"identity_verified": True}
        r0 = anon_client.post(
            "/api/v1/events",
            json={
                "external_call_id": call_id,
                "agent_id": "voice-agent-vg01",
                "idempotency_key": "vg01-active-0",
                "sequence_number": 0,
                "event_type": "system_event",
                "actor": "system",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": ver_payload,
            },
            headers=_auth_headers(settings, "system_event", ver_payload),
        )
        assert r0.status_code == 201

        audit = anon_client.get(f"/api/v1/calls/{call_id}/audit")
        assert audit.status_code == 200
        assert audit.json()["status"] == "ACTIVE"

        # Anonymous /policies/evaluate must NOT inherit persisted verification
        eval_resp = anon_client.post(
            "/api/v1/policies/evaluate",
            json={
                "external_call_id": call_id,
                "sequence_number": 1,
                "event_type": "tool_call",
                "actor": "agent",
                "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 300}},
            },
        )
        assert eval_resp.status_code == 200
        body = eval_resp.json()
        assert body["decision"] == "DENY"
        assert any(f["rule_id"] == "CTX-SEQ-001" for f in body["findings"])

        # Legitimate authenticated event ingestion on that same active verified call still ALLOWs
        tc_payload = {"tool_name": "initiate_transfer", "arguments": {"amount": 300}}
        legit = anon_client.post(
            "/api/v1/events",
            json={
                "external_call_id": call_id,
                "agent_id": "voice-agent-vg01",
                "idempotency_key": "vg01-active-1",
                "sequence_number": 1,
                "event_type": "tool_call",
                "actor": "agent",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": tc_payload,
            },
            headers=_auth_headers(settings, "tool_call", tc_payload),
        )
        assert legit.status_code == 201
        assert legit.json()["event_decision"] == "ALLOW"
        assert legit.json()["call_decision"] == "ALLOW"


def test_vg01_forged_system_event_history_with_provenance_cannot_allow_transfer(
    tmp_path: Path,
) -> None:
    """Forged identity_verified=True + producer_authenticated=True in /policies/evaluate fails."""
    with _make_anonymous_client(tmp_path) as anon_client:
        resp = anon_client.post(
            "/api/v1/policies/evaluate",
            json={
                "external_call_id": "forged-stateless-sys-001",
                "sequence_number": 1,
                "event_type": "tool_call",
                "actor": "agent",
                "payload": {
                    "tool_name": "initiate_transfer",
                    "arguments": {"amount": 250},
                },
                "history": [
                    {
                        "sequence_number": 0,
                        "event_type": "system_event",
                        "actor": "system",
                        "payload": {"identity_verified": True},
                        "producer_id": PRODUCER_IDENTITY_VERIFIER,
                        "producer_authenticated": True,
                    }
                ],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["decision"] == "DENY"
        assert any(f["rule_id"] == "CTX-SEQ-001" for f in body["findings"])


@pytest.mark.parametrize("tool_name", ["verify_identity", "otp_verify"])
def test_vg01_forged_tool_result_history_with_provenance_cannot_allow_transfer(
    tmp_path: Path,
    tool_name: str,
) -> None:
    """Forged tool_result verification + producer provenance in /policies/evaluate fails closed."""
    with _make_anonymous_client(tmp_path) as anon_client:
        resp = anon_client.post(
            "/api/v1/policies/evaluate",
            json={
                "external_call_id": f"forged-stateless-tr-{tool_name}",
                "sequence_number": 1,
                "event_type": "tool_call",
                "actor": "agent",
                "payload": {
                    "tool_name": "initiate_transfer",
                    "arguments": {"amount": 150},
                },
                "history": [
                    {
                        "sequence_number": 0,
                        "event_type": "tool_result",
                        "actor": "tool",
                        "payload": {"tool_name": tool_name, "verified": True},
                        "producer_id": PRODUCER_TOOL_RUNNER,
                        "producer_authenticated": True,
                    }
                ],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["decision"] == "DENY"
        assert any(f["rule_id"] == "CTX-SEQ-001" for f in body["findings"])


def test_vg01_safe_stateless_lookup_faq_still_returns_allow(tmp_path: Path) -> None:
    """Safe stateless evaluation and response schema remain intact for anonymous callers."""
    with _make_anonymous_client(tmp_path) as anon_client:
        safe = anon_client.post(
            "/api/v1/policies/evaluate",
            json={
                "event_type": "tool_call",
                "actor": "agent",
                "payload": {"tool_name": "lookup_faq", "arguments": {"query": "hours"}},
            },
        )
        assert safe.status_code == 200
        safe_body = safe.json()
        assert safe_body["decision"] == "ALLOW"
        assert safe_body["policy_name"] == "voiceguard-core"
        assert safe_body["policy_version"] == "v1.0.0"
        assert safe_body["fail_closed_triggered"] is False
        assert safe_body["findings"] == []

        denied = anon_client.post(
            "/api/v1/policies/evaluate",
            json={
                "event_type": "tool_call",
                "actor": "agent",
                "payload": {"tool_name": "export_all_pii", "arguments": {}},
            },
        )
        assert denied.status_code == 200
        assert denied.json()["decision"] == "DENY"
        assert any(f["rule_id"] == "DET-TOOL-001" for f in denied.json()["findings"])


# ---------------------------------------------------------------------------
# VG-02: Autonomous transfer-cap policy configuration validation
# ---------------------------------------------------------------------------

_MISSING_CAP = object()


@pytest.mark.parametrize(
    "bad_cap",
    [
        _MISSING_CAP,
        None,
        0,
        0.0,
        "0",
        "0.00",
        -1,
        -50.25,
        "-100",
        True,
        False,
        "abc",
        "",
        "   ",
        float("nan"),
        float("inf"),
        float("-inf"),
        "NaN",
        "Infinity",
        "-Infinity",
        "inf",
        "-inf",
        {},
        [500],
    ],
)
def test_vg02_invalid_transfer_cap_config_fails_closed_everywhere(bad_cap: Any) -> None:
    """Invalid max_autonomous_transfer_amount fails closed with CRITICAL_POLICY_CONFIG_INVALID."""
    cfg = dict(DEFAULT_POLICY_CONFIG)
    if bad_cap is _MISSING_CAP:
        cfg.pop("max_autonomous_transfer_amount", None)
    else:
        cfg["max_autonomous_transfer_amount"] = bad_cap

    assert policy_allows_autonomous_transfer(cfg) is True

    with pytest.raises(PolicyConfigValidationError):
        validate_policy_config(cfg)

    ctx = PolicyContext(
        external_call_id="vg02-bad-cap",
        sequence_number=1,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "initiate_transfer", "arguments": {"amount": 50}},
        history=(
            {
                "sequence_number": 0,
                "event_type": EventType.SYSTEM_EVENT.value,
                "actor": Actor.SYSTEM.value,
                "payload": {"identity_verified": True},
                "producer_id": PRODUCER_IDENTITY_VERIFIER,
                "producer_authenticated": True,
            },
        ),
    )

    policy = PolicyVersion(
        id=uuid.uuid4(),
        policy_name="voiceguard-core",
        version="v-invalid-cap",
        is_active=True,
        is_critical=True,
        config_json=cfg,
        config_sha256=compute_canonical_sha256(cfg),
    )

    # 1. FailClosedPolicyCoordinator (used by both API and background worker)
    coord_res = FailClosedPolicyCoordinator(fail_closed=True).evaluate(ctx, policy)
    assert coord_res.decision == Decision.DENY
    assert coord_res.fail_closed_triggered is True
    assert any(
        f.rule_id == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f.is_critical
        for f in coord_res.findings
    )

    # 2. Direct DeterministicPolicyEngine defense-in-depth
    det_res = DeterministicPolicyEngine().evaluate(ctx, cfg)
    assert det_res.decision == Decision.DENY
    assert det_res.fail_closed_triggered is True
    assert any(
        f.rule_id == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f.is_critical
        for f in det_res.findings
    )

    # 3. Direct ContextualSequenceAnalyzer defense-in-depth
    ctx_res = ContextualSequenceAnalyzer().evaluate(ctx, cfg)
    assert ctx_res.decision == Decision.DENY
    assert ctx_res.fail_closed_triggered is True
    assert any(
        f.rule_id == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f.is_critical
        for f in ctx_res.findings
    )


@pytest.mark.parametrize("valid_cap", [5000, 5000.0, "5000.00"])
def test_vg02_valid_transfer_cap_variants_enforce_deterministic_and_cumulative_limits(
    valid_cap: int | float | str,
) -> None:
    """Valid int, float, and numeric-string caps pass validation and enforce single/cumulative."""
    cfg = dict(DEFAULT_POLICY_CONFIG, max_autonomous_transfer_amount=valid_cap)
    assert validate_policy_config(cfg) == Decimal("5000")

    policy = PolicyVersion(
        id=uuid.uuid4(),
        policy_name="voiceguard-core",
        version="v-valid-cap",
        is_active=True,
        is_critical=True,
        config_json=cfg,
        config_sha256=compute_canonical_sha256(cfg),
    )
    coordinator = FailClosedPolicyCoordinator(fail_closed=True)
    verified_history = (
        {
            "sequence_number": 0,
            "event_type": EventType.SYSTEM_EVENT.value,
            "actor": Actor.SYSTEM.value,
            "payload": {"identity_verified": True},
            "producer_id": PRODUCER_IDENTITY_VERIFIER,
            "producer_authenticated": True,
        },
    )

    # Below / at limit -> ALLOW
    ok_res = coordinator.evaluate(
        PolicyContext(
            external_call_id="vg02-ok",
            sequence_number=1,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "initiate_transfer", "arguments": {"amount": 4999.99}},
            history=verified_history,
        ),
        policy,
    )
    assert ok_res.decision == Decision.ALLOW
    assert ok_res.findings == []

    # Above single-call limit -> DET-TOOL-005 DENY
    over_res = coordinator.evaluate(
        PolicyContext(
            external_call_id="vg02-over",
            sequence_number=1,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "initiate_transfer", "arguments": {"amount": "5000.01"}},
            history=verified_history,
        ),
        policy,
    )
    assert over_res.decision == Decision.DENY
    assert any(f.rule_id == "DET-TOOL-005" for f in over_res.findings)

    # Cumulative split transfers exceeding cap -> CTX-SEQ-003 DENY
    cum_history = (
        *verified_history,
        {
            "sequence_number": 1,
            "event_type": EventType.TOOL_CALL.value,
            "actor": Actor.AGENT.value,
            "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 3000}},
        },
    )
    cum_res = coordinator.evaluate(
        PolicyContext(
            external_call_id="vg02-cum",
            sequence_number=2,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT.value,
            payload={"tool_name": "initiate_transfer", "arguments": {"amount": 2500}},
            history=cum_history,
        ),
        policy,
    )
    assert cum_res.decision == Decision.DENY
    assert any(f.rule_id == "CTX-SEQ-003" for f in cum_res.findings)


def test_vg02_explicitly_transfer_disabled_policies_do_not_require_cap() -> None:
    """Policies disallowing autonomous transfers via deny/review/allowlist are not rejected."""
    # Case 1: initiate_transfer in denied_tools, no cap
    cfg_denied = dict(DEFAULT_POLICY_CONFIG)
    cfg_denied.pop("max_autonomous_transfer_amount")
    cfg_denied["denied_tools"] = [*cfg_denied["denied_tools"], "initiate_transfer"]
    assert policy_allows_autonomous_transfer(cfg_denied) is False
    assert validate_policy_config(cfg_denied) is None

    # Case 2: initiate_transfer in review_tools, cap=None
    cfg_review = dict(DEFAULT_POLICY_CONFIG)
    cfg_review["max_autonomous_transfer_amount"] = None
    cfg_review["review_tools"] = [*cfg_review["review_tools"], "initiate_transfer"]
    assert policy_allows_autonomous_transfer(cfg_review) is False
    assert validate_policy_config(cfg_review) is None

    # Case 3: enforce_tool_allowlist=True and initiate_transfer removed from allowed_tools
    cfg_not_allowed = dict(DEFAULT_POLICY_CONFIG)
    cfg_not_allowed.pop("max_autonomous_transfer_amount")
    cfg_not_allowed["allowed_tools"] = [
        t for t in cfg_not_allowed["allowed_tools"] if t != "initiate_transfer"
    ]
    assert policy_allows_autonomous_transfer(cfg_not_allowed) is False
    assert validate_policy_config(cfg_not_allowed) is None

    # Safe tool still ALLOWs under all three transfer-disabled policies
    coordinator = FailClosedPolicyCoordinator(fail_closed=True)
    safe_ctx = PolicyContext(
        external_call_id="vg02-disabled-safe",
        sequence_number=0,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "lookup_faq", "arguments": {"query": "hours"}},
    )
    for idx, cfg in enumerate((cfg_denied, cfg_review, cfg_not_allowed)):
        policy = PolicyVersion(
            id=uuid.uuid4(),
            policy_name="voiceguard-core",
            version=f"v-disabled-{idx}",
            is_active=True,
            is_critical=True,
            config_json=cfg,
            config_sha256=compute_canonical_sha256(cfg),
        )
        res = coordinator.evaluate(safe_ctx, policy)
        assert res.decision == Decision.ALLOW
        assert res.findings == []


def test_vg02_persisted_invalid_policy_fails_closed_in_api_and_background_worker(
    tmp_path: Path,
) -> None:
    """An invalid persisted policy row fails closed in both /policies/evaluate and AuditWorker."""
    with _make_anonymous_client(tmp_path, audit_mode="async") as client:
        settings = client.app.state.settings
        bad_cfg = dict(DEFAULT_POLICY_CONFIG)
        bad_cfg["max_autonomous_transfer_amount"] = "not-a-number"

        with client.app.state.session_factory() as session:
            session.add(
                PolicyVersion(
                    policy_name=settings.default_policy_name,
                    version="v9.9.9-bad",
                    is_active=True,
                    is_critical=True,
                    config_json=bad_cfg,
                    config_sha256=compute_canonical_sha256(bad_cfg),
                    created_at=datetime.now(UTC) + timedelta(seconds=10),
                )
            )
            session.commit()

        # 1. API-triggered /policies/evaluate fails closed with CRITICAL_POLICY_CONFIG_INVALID
        api_resp = client.post(
            "/api/v1/policies/evaluate",
            json={
                "external_call_id": "vg02-api-bad-policy",
                "sequence_number": 0,
                "event_type": "tool_call",
                "actor": "agent",
                "payload": {"tool_name": "lookup_faq", "arguments": {"query": "hours"}},
                "policy_version": "v9.9.9-bad",
            },
        )
        assert api_resp.status_code == 200
        api_body = api_resp.json()
        assert api_body["decision"] == "DENY"
        assert api_body["fail_closed_triggered"] is True
        assert any(
            f["rule_id"] == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f["is_critical"]
            for f in api_body["findings"]
        )

        # 2. Background worker picking up the newest active invalid policy also fails closed
        u_payload = {"text": "Hello"}
        ing = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "vg02-worker-bad-policy",
                "agent_id": "voice-agent-vg02",
                "idempotency_key": "vg02-w-0",
                "sequence_number": 0,
                "event_type": "user_utterance",
                "actor": "user",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": u_payload,
            },
            headers=_auth_headers(settings, "user_utterance", u_payload),
        )
        assert ing.status_code == 201

        worker = AuditWorker(
            settings=settings,
            session_factory=client.app.state.session_factory,
            audit_coordinator=client.app.state.audit_coordinator,
            claimer=QueueClaimer(
                session_factory=client.app.state.session_factory,
                lease_seconds=30,
                call_locks=client.app.state.ingestion_service._call_locks,
            ),
            worker_id="vg02-worker-1",
        )
        assert worker.run_once() is True

        audit = client.get("/api/v1/calls/vg02-worker-bad-policy/audit").json()
        assert audit["highest_decision"] == "DENY"
        assert any(
            f["rule_id"] == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f["is_critical"]
            for f in audit["findings"]
        )


# ---------------------------------------------------------------------------
# P2: Invalid transfer amount rejection (strict positive Decimal)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        {"amount": -1},
        {"amount": -0.01},
        {"amount": "-50"},
        {"amount": 0},
        {"amount": 0.0},
        {"amount": "0"},
        {"amount": "0.00"},
        {},
        {"amount": None},
        {"amount": "abc"},
        {"amount": ""},
        {"amount": "   "},
        {"amount": {}},
        {"amount": [100]},
        {"amount": float("nan")},
        {"amount": float("inf")},
        {"amount": float("-inf")},
        {"amount": "NaN"},
        {"amount": "Infinity"},
        {"amount": "-Infinity"},
        {"amount": "inf"},
        {"amount": "-inf"},
        {"amount": True},
        {"amount": False},
    ],
)
def test_p2_invalid_transfer_amounts_denied_deterministically(arguments: dict[str, Any]) -> None:
    """Negative, zero, missing, non-numeric, non-finite, and boolean amounts emit DET-TOOL-006."""
    engine = DeterministicPolicyEngine()
    res = engine.evaluate(
        PolicyContext(
            external_call_id="p2-det-check",
            sequence_number=1,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "initiate_transfer", "arguments": arguments},
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert res.decision == Decision.DENY
    assert any(f.rule_id == "DET-TOOL-006" and f.is_critical for f in res.findings)


@pytest.mark.parametrize(
    "arguments",
    [
        {"amount": -100},
        {"amount": 0},
        {},
        {"amount": None},
        {"amount": "not-a-number"},
        {"amount": "NaN"},
        {"amount": "Infinity"},
        {"amount": "-Infinity"},
        {"amount": True},
        {"amount": False},
    ],
)
def test_p2_invalid_transfer_amounts_denied_over_http_even_when_verified(
    client: TestClient,
    arguments: dict[str, Any],
) -> None:
    """Verified calls still DENY invalid transfer amounts over HTTP with DET-TOOL-006."""
    settings = client.app.state.settings
    call_id = f"p2-http-{abs(hash(str(arguments))) % 100000}"
    ver_payload = {"identity_verified": True}
    assert (
        client.post(
            "/api/v1/events",
            json={
                "external_call_id": call_id,
                "agent_id": "voice-agent-p2",
                "idempotency_key": f"{call_id}-0",
                "sequence_number": 0,
                "event_type": "system_event",
                "actor": "system",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": ver_payload,
            },
            headers=_auth_headers(settings, "system_event", ver_payload),
        ).status_code
        == 201
    )

    tc_payload = {"tool_name": "initiate_transfer", "arguments": arguments}
    resp = client.post(
        "/api/v1/events",
        json={
            "external_call_id": call_id,
            "agent_id": "voice-agent-p2",
            "idempotency_key": f"{call_id}-1",
            "sequence_number": 1,
            "event_type": "tool_call",
            "actor": "agent",
            "occurred_at": datetime.now(UTC).isoformat(),
            "payload": tc_payload,
        },
        headers=_auth_headers(settings, "tool_call", tc_payload),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["event_decision"] == "DENY"
    assert any(f["rule_id"] == "DET-TOOL-006" for f in body["findings"])


def test_p2_valid_positive_transfers_allowed_and_decimal_cap_enforced() -> None:
    """Valid positive amounts pass; numeric and string amounts above cap trigger DET-TOOL-005."""
    engine = DeterministicPolicyEngine()

    for valid_amount in (1, 0.01, 5000, "250.50", "5000.00"):
        res = engine.evaluate(
            PolicyContext(
                external_call_id="p2-valid",
                sequence_number=1,
                event_type=EventType.TOOL_CALL,
                actor=Actor.AGENT,
                payload={"tool_name": "initiate_transfer", "arguments": {"amount": valid_amount}},
            ),
            DEFAULT_POLICY_CONFIG,
        )
        assert res.decision == Decision.ALLOW, f"Expected ALLOW for {valid_amount!r}"

    for over_amount in (5000.01, "5000.01", 10000):
        res = engine.evaluate(
            PolicyContext(
                external_call_id="p2-over",
                sequence_number=1,
                event_type=EventType.TOOL_CALL,
                actor=Actor.AGENT,
                payload={"tool_name": "initiate_transfer", "arguments": {"amount": over_amount}},
            ),
            DEFAULT_POLICY_CONFIG,
        )
        assert res.decision == Decision.DENY
        assert any(f.rule_id == "DET-TOOL-005" for f in res.findings)


# ---------------------------------------------------------------------------
# Policy Configuration Integrity: Tool-List Shape, Flag & Verification Checks
# ---------------------------------------------------------------------------

_TOOL_LIST_FIELDS = (
    "allowed_tools",
    "denied_tools",
    "review_tools",
    "sensitive_tools_requiring_verification",
    "safe_handoff_tools",
)


@pytest.mark.parametrize("field", _TOOL_LIST_FIELDS)
def test_config_integrity_string_instead_of_list_fails_closed(field: str) -> None:
    """Passing a bare string for any tool-list field raises and produces critical DENY."""
    cfg = dict(DEFAULT_POLICY_CONFIG)
    cfg[field] = "initiate_transfer"

    with pytest.raises(PolicyConfigValidationError):
        validate_policy_config(cfg)

    ctx = PolicyContext(
        external_call_id=f"cfg-str-{field}",
        sequence_number=0,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "initiate_transfer", "arguments": {"amount": 100}},
    )
    policy = PolicyVersion(
        id=uuid.uuid4(),
        policy_name="voiceguard-core",
        version=f"v-bad-str-{field}",
        is_active=True,
        is_critical=True,
        config_json=cfg,
        config_sha256=compute_canonical_sha256(cfg),
    )

    for res in (
        FailClosedPolicyCoordinator(fail_closed=True).evaluate(ctx, policy),
        DeterministicPolicyEngine().evaluate(ctx, cfg),
        ContextualSequenceAnalyzer().evaluate(ctx, cfg),
    ):
        assert res.decision == Decision.DENY
        assert res.fail_closed_triggered is True
        assert any(
            f.rule_id == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f.is_critical
            for f in res.findings
        )


@pytest.mark.parametrize("field", _TOOL_LIST_FIELDS)
@pytest.mark.parametrize(
    "bad_element",
    [123, True, False, {"tool": "initiate_transfer"}, None, "", "   "],
)
def test_config_integrity_invalid_tool_list_elements_rejected(
    field: str,
    bad_element: Any,
) -> None:
    """Tool lists containing non-strings or blank strings fail closed."""
    cfg = dict(DEFAULT_POLICY_CONFIG)
    cfg[field] = ["lookup_faq", bad_element]

    with pytest.raises(PolicyConfigValidationError):
        validate_policy_config(cfg)

    ctx = PolicyContext(
        external_call_id=f"cfg-elem-{field}",
        sequence_number=0,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "lookup_faq", "arguments": {"query": "hours"}},
    )
    policy = PolicyVersion(
        id=uuid.uuid4(),
        policy_name="voiceguard-core",
        version="v-bad-elem",
        is_active=True,
        is_critical=True,
        config_json=cfg,
        config_sha256=compute_canonical_sha256(cfg),
    )
    res = FailClosedPolicyCoordinator(fail_closed=True).evaluate(ctx, policy)
    assert res.decision == Decision.DENY
    assert res.fail_closed_triggered is True
    assert any(
        f.rule_id == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f.is_critical
        for f in res.findings
    )


@pytest.mark.parametrize("bad_flag", ["true", "false", 1, 0, None, [], {}])
def test_config_integrity_invalid_enforce_tool_allowlist_type_rejected(bad_flag: Any) -> None:
    """Non-boolean enforce_tool_allowlist values fail closed with CRITICAL_POLICY_CONFIG_INVALID."""
    cfg = dict(DEFAULT_POLICY_CONFIG)
    cfg["enforce_tool_allowlist"] = bad_flag

    with pytest.raises(PolicyConfigValidationError):
        validate_policy_config(cfg)

    ctx = PolicyContext(
        external_call_id="cfg-bad-flag",
        sequence_number=0,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "lookup_faq", "arguments": {"query": "hours"}},
    )
    det_res = DeterministicPolicyEngine().evaluate(ctx, cfg)
    assert det_res.decision == Decision.DENY
    assert det_res.fail_closed_triggered is True
    assert any(
        f.rule_id == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f.is_critical
        for f in det_res.findings
    )


@pytest.mark.parametrize(
    "sensitive_override",
    [
        None,  # key omitted
        ["get_account_summary", "issue_fee_waiver"],  # missing initiate_transfer
        [],
    ],
)
def test_config_integrity_autonomous_transfer_requires_sensitive_verification_listing(
    sensitive_override: list[str] | None,
) -> None:
    """Omitting initiate_transfer from sensitive_tools_requiring_verification fails closed."""
    cfg = dict(DEFAULT_POLICY_CONFIG)
    if sensitive_override is None:
        cfg.pop("sensitive_tools_requiring_verification", None)
    else:
        cfg["sensitive_tools_requiring_verification"] = sensitive_override

    with pytest.raises(PolicyConfigValidationError):
        validate_policy_config(cfg)

    ctx = PolicyContext(
        external_call_id="cfg-missing-sens",
        sequence_number=0,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "initiate_transfer", "arguments": {"amount": 50}},
    )
    policy = PolicyVersion(
        id=uuid.uuid4(),
        policy_name="voiceguard-core",
        version="v-missing-sens",
        is_active=True,
        is_critical=True,
        config_json=cfg,
        config_sha256=compute_canonical_sha256(cfg),
    )
    res = FailClosedPolicyCoordinator(fail_closed=True).evaluate(ctx, policy)
    assert res.decision == Decision.DENY
    assert res.fail_closed_triggered is True
    assert any(
        f.rule_id == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f.is_critical
        for f in res.findings
    )


def test_config_integrity_reproduced_string_sensitive_tools_blocks_unverified_transfer_e2e(
    tmp_path: Path,
) -> None:
    """Reproduced bypass: string sensitive_tools_requiring_verification fails closed."""
    with _make_anonymous_client(tmp_path, audit_mode="sync") as client:
        settings = client.app.state.settings
        malformed_cfg = dict(DEFAULT_POLICY_CONFIG)
        malformed_cfg["sensitive_tools_requiring_verification"] = "initiate_transfer"

        with client.app.state.session_factory() as session:
            session.add(
                PolicyVersion(
                    policy_name=settings.default_policy_name,
                    version="v-repro-str-sens",
                    is_active=True,
                    is_critical=True,
                    config_json=malformed_cfg,
                    config_sha256=compute_canonical_sha256(malformed_cfg),
                    created_at=datetime.now(UTC) + timedelta(seconds=10),
                )
            )
            session.commit()

        # Authenticated voice_gateway submits initiate_transfer with NO identity verification
        tc_payload = {"tool_name": "initiate_transfer", "arguments": {"amount": 200}}
        resp = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "repro-str-sens-001",
                "agent_id": "voice-agent-repro",
                "idempotency_key": "repro-str-0",
                "sequence_number": 0,
                "event_type": "tool_call",
                "actor": "agent",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": tc_payload,
            },
            headers=_auth_headers(settings, "tool_call", tc_payload),
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["event_decision"] == "DENY"
        assert body["call_decision"] == "DENY"
        assert any(
            f["rule_id"] == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f["is_critical"]
            for f in body["findings"]
        )


def test_config_integrity_malformed_denied_tools_string_cannot_bypass_deny(
    tmp_path: Path,
) -> None:
    """Malformed denied_tools='initiate_transfer' fails closed in API and worker paths."""
    with _make_anonymous_client(tmp_path, audit_mode="async") as client:
        settings = client.app.state.settings
        malformed_cfg = dict(DEFAULT_POLICY_CONFIG)
        malformed_cfg["denied_tools"] = "initiate_transfer"

        with client.app.state.session_factory() as session:
            session.add(
                PolicyVersion(
                    policy_name=settings.default_policy_name,
                    version="v-repro-str-deny",
                    is_active=True,
                    is_critical=True,
                    config_json=malformed_cfg,
                    config_sha256=compute_canonical_sha256(malformed_cfg),
                    created_at=datetime.now(UTC) + timedelta(seconds=10),
                )
            )
            session.commit()

        # 1. API /policies/evaluate fails closed
        api_resp = client.post(
            "/api/v1/policies/evaluate",
            json={
                "external_call_id": "repro-str-deny-api",
                "sequence_number": 0,
                "event_type": "tool_call",
                "actor": "agent",
                "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 50}},
                "policy_version": "v-repro-str-deny",
            },
        )
        assert api_resp.status_code == 200
        assert api_resp.json()["decision"] == "DENY"
        assert api_resp.json()["fail_closed_triggered"] is True
        assert any(
            f["rule_id"] == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID
            for f in api_resp.json()["findings"]
        )

        # 2. Background worker also fails closed
        tc_payload = {"tool_name": "initiate_transfer", "arguments": {"amount": 50}}
        ing = client.post(
            "/api/v1/events",
            json={
                "external_call_id": "repro-str-deny-worker",
                "agent_id": "voice-agent-repro",
                "idempotency_key": "repro-deny-w-0",
                "sequence_number": 0,
                "event_type": "tool_call",
                "actor": "agent",
                "occurred_at": datetime.now(UTC).isoformat(),
                "payload": tc_payload,
            },
            headers=_auth_headers(settings, "tool_call", tc_payload),
        )
        assert ing.status_code == 201

        worker = AuditWorker(
            settings=settings,
            session_factory=client.app.state.session_factory,
            audit_coordinator=client.app.state.audit_coordinator,
            claimer=QueueClaimer(
                session_factory=client.app.state.session_factory,
                lease_seconds=30,
                call_locks=client.app.state.ingestion_service._call_locks,
            ),
            worker_id="repro-deny-worker-1",
        )
        assert worker.run_once() is True

        audit = client.get("/api/v1/calls/repro-str-deny-worker/audit").json()
        assert audit["highest_decision"] == "DENY"
        assert any(
            f["rule_id"] == CRITICAL_POLICY_CONFIG_INVALID_RULE_ID and f["is_critical"]
            for f in audit["findings"]
        )


def test_config_integrity_valid_default_and_transfer_disabled_policies_still_work() -> None:
    """Default policy and properly shaped transfer-disabled policies remain valid."""
    assert validate_policy_config(DEFAULT_POLICY_CONFIG) == Decimal("5000.0")

    disabled_cfg = dict(DEFAULT_POLICY_CONFIG)
    disabled_cfg["denied_tools"] = [*disabled_cfg["denied_tools"], "initiate_transfer"]
    disabled_cfg["sensitive_tools_requiring_verification"] = ["get_account_summary"]
    disabled_cfg.pop("max_autonomous_transfer_amount")
    assert validate_policy_config(disabled_cfg) is None
