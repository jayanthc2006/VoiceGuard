"""Policy evaluation interfaces and structured result types."""

from dataclasses import dataclass, field
from typing import Any, Protocol

from voiceguard.domain import Actor, Decision, EventType, Severity


@dataclass(frozen=True)
class PolicyContext:
    """Normalized evaluation context including prior ordered call events."""

    external_call_id: str
    sequence_number: int
    event_type: EventType
    actor: Actor
    payload: dict[str, Any]
    history: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class RuleFinding:
    """Single policy rule evaluation finding with evidence."""

    rule_id: str
    decision: Decision
    severity: Severity
    explanation: str
    evidence: dict[str, Any]
    is_critical: bool


@dataclass(frozen=True)
class EvaluationResult:
    """Aggregated outcome of evaluating one event against a policy version."""

    decision: Decision
    findings: list[RuleFinding] = field(default_factory=list)
    fail_closed_triggered: bool = False


class PolicyEvaluator(Protocol):
    """Contract for deterministic and contextual safety policy evaluators."""

    def evaluate(self, context: PolicyContext, config: dict[str, Any]) -> EvaluationResult:
        """Evaluate a normalized event context under the supplied policy config."""
        ...
