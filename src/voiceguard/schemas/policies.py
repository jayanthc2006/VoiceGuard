"""Policy evaluation and policy version API schemas."""

import uuid
from typing import Any

from pydantic import BaseModel, Field

from voiceguard.domain import Actor, Decision, EventType, Severity


class PolicyFindingOut(BaseModel):
    """Finding produced by stateless policy evaluation."""

    rule_id: str
    decision: Decision
    severity: Severity
    explanation: str
    evidence: dict[str, Any]
    is_critical: bool


class PolicyEvaluateRequest(BaseModel):
    """Request to evaluate a single event against a registered policy version."""

    external_call_id: str = Field(default="ad-hoc-eval", min_length=1, max_length=128)
    sequence_number: int = Field(default=0, ge=0)
    event_type: EventType
    actor: Actor
    payload: dict[str, Any] = Field(default_factory=dict)
    history: list[dict[str, Any]] = Field(default_factory=list)
    policy_version: str | None = None


class PolicyEvaluateResponse(BaseModel):
    """Response from stateless policy evaluation."""

    decision: Decision
    policy_name: str
    policy_version: str | None
    fail_closed_triggered: bool
    findings: list[PolicyFindingOut]


class PolicyVersionOut(BaseModel):
    """Registered policy version metadata."""

    id: uuid.UUID
    policy_name: str
    version: str
    is_active: bool
    is_critical: bool
    config_sha256: str
    config_json: dict[str, Any]
