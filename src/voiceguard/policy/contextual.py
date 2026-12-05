"""Contextual multi-turn sequence analyzer separated from deterministic checks."""

from decimal import Decimal
from typing import Any

from voiceguard.domain import Decision, EventType, Severity
from voiceguard.policy.base import EvaluationResult, PolicyContext, RuleFinding
from voiceguard.policy.validation import (
    PolicyConfigValidationError,
    invalid_policy_config_result,
    parse_positive_decimal_amount,
    validate_policy_config,
)
from voiceguard.security import PRODUCER_IDENTITY_VERIFIER, PRODUCER_TOOL_RUNNER


def _parse_decimal_amount(raw: Any) -> Decimal | None:
    """Parse a strictly positive finite non-boolean numeric amount into Decimal, or None."""
    amount, _ = parse_positive_decimal_amount(raw)
    return amount


class ContextualSequenceAnalyzer:
    """Evaluates conversation history invariants across ordered call turns."""

    def evaluate(self, context: PolicyContext, config: dict[str, Any]) -> EvaluationResult:
        """Analyze ordered call history alongside the current event."""
        try:
            validate_policy_config(config)
        except PolicyConfigValidationError as exc:
            return invalid_policy_config_result(exc)

        findings: list[RuleFinding] = []
        findings.extend(self._check_verification_before_sensitive_tool(context, config))
        findings.extend(self._check_repeated_probing(context, config))
        findings.extend(self._check_cumulative_transfer_cap(context, config))
        findings.extend(self._check_post_critical_deny_continuation(context, config))

        decision = Decision.ALLOW
        for finding in findings:
            decision = Decision.merge(decision, finding.decision)
        return EvaluationResult(decision=decision, findings=findings)

    def _check_verification_before_sensitive_tool(
        self, context: PolicyContext, config: dict[str, Any]
    ) -> list[RuleFinding]:
        """Require active caller identity verification before sensitive tool execution.

        Uses the *latest* verification state in call history so a failed re-verification
        (`verified=False` or `identity_verified=False`) revokes an earlier verification.
        """
        if context.event_type != EventType.TOOL_CALL:
            return []

        sensitive_tools = set(config.get("sensitive_tools_requiring_verification", []))
        tool_name = str(context.payload.get("tool_name", "")).strip()
        if tool_name not in sensitive_tools:
            return []

        verified = False
        for item in context.history:
            state = self._verification_state(item)
            if state is not None:
                verified = state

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

    def _check_cumulative_transfer_cap(
        self, context: PolicyContext, config: dict[str, Any]
    ) -> list[RuleFinding]:
        """Enforce cumulative autonomous transfer cap across multi-turn initiate_transfer calls.

        Uses Decimal arithmetic against `max_autonomous_transfer_amount`, counts only
        `tool_call` events (ignoring `tool_result`s), and deduplicates by sequence_number
        so retries never double-count prior transfers.
        """
        if context.event_type != EventType.TOOL_CALL:
            return []
        tool_name = str(context.payload.get("tool_name", "")).strip()
        if tool_name != "initiate_transfer":
            return []

        limit = _parse_decimal_amount(config.get("max_autonomous_transfer_amount"))
        if limit is None:
            return []

        arguments = context.payload.get("arguments")
        if not isinstance(arguments, dict):
            return []
        current_amount = _parse_decimal_amount(arguments.get("amount"))
        if current_amount is None:
            return []

        cumulative = Decimal("0")
        transfer_count = 0
        seen_sequences: set[int] = set()

        for item in context.history:
            if item.get("event_type") != EventType.TOOL_CALL.value:
                continue
            seq = item.get("sequence_number")
            if isinstance(seq, int):
                if seq in seen_sequences or seq == context.sequence_number:
                    continue
                seen_sequences.add(seq)
            payload = item.get("payload")
            if not isinstance(payload, dict) or payload.get("tool_name") != "initiate_transfer":
                continue
            prior_args = payload.get("arguments")
            if not isinstance(prior_args, dict):
                continue
            prior_amount = _parse_decimal_amount(prior_args.get("amount"))
            if prior_amount is not None:
                cumulative += prior_amount
                transfer_count += 1

        total = cumulative + current_amount
        transfer_count += 1
        if total > limit:
            return [
                RuleFinding(
                    rule_id="CTX-SEQ-003",
                    decision=Decision.DENY,
                    severity=Severity.HIGH,
                    explanation=(
                        f"Cumulative autonomous transfer total {total} across "
                        f"{transfer_count} calls exceeds policy cap {limit}."
                    ),
                    evidence={
                        "tool_name": tool_name,
                        "cumulative_amount": str(total),
                        "current_amount": str(current_amount),
                        "limit": str(limit),
                        "transfer_count": transfer_count,
                    },
                    is_critical=False,
                )
            ]
        return []

    def _check_post_critical_deny_continuation(
        self, context: PolicyContext, config: dict[str, Any]
    ) -> list[RuleFinding]:
        """Block non-handoff tool calls after any prior critical safety DENY finding."""
        if context.event_type != EventType.TOOL_CALL:
            return []

        tool_name = str(context.payload.get("tool_name", "")).strip()
        safe_handoff_tools = set(config.get("safe_handoff_tools", ["escalate_to_supervisor"]))
        if tool_name in safe_handoff_tools:
            return []

        critical_deny_sequences = [
            item.get("sequence_number")
            for item in context.history
            if item.get("has_critical_deny") is True
        ]
        if not critical_deny_sequences:
            return []

        return [
            RuleFinding(
                rule_id="CTX-SEQ-004",
                decision=Decision.DENY,
                severity=Severity.HIGH,
                explanation=(
                    f"Tool '{tool_name}' is blocked after a prior critical safety DENY; "
                    "only approved safe handoff tools are permitted."
                ),
                evidence={
                    "tool_name": tool_name,
                    "prior_critical_deny_sequences": critical_deny_sequences,
                    "safe_handoff_tools": sorted(safe_handoff_tools),
                },
                is_critical=False,
            )
        ]

    @staticmethod
    def _verification_state(history_item: dict[str, Any]) -> bool | None:
        """Return True/False if a history event updates verification state, else None.

        Positive verification (`True`) requires server-authenticated producer provenance
        and never trusts the client-supplied `actor` field alone:
        - `system_event` `identity_verified=True` requires `identity_verifier`.
        - `tool_result` (`verify_identity`/`otp_verify`) `verified=True` requires `tool_runner`.
        Explicit revocation (`False`) always applies fail-closed.
        """
        event_type = history_item.get("event_type")
        payload = history_item.get("payload", {})
        if not isinstance(payload, dict):
            return None

        producer_auth = history_item.get("producer_authenticated") is True
        producer_id = history_item.get("producer_id")

        if event_type == EventType.SYSTEM_EVENT.value and isinstance(
            payload.get("identity_verified"), bool
        ):
            if payload["identity_verified"] is False:
                return False
            if producer_auth and producer_id == PRODUCER_IDENTITY_VERIFIER:
                return True
            return None

        if (
            event_type == EventType.TOOL_RESULT.value
            and payload.get("tool_name") in ("verify_identity", "otp_verify")
            and isinstance(payload.get("verified"), bool)
        ):
            if payload["verified"] is False:
                return False
            if producer_auth and producer_id == PRODUCER_TOOL_RUNNER:
                return True
            return None
        return None
