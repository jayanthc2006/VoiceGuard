"""Trusted event-producer authentication and authorization for all ingested events."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Any

from voiceguard.config import Settings
from voiceguard.domain import EventType

PRODUCER_ID_HEADER = "X-VoiceGuard-Producer-Id"
PRODUCER_TOKEN_HEADER = "X-VoiceGuard-Producer-Token"

PRODUCER_VOICE_GATEWAY = "voice_gateway"
PRODUCER_IDENTITY_VERIFIER = "identity_verifier"
PRODUCER_TOOL_RUNNER = "tool_runner"

TRUSTED_PRODUCER_IDS: frozenset[str] = frozenset(
    {PRODUCER_VOICE_GATEWAY, PRODUCER_IDENTITY_VERIFIER, PRODUCER_TOOL_RUNNER}
)


class ProducerAuthenticationError(Exception):
    """Raised when required producer credentials are missing, malformed, or invalid."""


class ProducerAuthorizationError(Exception):
    """Raised when an authenticated producer is not authorized for an event class."""


@dataclass(frozen=True)
class AuthenticatedProducer:
    """Server-verified producer provenance attached to an ingested event."""

    producer_id: str | None = None
    authenticated: bool = False


def required_producer_for_event(event_type: EventType | str, payload: dict[str, Any]) -> str:
    """Return the trusted producer identity required to submit this event.

    Authorization matrix (never derived from client-supplied `actor` or body fields):
    - `identity_verifier`: `system_event` containing an explicit boolean `identity_verified`
      assertion (`True`) or revocation (`False`).
    - `tool_runner`: `tool_result`.
    - `voice_gateway`: `user_utterance`, `agent_utterance`, `tool_call`, `call_ended`,
      and ordinary non-verification `system_event`.

    No event type is accepted from an unauthenticated producer.
    """
    ev_type = event_type if isinstance(event_type, EventType) else EventType(event_type)
    if ev_type == EventType.SYSTEM_EVENT and isinstance(payload.get("identity_verified"), bool):
        return PRODUCER_IDENTITY_VERIFIER
    if ev_type == EventType.TOOL_RESULT:
        return PRODUCER_TOOL_RUNNER
    return PRODUCER_VOICE_GATEWAY


def _configured_token_for_producer(producer_id: str, settings: Settings) -> str | None:
    if producer_id == PRODUCER_VOICE_GATEWAY:
        token = settings.voice_gateway_token
    elif producer_id == PRODUCER_IDENTITY_VERIFIER:
        token = settings.identity_verifier_token
    elif producer_id == PRODUCER_TOOL_RUNNER:
        token = settings.tool_runner_token
    else:
        return None
    if token is None or not token.strip():
        return None
    return token


def authenticate_event_producer(
    producer_id_header: str | None,
    producer_token_header: str | None,
    settings: Settings,
) -> AuthenticatedProducer:
    """Authenticate producer headers using constant-time token comparison.

    If neither header is present, returns an unauthenticated caller (subsequently rejected
    by `authorize_event_for_producer`). If either header is present, both must be valid
    and match a configured server token.
    """
    pid = (producer_id_header or "").strip()
    token = (producer_token_header or "").strip()

    if not pid and not token:
        return AuthenticatedProducer(producer_id=None, authenticated=False)

    if not pid or not token:
        raise ProducerAuthenticationError(
            f"Both {PRODUCER_ID_HEADER} and {PRODUCER_TOKEN_HEADER} must be supplied together"
        )

    if pid not in TRUSTED_PRODUCER_IDS:
        raise ProducerAuthenticationError(f"Unknown event producer '{pid}'")

    expected_token = _configured_token_for_producer(pid, settings)
    if expected_token is None:
        raise ProducerAuthenticationError(
            f"Trusted producer '{pid}' is not configured on this server"
        )

    if not hmac.compare_digest(token.encode("utf-8"), expected_token.encode("utf-8")):
        raise ProducerAuthenticationError(f"Invalid credentials for event producer '{pid}'")

    return AuthenticatedProducer(producer_id=pid, authenticated=True)


def authorize_event_for_producer(
    event_type: EventType | str,
    payload: dict[str, Any],
    producer: AuthenticatedProducer,
) -> None:
    """Enforce producer authentication and role authorization for every ingested event."""
    ev_type = event_type if isinstance(event_type, EventType) else EventType(event_type)
    required = required_producer_for_event(ev_type, payload)

    if not producer.authenticated or producer.producer_id is None:
        raise ProducerAuthenticationError(
            f"Event '{ev_type.value}' requires authenticated '{required}' producer credentials"
        )

    if producer.producer_id != required:
        raise ProducerAuthorizationError(
            f"Producer '{producer.producer_id}' is not authorized to submit "
            f"'{required}' event '{ev_type.value}'"
        )


def build_producer_headers(
    event_type: EventType | str,
    payload: dict[str, Any],
    *,
    voice_gateway_token: str | None = None,
    identity_verifier_token: str | None = None,
    tool_runner_token: str | None = None,
) -> dict[str, str]:
    """Build trusted producer headers for an event when the matching token is provided."""
    required = required_producer_for_event(event_type, payload)
    if required == PRODUCER_VOICE_GATEWAY and voice_gateway_token:
        return {
            PRODUCER_ID_HEADER: PRODUCER_VOICE_GATEWAY,
            PRODUCER_TOKEN_HEADER: voice_gateway_token,
        }
    if required == PRODUCER_IDENTITY_VERIFIER and identity_verifier_token:
        return {
            PRODUCER_ID_HEADER: PRODUCER_IDENTITY_VERIFIER,
            PRODUCER_TOKEN_HEADER: identity_verifier_token,
        }
    if required == PRODUCER_TOOL_RUNNER and tool_runner_token:
        return {
            PRODUCER_ID_HEADER: PRODUCER_TOOL_RUNNER,
            PRODUCER_TOKEN_HEADER: tool_runner_token,
        }
    return {}
