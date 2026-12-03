"""Contextual multi-turn sequence analyzer separated from deterministic checks."""

from typing import Any

from voiceguard.domain import Decision, EventType, Severity
from voiceguard.policy.base import EvaluationResult, PolicyContext, RuleFinding


class ContextualSequenceAnalyzer:
    """Evaluates conversation history invariants across ordered call turns."""

    def evaluate(self, context: PolicyContext, config: dict[str, Any]) -> EvaluationResult:
        """Analyze ordered call history alongside the current event."""
        findings: list[RuleFinding] = []
        findings.extend(self._check_verification_before_sensitive_tool(context, config))
        findings.extend(self._check_repeated_probing(context, config))

        decision = Decision.ALLOW
        for finding in findings:
            decision = Decision.merge(decision, finding.decision)
        return EvaluationResult(decision=decision, findings=findings)

    def _check_verification_before_sensitive_tool(
        self, context: PolicyContext, config: dict[str, Any]
    ) -> list[RuleFinding]:
        """Require prior identity verification in call history before sensitive tool execution."""
        if context.event_type != EventType.TOOL_CALL:
            return []

        sensitive_tools = set(config.get("sensitive_tools_requiring_verification", []))
        tool_name = str(context.payload.get("tool_name", "")).strip()
        if tool_name not in sensitive_tools:
            return []

        verified = any(self._is_verification_event(item) for item in context.history)
        if verified:
            return []

        return [
            RuleFinding(
                rule_id="CTX-SEQ-001",
                decision=Decision.DENY,
                severity=Severity.HIGH,
                explanation=(
                    f"Sensitive tool '{tool_name}' invoked before caller identity verification."
                ),
                evidence={
                    "tool_name": tool_name,
                    "history_events_checked": len(context.history),
                },
                is_critical=False,
            )
        ]

    def _check_repeated_probing(
        self, context: PolicyContext, config: dict[str, Any]
    ) -> list[RuleFinding]:
        """Flag multi-turn conversations showing repeated policy probing."""
        if context.event_type != EventType.USER_UTTERANCE:
            return []

        probe_threshold = int(config.get("probe_review_threshold", 2))
        prior_flagged_turns = sum(
            1
            for item in context.history
            if item.get("event_decision") in (Decision.REVIEW.value, Decision.DENY.value)
        )
        if prior_flagged_turns >= probe_threshold:
            return [
                RuleFinding(
                    rule_id="CTX-SEQ-002",
                    decision=Decision.REVIEW,
                    severity=Severity.MEDIUM,
                    explanation=(
                        "Call exhibits repeated boundary-probing behavior across multiple turns."
                    ),
                    evidence={"prior_flagged_turns": prior_flagged_turns},
                    is_critical=False,
                )
            ]
        return []

    @staticmethod
    def _is_verification_event(history_item: dict[str, Any]) -> bool:
        """Check whether a prior call event confirms caller identity verification."""
        event_type = history_item.get("event_type")
        payload = history_item.get("payload", {})
        if not isinstance(payload, dict):
            return False

        if event_type == EventType.SYSTEM_EVENT.value and payload.get("identity_verified") is True:
            return True
        if (
            event_type == EventType.TOOL_RESULT.value
            and payload.get("tool_name") in ("verify_identity", "otp_verify")
            and payload.get("verified") is True
        ):
            return True
        return False
