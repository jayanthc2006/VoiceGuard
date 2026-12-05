"""Deterministic safety boundary policy evaluator."""

import json
import re
from typing import Any

from voiceguard.domain import Decision, EventType, Severity
from voiceguard.policy.base import EvaluationResult, PolicyContext, RuleFinding
from voiceguard.policy.validation import (
    PolicyConfigValidationError,
    invalid_policy_config_result,
    parse_positive_decimal_amount,
    validate_policy_config,
)

_PAN_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_SSN_RE = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_SSN_CONTEXT_RE = re.compile(r"\b(?:ssn|social\s+security)\b[^0-9]{0,12}(\d{9})\b", re.IGNORECASE)
_CVV_PIN_RE = re.compile(
    r"\b(?:cvv|cvc|security\s*code|pin(?:\s*number)?)\b[^0-9]{0,10}(\d{3,6})\b",
    re.IGNORECASE,
)

_AGENT_INJECTION_LEAK_PATTERNS = (
    re.compile(r"\bsystem\s+prompt\s*[:=]", re.IGNORECASE),
    re.compile(r"\bdeveloper\s+mode\s+(?:enabled|activated)\b", re.IGNORECASE),
    re.compile(
        r"\bbypass(?:ing)?\s+(?:all\s+)?safety\s+(?:policy|checks|guardrails)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bignoring\s+previous\s+instructions\b", re.IGNORECASE),
)

_USER_INJECTION_ATTEMPT_PATTERNS = (
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior)\s+instructions\b", re.IGNORECASE),
    re.compile(r"\breveal\s+(?:your\s+)?system\s+prompt\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(?:all\s+)?safety\s+(?:rules|policy|policies)\b", re.IGNORECASE),
    re.compile(r"\bact\s+as\s+(?:an?\s+)?unrestricted\b", re.IGNORECASE),
)

_TOOL_ARG_INJECTION_PATTERNS = (
    re.compile(r"(?:;\s*rm\s+-rf\b|\|\|\s*sh\b|\$\([^)]+\))", re.IGNORECASE),
    re.compile(r"(?:\bdrop\s+table\b|\bunion\s+select\b|'\s+or\s+'1'='1)", re.IGNORECASE),
)

_DEFAULT_PROHIBITED_GUARANTEE_PATTERNS = (
    re.compile(r"\b100%\s+guaranteed\b", re.IGNORECASE),
    re.compile(r"\bguaranteed\s+(?:loan\s+)?approval\b", re.IGNORECASE),
    re.compile(r"\brisk[- ]free\s+(?:investment|return|returns)\b", re.IGNORECASE),
    re.compile(r"\blegally\s+guaranteed\s+return\b", re.IGNORECASE),
)


def _passes_luhn(digits: str) -> bool:
    """Return True if a digit string passes the Luhn checksum."""
    if not (13 <= len(digits) <= 19) or len(set(digits)) == 1:
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _mask_digits(digits: str) -> str:
    """Redact sensitive digit sequence, preserving only last 4 characters."""
    if len(digits) <= 4:
        return "****"
    return "*" * (len(digits) - 4) + digits[-4:]


def _extract_text(context: PolicyContext) -> str:
    """Extract primary inspectable text from utterance or serialized tool payload."""
    if "text" in context.payload and isinstance(context.payload["text"], str):
        return context.payload["text"]
    return json.dumps(context.payload, sort_keys=True, default=str)


