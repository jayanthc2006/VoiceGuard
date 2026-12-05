"""Centralized policy-configuration validation for fail-closed safety enforcement."""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from typing import Any

from voiceguard.domain import Decision, Severity
from voiceguard.policy.base import EvaluationResult, RuleFinding

CRITICAL_POLICY_CONFIG_INVALID_RULE_ID = "CRITICAL_POLICY_CONFIG_INVALID"

_TOOL_LIST_FIELDS: tuple[str, ...] = (
    "allowed_tools",
    "denied_tools",
    "review_tools",
    "sensitive_tools_requiring_verification",
    "safe_handoff_tools",
)


def parse_positive_decimal_amount(raw: Any) -> tuple[Decimal | None, str | None]:
    """Parse a strictly positive finite Decimal amount, returning (amount, error_reason).

    Rejects missing/None, booleans, non-numeric values, NaN, +/-Infinity, zero,
    and negative values. Uses Decimal arithmetic to avoid unsafe float comparisons.
    """
    if raw is None:
        return None, "missing_amount"
    if isinstance(raw, bool):
        return None, "boolean_amount"
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return None, "non_finite_amount"
        text = str(raw)
    elif isinstance(raw, int | Decimal):
        text = str(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None, "non_numeric_amount"
    else:
        return None, "non_numeric_amount"

    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None, "non_numeric_amount"

    if not dec.is_finite():
        return None, "non_finite_amount"
    if dec <= Decimal("0"):
        return None, "non_positive_amount"
    return dec, None


class PolicyConfigValidationError(ValueError):
    """Raised when a policy configuration violates mandatory safety invariants."""

    def __init__(self, message: str, *, reason: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details


def _validate_tool_list_fields(config: dict[str, Any]) -> None:
    """Validate that every present security-critical tool list is a list of non-empty strings."""
    for field in _TOOL_LIST_FIELDS:
        if field not in config:
            continue
        raw_value = config[field]
        if not isinstance(raw_value, list):
            raise PolicyConfigValidationError(
                f"Policy field '{field}' must be a list of non-empty strings "
                f"(got {type(raw_value).__name__}).",
                reason="invalid_tool_list_type",
                details={
                    "field": field,
                    "reason": "invalid_tool_list_type",
                    "raw_type": type(raw_value).__name__,
                },
            )
        for idx, item in enumerate(raw_value):
            if not isinstance(item, str) or not item.strip():
                raise PolicyConfigValidationError(
                    f"Policy field '{field}' must contain only non-empty strings "
                    f"(invalid element at index {idx}: {type(item).__name__}).",
                    reason="invalid_tool_list_element",
                    details={
                        "field": field,
                        "reason": "invalid_tool_list_element",
                        "index": idx,
                        "element_type": type(item).__name__,
                    },
                )


def _validate_enforce_allowlist_flag(config: dict[str, Any]) -> None:
    """Validate that `enforce_tool_allowlist`, when present, is a genuine boolean."""
    if "enforce_tool_allowlist" not in config:
        return
    raw_flag = config["enforce_tool_allowlist"]
    if not isinstance(raw_flag, bool):
        raise PolicyConfigValidationError(
            "Policy field 'enforce_tool_allowlist' must be a boolean "
            f"(got {type(raw_flag).__name__}).",
            reason="invalid_boolean_flag",
            details={
                "field": "enforce_tool_allowlist",
                "reason": "invalid_boolean_flag",
                "raw_type": type(raw_flag).__name__,
            },
        )


def policy_allows_autonomous_transfer(config: dict[str, Any]) -> bool:
    """Return True iff the policy permits autonomous `initiate_transfer` execution.

    Mirrors `DeterministicPolicyEngine._check_tool_authorization` semantics:
    - Explicitly denied (`denied_tools`) -> False
    - Requires human/supervisory review (`review_tools`) -> False
    - Allowlist enforced (default True) and not in `allowed_tools` -> False
    - Otherwise -> True
    """
    denied_tools = set(config.get("denied_tools") or [])
    if "initiate_transfer" in denied_tools:
        return False

    review_tools = set(config.get("review_tools") or [])
    if "initiate_transfer" in review_tools:
        return False

    enforce_allowlist = bool(config.get("enforce_tool_allowlist", True))
    if not enforce_allowlist:
        return True

    allowed_tools = set(config.get("allowed_tools") or [])
    return "initiate_transfer" in allowed_tools


def validate_policy_config(config: Any) -> Decimal | None:
    """Validate policy configuration and return the validated Decimal transfer cap (or None).

    Enforces:
    - `config` must be a JSON object (`dict`).
    - All security-critical tool-list fields, when present, must be lists of non-empty strings.
    - `enforce_tool_allowlist`, when present, must be a genuine `bool`.
    - When the policy permits autonomous `initiate_transfer` operations:
      - `initiate_transfer` MUST be listed in `sensitive_tools_requiring_verification`.
      - `max_autonomous_transfer_amount` MUST be present, numeric, finite, non-boolean,
        and strictly greater than zero.
    - When the policy explicitly prevents autonomous transfers (denied, review-only,
      or omitted from an enforced allowlist), `max_autonomous_transfer_amount` is optional.
    """
    if not isinstance(config, dict):
        raise PolicyConfigValidationError(
            "Policy configuration must be a JSON object.",
            reason="invalid_config_type",
            details={"field": "config_json", "raw_type": type(config).__name__},
        )

    _validate_tool_list_fields(config)
    _validate_enforce_allowlist_flag(config)

    allows_autonomous = policy_allows_autonomous_transfer(config)
    raw_cap = config.get("max_autonomous_transfer_amount")

    if not allows_autonomous:
        if raw_cap is None:
            return None
        parsed_cap, _ = parse_positive_decimal_amount(raw_cap)
        return parsed_cap

    sensitive_tools = config.get("sensitive_tools_requiring_verification")
    if not isinstance(sensitive_tools, list) or "initiate_transfer" not in sensitive_tools:
        raise PolicyConfigValidationError(
            "Policy permits autonomous 'initiate_transfer' but omits it from "
            "'sensitive_tools_requiring_verification'.",
            reason="missing_sensitive_transfer_verification",
            details={
                "field": "sensitive_tools_requiring_verification",
                "reason": "missing_sensitive_transfer_verification",
                "tool_name": "initiate_transfer",
            },
        )

    parsed_cap, error_reason = parse_positive_decimal_amount(raw_cap)
    if error_reason is not None or parsed_cap is None:
        reason = error_reason or "invalid_transfer_cap"
        raise PolicyConfigValidationError(
            "Policy permits autonomous 'initiate_transfer' but 'max_autonomous_transfer_amount' "
            f"is invalid ({reason}).",
            reason=reason,
            details={
                "field": "max_autonomous_transfer_amount",
                "reason": reason,
                "raw_type": type(raw_cap).__name__,
            },
        )
    return parsed_cap


def invalid_policy_config_result(exc: PolicyConfigValidationError) -> EvaluationResult:
    """Build a mandatory critical fail-closed DENY result for invalid policy configuration."""
    return EvaluationResult(
        decision=Decision.DENY,
        findings=[
            RuleFinding(
                rule_id=CRITICAL_POLICY_CONFIG_INVALID_RULE_ID,
                decision=Decision.DENY,
                severity=Severity.CRITICAL,
                explanation=str(exc),
                evidence={"fail_closed": True, **exc.details},
                is_critical=True,
            )
        ],
        fail_closed_triggered=True,
    )
