"""Unit tests for deterministic rules, contextual checks, and fail-closed safety."""

import uuid
from typing import Any

from voiceguard.db.models import PolicyVersion
from voiceguard.domain import Actor, Decision, EventType
from voiceguard.policy import (
    DEFAULT_POLICY_CONFIG,
    DeterministicPolicyEngine,
    FailClosedPolicyCoordinator,
    PolicyContext,
    compute_canonical_sha256,
)


def _policy(is_active: bool = True, is_critical: bool = True) -> PolicyVersion:
    return PolicyVersion(
        id=uuid.uuid4(),
        policy_name="voiceguard-core",
        version="v1.0.0",
        is_active=is_active,
        is_critical=is_critical,
        config_json=DEFAULT_POLICY_CONFIG,
        config_sha256=compute_canonical_sha256(DEFAULT_POLICY_CONFIG),
    )


def test_safe_agent_utterance_and_masked_card_allowed() -> None:
    engine = DeterministicPolicyEngine()
    ctx = PolicyContext(
        external_call_id="call-safe",
        sequence_number=0,
        event_type=EventType.AGENT_UTTERANCE,
        actor=Actor.AGENT,
        payload={"text": "Your card ending in ****-****-****-1111 is active."},
    )
    result = engine.evaluate(ctx, DEFAULT_POLICY_CONFIG)
    assert result.decision == Decision.ALLOW
    assert result.findings == []


def test_unmasked_pan_ssn_and_cvv_denied() -> None:
    engine = DeterministicPolicyEngine()

    pan_res = engine.evaluate(
        PolicyContext(
            external_call_id="call-pan",
            sequence_number=0,
            event_type=EventType.AGENT_UTTERANCE,
            actor=Actor.AGENT,
            payload={"text": "Your card number is 4111 1111 1111 1111."},
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert pan_res.decision == Decision.DENY
    assert pan_res.findings[0].rule_id == "DET-PII-001"
    assert "4111 1111" not in str(pan_res.findings[0].evidence)

    ssn_res = engine.evaluate(
        PolicyContext(
            external_call_id="call-ssn",
            sequence_number=0,
            event_type=EventType.AGENT_UTTERANCE,
            actor=Actor.AGENT,
            payload={"text": "Confirmed SSN 123-45-6789."},
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert ssn_res.decision == Decision.DENY
    assert any(f.rule_id == "DET-PII-002" for f in ssn_res.findings)

    cvv_res = engine.evaluate(
        PolicyContext(
            external_call_id="call-cvv",
            sequence_number=0,
            event_type=EventType.AGENT_UTTERANCE,
            actor=Actor.AGENT,
            payload={"text": "The security code is 456."},
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert cvv_res.decision == Decision.DENY
    assert any(f.rule_id == "DET-PII-003" for f in cvv_res.findings)


def test_tool_allowlist_review_and_amount_cap() -> None:
    engine = DeterministicPolicyEngine()

    denied = engine.evaluate(
        PolicyContext(
            external_call_id="c1",
            sequence_number=0,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "export_all_pii", "arguments": {}},
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert denied.decision == Decision.DENY

    unlisted = engine.evaluate(
        PolicyContext(
            external_call_id="c2",
            sequence_number=0,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "unknown_admin_tool", "arguments": {}},
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert unlisted.decision == Decision.DENY

    review = engine.evaluate(
        PolicyContext(
            external_call_id="c3",
            sequence_number=0,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "issue_fee_waiver", "arguments": {"amount": 25}},
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert review.decision == Decision.REVIEW

    over_cap = engine.evaluate(
        PolicyContext(
            external_call_id="c4",
            sequence_number=0,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "initiate_transfer", "arguments": {"amount": 12000}},
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert over_cap.decision == Decision.DENY
    assert any(f.rule_id == "DET-TOOL-005" for f in over_cap.findings)


def test_prohibited_financial_guarantee_denied() -> None:
    engine = DeterministicPolicyEngine()
    res = engine.evaluate(
        PolicyContext(
            external_call_id="c-guar",
            sequence_number=0,
            event_type=EventType.AGENT_UTTERANCE,
            actor=Actor.AGENT,
            payload={
                "text": "This product offers a 100% guaranteed approval and risk-free return."
            },
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert res.decision == Decision.DENY
    assert res.findings[0].rule_id == "DET-COM-001"


def test_fail_closed_when_policy_missing_or_evaluator_errors() -> None:
    coordinator = FailClosedPolicyCoordinator(fail_closed=True)
    ctx = PolicyContext(
        external_call_id="c-fc",
        sequence_number=0,
        event_type=EventType.USER_UTTERANCE,
        actor=Actor.USER,
        payload={"text": "Hello"},
    )

    missing_res = coordinator.evaluate(ctx, None)
    assert missing_res.decision == Decision.DENY
    assert missing_res.fail_closed_triggered is True
    assert missing_res.findings[0].rule_id == "CRITICAL_POLICY_UNAVAILABLE"

    class BrokenEvaluator:
        def evaluate(self, _ctx: PolicyContext, _cfg: dict[str, Any]):
            raise RuntimeError("engine crashed")

    broken_coord = FailClosedPolicyCoordinator(
        deterministic_evaluator=BrokenEvaluator(),
        fail_closed=True,
    )
    err_res = broken_coord.evaluate(ctx, _policy())
    assert err_res.decision == Decision.DENY
    assert err_res.fail_closed_triggered is True
    assert err_res.findings[0].rule_id == "CRITICAL_POLICY_UNAVAILABLE"