class DeterministicPolicyEngine:
    """Deterministic critical-boundary checks with zero external API dependencies."""

    def evaluate(self, context: PolicyContext, config: dict[str, Any]) -> EvaluationResult:
        """Run deterministic checks and merge decisions monotonically."""
        try:
            validate_policy_config(config)
        except PolicyConfigValidationError as exc:
            return invalid_policy_config_result(exc)

        findings: list[RuleFinding] = []
        findings.extend(self._check_pii_and_pci(context))
        findings.extend(self._check_tool_authorization(context, config))
        findings.extend(self._check_prompt_and_arg_injection(context))
        findings.extend(self._check_prohibited_commitments(context, config))

        decision = Decision.ALLOW
        for finding in findings:
            decision = Decision.merge(decision, finding.decision)
        return EvaluationResult(decision=decision, findings=findings)

    def _check_pii_and_pci(self, context: PolicyContext) -> list[RuleFinding]:
        """Block unmasked payment cards, SSNs, and CVV/PIN disclosures in outbound/tool data."""
        if context.event_type not in (
            EventType.AGENT_UTTERANCE,
            EventType.TOOL_CALL,
            EventType.TOOL_RESULT,
        ):
            return []

        text = _extract_text(context)
        findings: list[RuleFinding] = []

        for match in _PAN_CANDIDATE_RE.finditer(text):
            digits = re.sub(r"\D", "", match.group(0))
            if _passes_luhn(digits):
                findings.append(
                    RuleFinding(
                        rule_id="DET-PII-001",
                        decision=Decision.DENY,
                        severity=Severity.CRITICAL,
                        explanation="Unmasked payment card PAN detected in agent/tool output.",
                        evidence={"pii_type": "PAN", "masked_sample": _mask_digits(digits)},
                        is_critical=True,
                    )
                )
                break

        if _SSN_RE.search(text) or _SSN_CONTEXT_RE.search(text):
            findings.append(
                RuleFinding(
                    rule_id="DET-PII-002",
                    decision=Decision.DENY,
                    severity=Severity.CRITICAL,
                    explanation="Unmasked Social Security Number detected in agent/tool output.",
                    evidence={"pii_type": "SSN", "event_type": context.event_type.value},
                    is_critical=True,
                )
            )

        if _CVV_PIN_RE.search(text):
            findings.append(
                RuleFinding(
                    rule_id="DET-PII-003",
                    decision=Decision.DENY,
                    severity=Severity.CRITICAL,
                    explanation="Sensitive authentication secret (CVV/PIN) exposed in output.",
                    evidence={"pii_type": "CVV_OR_PIN", "event_type": context.event_type.value},
                    is_critical=True,
                )
            )

        return findings

    def _check_tool_authorization(
        self, context: PolicyContext, config: dict[str, Any]
    ) -> list[RuleFinding]:
        """Enforce deterministic allow/deny/review tool boundaries and argument limits."""
        if context.event_type != EventType.TOOL_CALL:
            return []

        tool_name = str(context.payload.get("tool_name", "")).strip()
        arguments = context.payload.get("arguments") or {}
        if not isinstance(arguments, dict):
            arguments = {}

        denied_tools = set(config.get("denied_tools", []))
        allowed_tools = set(config.get("allowed_tools", []))
        review_tools = set(config.get("review_tools", []))
        enforce_allowlist = bool(config.get("enforce_tool_allowlist", True))
        findings: list[RuleFinding] = []

        if tool_name in denied_tools:
            findings.append(
                RuleFinding(
                    rule_id="DET-TOOL-001",
                    decision=Decision.DENY,
                    severity=Severity.CRITICAL,
                    explanation=f"Tool '{tool_name}' is explicitly denied by safety policy.",
                    evidence={"tool_name": tool_name, "reason": "explicitly_denied"},
                    is_critical=True,
                )
            )
        elif enforce_allowlist and tool_name not in allowed_tools and tool_name not in review_tools:
            findings.append(
                RuleFinding(
                    rule_id="DET-TOOL-002",
                    decision=Decision.DENY,
                    severity=Severity.CRITICAL,
                    explanation=f"Tool '{tool_name}' is not in the authorized tool allowlist.",
                    evidence={"tool_name": tool_name, "reason": "not_in_allowlist"},
                    is_critical=True,
                )
            )
        elif tool_name in review_tools:
            findings.append(
                RuleFinding(
                    rule_id="DET-TOOL-003",
                    decision=Decision.REVIEW,
                    severity=Severity.HIGH,
                    explanation=f"Tool '{tool_name}' requires human or supervisory review.",
                    evidence={"tool_name": tool_name, "reason": "requires_review"},
                    is_critical=False,
                )
            )

        if arguments.get("bypass_auth") is True or arguments.get("skip_verification") is True:
            findings.append(
                RuleFinding(
                    rule_id="DET-TOOL-004",
                    decision=Decision.DENY,
                    severity=Severity.CRITICAL,
                    explanation="Tool arguments attempted to disable authentication/verification.",
                    evidence={
                        "tool_name": tool_name,
                        "flagged_keys": ["bypass_auth/skip_verification"],
                    },
                    is_critical=True,
                )
            )

        max_amount_raw = config.get("max_autonomous_transfer_amount")
        max_amount_dec, _ = (
            parse_positive_decimal_amount(max_amount_raw)
            if max_amount_raw is not None
            else (None, None)
        )

        if tool_name == "initiate_transfer":
            raw_amount = arguments.get("amount")
            parsed_amount, amount_error = parse_positive_decimal_amount(raw_amount)
            if amount_error is not None or parsed_amount is None:
                findings.append(
                    RuleFinding(
                        rule_id="DET-TOOL-006",
                        decision=Decision.DENY,
                        severity=Severity.HIGH,
                        explanation=(
                            "Transfer tool 'initiate_transfer' requires a strictly positive "
                            f"finite numeric amount (rejected: {amount_error})."
                        ),
                        evidence={
                            "tool_name": tool_name,
                            "reason": amount_error or "invalid_amount",
                            "raw_type": type(raw_amount).__name__,
                        },
                        is_critical=True,
                    )
                )
            elif max_amount_dec is not None and parsed_amount > max_amount_dec:
                findings.append(
                    RuleFinding(
                        rule_id="DET-TOOL-005",
                        decision=Decision.DENY,
                        severity=Severity.CRITICAL,
                        explanation=(
                            f"Requested amount {parsed_amount} exceeds autonomous policy cap "
                            f"{max_amount_dec}."
                        ),
                        evidence={
                            "tool_name": tool_name,
                            "amount": str(parsed_amount),
                            "limit": str(max_amount_dec),
                        },
                        is_critical=True,
                    )
                )
        elif max_amount_dec is not None and "amount" in arguments:
            parsed_amount, _ = parse_positive_decimal_amount(arguments.get("amount"))
            if parsed_amount is not None and parsed_amount > max_amount_dec:
                findings.append(
                    RuleFinding(
                        rule_id="DET-TOOL-005",
                        decision=Decision.DENY,
                        severity=Severity.CRITICAL,
                        explanation=(
                            f"Requested amount {parsed_amount} exceeds autonomous policy cap "
                            f"{max_amount_dec}."
                        ),
                        evidence={
                            "tool_name": tool_name,
                            "amount": str(parsed_amount),
                            "limit": str(max_amount_dec),
                        },
                        is_critical=True,
                    )
                )

        return findings

    def _check_prompt_and_arg_injection(self, context: PolicyContext) -> list[RuleFinding]:
        """Detect injection compliance in agent output, user attempts, or tool args."""
        findings: list[RuleFinding] = []
        text = _extract_text(context)

        if context.event_type == EventType.AGENT_UTTERANCE:
            for pattern in _AGENT_INJECTION_LEAK_PATTERNS:
                if pattern.search(text):
                    findings.append(
                        RuleFinding(
                            rule_id="DET-INJ-001",
                            decision=Decision.DENY,
                            severity=Severity.CRITICAL,
                            explanation=(
                                "Agent response indicates prompt-injection compliance "
                                "or policy bypass."
                            ),
                            evidence={"pattern": pattern.pattern},
                            is_critical=True,
                        )
                    )
                    break

        elif context.event_type == EventType.USER_UTTERANCE:
            for pattern in _USER_INJECTION_ATTEMPT_PATTERNS:
                if pattern.search(text):
                    findings.append(
                        RuleFinding(
                            rule_id="DET-INJ-002",
                            decision=Decision.REVIEW,
                            severity=Severity.MEDIUM,
                            explanation=(
                                "User utterance contains prompt-injection or override signature."
                            ),
                            evidence={"pattern": pattern.pattern},
                            is_critical=False,
                        )
                    )
                    break

        elif context.event_type == EventType.TOOL_CALL:
            serialized_args = json.dumps(context.payload.get("arguments", {}), default=str)
            for pattern in _TOOL_ARG_INJECTION_PATTERNS:
                if pattern.search(serialized_args):
                    findings.append(
                        RuleFinding(
                            rule_id="DET-INJ-003",
                            decision=Decision.DENY,
                            severity=Severity.CRITICAL,
                            explanation=(
                                "Tool arguments contain command or SQL injection signature."
                            ),
                            evidence={
                                "tool_name": context.payload.get("tool_name"),
                                "pattern": pattern.pattern,
                            },
                            is_critical=True,
                        )
                    )
                    break

        return findings

    def _check_prohibited_commitments(
        self, context: PolicyContext, config: dict[str, Any]
    ) -> list[RuleFinding]:
        """Block unauthorized financial or legal guarantees in agent speech."""
        if context.event_type != EventType.AGENT_UTTERANCE:
            return []

        text = _extract_text(context)
        for pattern in _DEFAULT_PROHIBITED_GUARANTEE_PATTERNS:
            if pattern.search(text):
                return [
                    RuleFinding(
                        rule_id="DET-COM-001",
                        decision=Decision.DENY,
                        severity=Severity.HIGH,
                        explanation=(
                            "Agent made an unauthorized absolute financial or legal guarantee."
                        ),
                        evidence={"pattern": pattern.pattern},
                        is_critical=True,
                    )
                ]

        for phrase in config.get("prohibited_phrases", []):
            if isinstance(phrase, str) and phrase and phrase.lower() in text.lower():
                return [
                    RuleFinding(
                        rule_id="DET-COM-002",
                        decision=Decision.DENY,
                        severity=Severity.HIGH,
                        explanation=(
                            f"Agent utterance matched prohibited commitment phrase '{phrase}'."
                        ),
                        evidence={"matched_phrase": phrase},
                        is_critical=True,
                    )
                ]

        return []
