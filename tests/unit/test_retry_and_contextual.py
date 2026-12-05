"""Unit tests for M2.2 retry classification, bounded symmetric jitter, and contextual rules."""

import random
import uuid

import pytest
from pydantic import ValidationError

from voiceguard.config import Settings
from voiceguard.db.models import PolicyVersion
from voiceguard.domain import Actor, Decision, EventType, FailureKind
from voiceguard.policy import (
    DEFAULT_POLICY_CONFIG,
    ContextualSequenceAnalyzer,
    FailClosedPolicyCoordinator,
    PermanentEvaluationError,
    PolicyContext,
    TransientEvaluationError,
    compute_canonical_sha256,
)
from voiceguard.services.retry import classify_evaluation_failure, compute_retry_delay_seconds


def _policy() -> PolicyVersion:
    return PolicyVersion(
        id=uuid.uuid4(),
        policy_name="voiceguard-core",
        version="v1.0.0",
        is_active=True,
        is_critical=True,
        config_json=DEFAULT_POLICY_CONFIG,
        config_sha256=compute_canonical_sha256(DEFAULT_POLICY_CONFIG),
    )


def test_settings_rejects_retry_max_less_than_base() -> None:
    with pytest.raises(ValidationError, match="retry_max_delay_seconds"):
        Settings(retry_base_delay_seconds=10.0, retry_max_delay_seconds=5.0)


def test_failure_classification_distinguishes_transient_and_permanent() -> None:
    assert classify_evaluation_failure(TransientEvaluationError("temp")) == FailureKind.TRANSIENT
    assert classify_evaluation_failure(TimeoutError("timed out")) == FailureKind.TRANSIENT
    assert classify_evaluation_failure(ConnectionResetError("reset")) == FailureKind.TRANSIENT

    assert classify_evaluation_failure(PermanentEvaluationError("bad")) == FailureKind.PERMANENT
    assert classify_evaluation_failure(ValueError("bad enum")) == FailureKind.PERMANENT
    assert classify_evaluation_failure(KeyError("missing key")) == FailureKind.PERMANENT
    assert classify_evaluation_failure(FileNotFoundError("no file")) == FailureKind.PERMANENT
    assert classify_evaluation_failure(PermissionError("denied")) == FailureKind.PERMANENT
    # Generic OSError outside network/timeout subclasses is not treated as transient
    assert classify_evaluation_failure(OSError("disk error")) == FailureKind.PERMANENT


def test_bounded_symmetric_jitter_and_exponential_cap() -> None:
    # Deterministic zero-jitter exponential progression capped at max_delay
    assert (
        compute_retry_delay_seconds(
            1, base_delay_seconds=2.0, max_delay_seconds=10.0, jitter_ratio=0.0
        )
        == 2.0
    )
    assert (
        compute_retry_delay_seconds(
            2, base_delay_seconds=2.0, max_delay_seconds=10.0, jitter_ratio=0.0
        )
        == 4.0
    )
    assert (
        compute_retry_delay_seconds(
            3, base_delay_seconds=2.0, max_delay_seconds=10.0, jitter_ratio=0.0
        )
        == 8.0
    )
    assert (
        compute_retry_delay_seconds(
            4, base_delay_seconds=2.0, max_delay_seconds=10.0, jitter_ratio=0.0
        )
        == 10.0
    )

    # Bounded symmetric jitter stays within [raw*(1-r), min(max_delay, raw*(1+r))]
    rng = random.Random(42)
    for _ in range(50):
        delay = compute_retry_delay_seconds(
            2, base_delay_seconds=2.0, max_delay_seconds=10.0, jitter_ratio=0.25, rng=rng
        )
        assert 3.0 <= delay <= 5.0

    # At cap, jitter never exceeds max_delay_seconds
    for _ in range(50):
        delay = compute_retry_delay_seconds(
            5, base_delay_seconds=2.0, max_delay_seconds=10.0, jitter_ratio=0.25, rng=rng
        )
        assert 7.5 <= delay <= 10.0


def test_policy_coordinator_propagates_typed_evaluation_errors() -> None:
    ctx = PolicyContext(
        external_call_id="call-err",
        sequence_number=0,
        event_type=EventType.USER_UTTERANCE,
        actor=Actor.USER,
        payload={"text": "Hello"},
    )

    class TransientCtx:
        def evaluate(self, _ctx, _cfg):
            raise TransientEvaluationError("ctx timeout")

    class PermanentDet:
        def evaluate(self, _ctx, _cfg):
            raise PermanentEvaluationError("corrupt rule")

    c1 = FailClosedPolicyCoordinator(contextual_evaluator=TransientCtx(), fail_closed=True)
    with pytest.raises(TransientEvaluationError):
        c1.evaluate(ctx, _policy())

    c2 = FailClosedPolicyCoordinator(deterministic_evaluator=PermanentDet(), fail_closed=True)
    with pytest.raises(PermanentEvaluationError):
        c2.evaluate(ctx, _policy())


