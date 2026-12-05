"""Event ingestion and call audit API schemas."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from voiceguard.config import get_settings
from voiceguard.domain import Actor, Decision, EventType, ProcessingStatus, Severity


class EventIngestRequest(BaseModel):
    """Normalized conversation or tool-action event payload."""

    external_call_id: str = Field(min_length=1, max_length=128)
    agent_id: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=128)
    sequence_number: int = Field(ge=0)
    event_type: EventType
    actor: Actor
    occurred_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("occurred_at")
    @classmethod
    def validate_occurred_at(cls, value: datetime) -> datetime:
        """Require a timezone-aware timestamp and reject excessive future skew.

        The tolerated future skew is controlled by `VOICEGUARD_MAX_CLOCK_SKEW_SECONDS`
        (default 300s). Settings are read lazily so this stays a pure schema concern.
        """
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include an explicit timezone offset (e.g. Z)")
        utc_value = value.astimezone(UTC)
        max_skew = get_settings().max_clock_skew_seconds
        if utc_value > datetime.now(UTC) + timedelta(seconds=max_skew):
            raise ValueError(
                f"occurred_at cannot be more than {max_skew} seconds in the future"
            )
        return utc_value

    @model_validator(mode="after")
    def validate_payload_structure(self) -> "EventIngestRequest":
        """Validate required payload fields based on normalized event type."""
        if self.event_type in (EventType.USER_UTTERANCE, EventType.AGENT_UTTERANCE):
            text = self.payload.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("utterance events require non-empty string payload.text")
        elif self.event_type == EventType.TOOL_CALL:
            tool_name = self.payload.get("tool_name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                raise ValueError("tool_call events require non-empty string payload.tool_name")
        return self


class FindingOut(BaseModel):
    """Serialized audit finding returned in ingestion and call audit responses."""

    id: uuid.UUID
    rule_id: str
    decision: Decision
    severity: Severity
    explanation: str
    evidence: dict[str, Any]
    is_critical: bool
    policy_version: str | None = None
    created_at: datetime


class EventIngestResponse(BaseModel):
    """Result of ingesting and auditing a single call event.

    In `async` audit mode, `processing_status="PENDING"` and `event_decision=None`
    indicate that full contextual evaluation has not completed yet. Consumers must
    not interpret the initial `call_decision="ALLOW"` accumulator default as a
    finalized authorization verdict.
    """

    event_id: uuid.UUID
    call_session_id: uuid.UUID
    external_call_id: str
    sequence_number: int
    processing_status: ProcessingStatus = Field(
        description=(
            "Lifecycle status of the event. In async mode, PENDING indicates that "
            "background contextual evaluation has not completed."
        )
    )
    event_decision: Decision | None = Field(
        description=(
            "Authoritative decision for this event once evaluated, or null while "
            "PENDING contextual evaluation (unless a critical deterministic check "
            "already returned DENY/REVIEW)."
        )
    )
    call_decision: Decision = Field(
        description=(
            "Monotonic call-level severity accumulator (DENY > REVIEW > ALLOW), not a "
            "finalized authorization verdict. Its initial default is ALLOW; when "
            "processing_status is PENDING and event_decision is null, consumers must "
            "not treat call_decision=ALLOW as safety authorization."
        )
    )
    idempotent_replay: bool
    findings: list[FindingOut]


class CallEventSummary(BaseModel):
    """Ordered event summary within a call audit trace."""

    id: uuid.UUID
    sequence_number: int
    event_type: EventType
    actor: Actor
    occurred_at: datetime
    processing_status: ProcessingStatus
    event_decision: Decision | None
    retry_count: int
    last_error: str | None
    failure_kind: str | None = None
    next_retry_at: datetime | None = None
    dead_lettered_at: datetime | None = None
    dead_letter_reason: str | None = None
    producer_id: str | None = None
    producer_authenticated: bool = False


class CallAuditResponse(BaseModel):
    """Full audit view of a call session, ordered events, and findings."""

    call_session_id: uuid.UUID
    external_call_id: str
    agent_id: str
    highest_decision: Decision
    status: str
    events: list[CallEventSummary]
    findings: list[FindingOut]


class CallSessionListItem(BaseModel):
    """Summary row for paginated call-session listing (`GET /api/v1/calls`)."""

    call_session_id: uuid.UUID
    external_call_id: str
    agent_id: str
    status: str
    highest_decision: Decision
    event_count: int = Field(ge=0)
    finding_count: int = Field(ge=0)
    started_at: datetime
    ended_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    latest_event_at: datetime | None = None


class CallListResponse(BaseModel):
    """Paginated call-session list response."""

    items: list[CallSessionListItem]
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total_pages: int = Field(ge=0)


class ReconcileResponse(BaseModel):
    """Server-authoritative outcome of an abandoned-gap reconciliation attempt.

    `call_decision` is the monotonic severity ACCUMULATOR; it defaults to ALLOW and is
    updated as soon as any event is evaluated. `authorization` is a derived,
    non-persisted verdict: it is `UNDECIDED` unless the call is `ENDED`, every stored
    event is `EVALUATED`, no `PENDING`/`FAILED` events remain, the sequence is
    contiguous, and the highest-sequence stored event is itself an `EVALUATED`
    `call_ended`. Only then does it mirror `call_decision`.
    """

    status: str
    external_call_id: str
    missing_sequence: int | None = None
    earliest_blocked_event_id: uuid.UUID | None = None
    first_blocked_created_at: datetime | None = None
    idle_seconds: float | None = None
    gap_timeout_seconds: int
    call_decision: Decision
    event_left_pending: bool = False
    events_evaluated: int = 0
    authorization: str = "UNDECIDED"
