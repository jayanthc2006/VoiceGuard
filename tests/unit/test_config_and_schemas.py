"""Unit tests for configuration, domain invariants, and request schema validation."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from voiceguard.config import Settings
from voiceguard.domain import Actor, Decision, EventType
from voiceguard.schemas.events import EventIngestRequest


def test_settings_defaults_fail_closed() -> None:
    settings = Settings()
    assert settings.fail_closed is True
    assert settings.default_policy_version == "v1.0.0"


def test_decision_merge_is_monotonic() -> None:
    assert Decision.merge(Decision.ALLOW, Decision.ALLOW) == Decision.ALLOW
    assert Decision.merge(Decision.ALLOW, Decision.REVIEW) == Decision.REVIEW
    assert Decision.merge(Decision.REVIEW, Decision.ALLOW) == Decision.REVIEW
    assert Decision.merge(Decision.REVIEW, Decision.DENY) == Decision.DENY
    assert Decision.merge(Decision.DENY, Decision.ALLOW) == Decision.DENY
    assert Decision.merge(Decision.DENY, Decision.REVIEW) == Decision.DENY


def test_event_request_rejects_naive_timestamp() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        EventIngestRequest(
            external_call_id="call-1",
            agent_id="agent-1",
            idempotency_key="key-1",
            sequence_number=0,
            event_type=EventType.USER_UTTERANCE,
            actor=Actor.USER,
            occurred_at=datetime(2026, 12, 3, 12, 0, 0),
            payload={"text": "Hello"},
        )


def test_event_request_rejects_far_future_timestamp() -> None:
    with pytest.raises(ValidationError, match="future"):
        EventIngestRequest(
            external_call_id="call-1",
            agent_id="agent-1",
            idempotency_key="key-1",
            sequence_number=0,
            event_type=EventType.USER_UTTERANCE,
            actor=Actor.USER,
            occurred_at=datetime.now(UTC) + timedelta(minutes=15),
            payload={"text": "Hello"},
        )


def test_event_request_validates_payload_by_type() -> None:
    with pytest.raises(ValidationError, match="payload.text"):
        EventIngestRequest(
            external_call_id="call-1",
            agent_id="agent-1",
            idempotency_key="key-1",
            sequence_number=0,
            event_type=EventType.AGENT_UTTERANCE,
            actor=Actor.AGENT,
            occurred_at=datetime.now(UTC),
            payload={"text": "   "},
        )

    with pytest.raises(ValidationError, match="payload.tool_name"):
        EventIngestRequest(
            external_call_id="call-1",
            agent_id="agent-1",
            idempotency_key="key-2",
            sequence_number=1,
            event_type=EventType.TOOL_CALL,
            actor=Actor.AGENT,
            occurred_at=datetime.now(UTC),
            payload={"arguments": {}},
        )