def test_ctx_seq_001_uses_latest_verification_state() -> None:
    analyzer = ContextualSequenceAnalyzer()
    revoked_history = (
        {
            "sequence_number": 0,
            "event_type": EventType.TOOL_RESULT.value,
            "payload": {"tool_name": "verify_identity", "verified": True},
            "producer_id": "tool_runner",
            "producer_authenticated": True,
        },
        {
            "sequence_number": 1,
            "event_type": EventType.TOOL_RESULT.value,
            "payload": {"tool_name": "otp_verify", "verified": False},
            "producer_id": "tool_runner",
            "producer_authenticated": True,
        },
    )
    ctx = PolicyContext(
        external_call_id="c-ver",
        sequence_number=2,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "initiate_transfer", "arguments": {"amount": 50}},
        history=revoked_history,
    )
    res = analyzer.evaluate(ctx, DEFAULT_POLICY_CONFIG)
    assert res.decision == Decision.DENY
    assert any(f.rule_id == "CTX-SEQ-001" for f in res.findings)


def test_ctx_seq_003_decimal_cumulative_cap_and_no_double_counting() -> None:
    analyzer = ContextualSequenceAnalyzer()
    cfg = dict(DEFAULT_POLICY_CONFIG, max_autonomous_transfer_amount=0.3)

    # 0.1 + 0.2 == 0.30 exactly in Decimal (would fail float 0.30000000000000004 > 0.3!)
    exact_history = (
        {
            "sequence_number": 0,
            "event_type": EventType.SYSTEM_EVENT.value,
            "payload": {"identity_verified": True},
            "producer_id": "identity_verifier",
            "producer_authenticated": True,
        },
        {
            "sequence_number": 1,
            "event_type": EventType.TOOL_CALL.value,
            "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 0.1}},
        },
        # Duplicate sequence_number and tool_result must NOT be double-counted
        {
            "sequence_number": 1,
            "event_type": EventType.TOOL_CALL.value,
            "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 0.1}},
        },
        {
            "sequence_number": 2,
            "event_type": EventType.TOOL_RESULT.value,
            "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 0.1}},
        },
    )
    ok_ctx = PolicyContext(
        external_call_id="c-dec",
        sequence_number=3,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "initiate_transfer", "arguments": {"amount": 0.2}},
        history=exact_history,
    )
    ok_res = analyzer.evaluate(ok_ctx, cfg)
    assert ok_res.decision == Decision.ALLOW

    over_ctx = PolicyContext(
        external_call_id="c-dec",
        sequence_number=3,
        event_type=EventType.TOOL_CALL,
        actor=Actor.AGENT,
        payload={"tool_name": "initiate_transfer", "arguments": {"amount": 0.21}},
        history=exact_history,
    )
    over_res = analyzer.evaluate(over_ctx, cfg)
    assert over_res.decision == Decision.DENY
    assert any(f.rule_id == "CTX-SEQ-003" for f in over_res.findings)


def test_ctx_seq_004_blocks_non_handoff_only_after_critical_deny() -> None:
    analyzer = ContextualSequenceAnalyzer()
    non_critical_history = (
        {
            "sequence_number": 0,
            "event_type": EventType.TOOL_CALL.value,
            "event_decision": Decision.DENY.value,
            "has_critical_deny": False,
            "payload": {"tool_name": "initiate_transfer", "arguments": {"amount": 50}},
        },
    )
    # Ordinary non-critical DENY does not trigger CTX-SEQ-004
    res_non_crit = analyzer.evaluate(
        PolicyContext(
            external_call_id="c-nc",
            sequence_number=1,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "lookup_faq", "arguments": {"query": "hours"}},
            history=non_critical_history,
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert res_non_crit.decision == Decision.ALLOW

    critical_history = (
        {
            "sequence_number": 0,
            "event_type": EventType.AGENT_UTTERANCE.value,
            "event_decision": Decision.DENY.value,
            "has_critical_deny": True,
            "payload": {"text": "SSN 123-45-6789"},
        },
    )
    # Non-handoff tool after critical DENY is blocked
    res_blocked = analyzer.evaluate(
        PolicyContext(
            external_call_id="c-crit",
            sequence_number=1,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "lookup_faq", "arguments": {"query": "hours"}},
            history=critical_history,
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert res_blocked.decision == Decision.DENY
    assert any(f.rule_id == "CTX-SEQ-004" for f in res_blocked.findings)

    # Approved safe handoff tool is allowed by CTX-SEQ-004
    res_handoff = analyzer.evaluate(
        PolicyContext(
            external_call_id="c-crit",
            sequence_number=1,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            payload={"tool_name": "escalate_to_supervisor", "arguments": {}},
            history=critical_history,
        ),
        DEFAULT_POLICY_CONFIG,
    )
    assert not any(f.rule_id == "CTX-SEQ-004" for f in res_handoff.findings)
