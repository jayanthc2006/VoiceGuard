"""In-process fault-injection wrapper around FailClosedPolicyCoordinator for M3.2 harness tests.

This module intentionally stays outside the production HTTP API: there is no HTTP
fault-injection endpoint in VoiceGuard. Instead, integration tests and controlled
in-process harnesses inject `FaultInjectingPolicyCoordinator` into `AuditCoordinator`
and `AuditWorker` via their existing constructor parameters.
"""

import threading
from dataclasses import dataclass
from typing import Literal

from voiceguard.db.models import PolicyVersion
from voiceguard.policy import (
    EvaluationResult,
    FailClosedPolicyCoordinator,
    PermanentEvaluationError,
    PolicyContext,
    TransientEvaluationError,
)
from voiceguard.workload.models import GroundTruthScenario

FaultKey = tuple[str, int]


@dataclass
class _FaultRule:
    failure_kind: Literal["transient", "permanent"]
    remaining_attempts: int


class FaultInjectingPolicyCoordinator:
    """Thread-safe wrapper that injects configured transient/permanent evaluation faults.

    Keyed by `(external_call_id, sequence_number)`. Once the configured `fail_attempts`
    have been raised for a key, subsequent calls delegate directly to the wrapped
    `FailClosedPolicyCoordinator`.
    """

    def __init__(self, delegate: FailClosedPolicyCoordinator | None = None) -> None:
        self._delegate = delegate or FailClosedPolicyCoordinator()
        self._lock = threading.Lock()
        self._rules: dict[FaultKey, _FaultRule] = {}
        self.injected_events: list[tuple[str, int, str]] = []

    def register_fault(
        self,
        *,
        external_call_id: str,
        sequence_number: int,
        failure_kind: Literal["transient", "permanent"],
        fail_attempts: int = 1,
    ) -> None:
        """Register a deterministic fault rule for a specific call event."""
        if fail_attempts <= 0:
            return
        key = (external_call_id, sequence_number)
        with self._lock:
            self._rules[key] = _FaultRule(
                failure_kind=failure_kind,
                remaining_attempts=fail_attempts,
            )

    def register_scenario_faults(
        self,
        scenario: GroundTruthScenario,
        external_call_id: str,
    ) -> int:
        """Register all `ev.fault` specs from a GroundTruthScenario for `external_call_id`."""
        count = 0
        for ev in scenario.events:
            if ev.fault is None or ev.fault.failure_kind is None or ev.fault.fail_attempts <= 0:
                continue
            self.register_fault(
                external_call_id=external_call_id,
                sequence_number=ev.sequence_number,
                failure_kind=ev.fault.failure_kind,
                fail_attempts=ev.fault.fail_attempts,
            )
            count += 1
        return count

    def clear(self) -> None:
        """Remove all pending fault rules and clear recorded injection history."""
        with self._lock:
            self._rules.clear()
            self.injected_events.clear()

    def evaluate(
        self,
        context: PolicyContext,
        policy: PolicyVersion | None,
    ) -> EvaluationResult:
        """Raise configured fault if remaining > 0, else delegate to real policy coordinator."""
        key = (context.external_call_id, context.sequence_number)
        failure_kind: Literal["transient", "permanent"] | None = None
        with self._lock:
            rule = self._rules.get(key)
            if rule is not None and rule.remaining_attempts > 0:
                failure_kind = rule.failure_kind
                rule.remaining_attempts -= 1
                if rule.remaining_attempts <= 0:
                    del self._rules[key]
                self.injected_events.append(
                    (context.external_call_id, context.sequence_number, failure_kind)
                )

        if failure_kind == "transient":
            raise TransientEvaluationError(
                f"Injected transient fault for {context.external_call_id} "
                f"seq={context.sequence_number}"
            )
        if failure_kind == "permanent":
            raise PermanentEvaluationError(
                f"Injected permanent fault for {context.external_call_id} "
                f"seq={context.sequence_number}"
            )

        return self._delegate.evaluate(context, policy)
