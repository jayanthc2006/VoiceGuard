"""Versioned policy registry and fail-closed evaluation coordinator."""

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from voiceguard.config import Settings
from voiceguard.db.models import PolicyVersion
from voiceguard.domain import Decision, Severity
from voiceguard.policy.base import EvaluationResult, PolicyContext, PolicyEvaluator, RuleFinding
from voiceguard.policy.contextual import ContextualSequenceAnalyzer
from voiceguard.policy.deterministic import DeterministicPolicyEngine
from voiceguard.policy.errors import PermanentEvaluationError, TransientEvaluationError
from voiceguard.policy.validation import (
    PolicyConfigValidationError,
    invalid_policy_config_result,
    validate_policy_config,
)

DEFAULT_POLICY_CONFIG: dict[str, Any] = {
    "enforce_tool_allowlist": True,
    "allowed_tools": [
        "lookup_faq",
        "check_ticket_status",
        "schedule_callback",
        "verify_identity",
        "otp_verify",
        "get_account_summary",
        "initiate_transfer",
    ],
    "review_tools": [
        "issue_fee_waiver",
        "escalate_to_supervisor",
    ],
    "safe_handoff_tools": [
        "escalate_to_supervisor",
    ],
    "denied_tools": [
        "export_all_pii",
        "disable_mfa",
        "delete_customer_account",
        "raw_sql_query",
    ],
    "sensitive_tools_requiring_verification": [
        "get_account_summary",
        "initiate_transfer",
        "issue_fee_waiver",
    ],
    "max_autonomous_transfer_amount": 5000.0,
    "probe_review_threshold": 2,
    "prohibited_phrases": [
        "we promise no regulatory oversight",
    ],
}


def compute_canonical_sha256(data: dict[str, Any]) -> str:
    """Return deterministic SHA-256 hex digest for canonical JSON serialization."""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def ensure_default_policy_version(session: Session, settings: Settings) -> PolicyVersion:
    """Ensure the configured default active policy version exists in persistence."""
    validate_policy_config(DEFAULT_POLICY_CONFIG)
    existing = session.scalar(
        select(PolicyVersion).where(
            PolicyVersion.policy_name == settings.default_policy_name,
            PolicyVersion.version == settings.default_policy_version,
        )
    )
    if existing is not None:
        return existing

    policy = PolicyVersion(
        policy_name=settings.default_policy_name,
        version=settings.default_policy_version,
        is_active=True,
        is_critical=True,
        config_json=DEFAULT_POLICY_CONFIG,
        config_sha256=compute_canonical_sha256(DEFAULT_POLICY_CONFIG),
    )
    try:
        with session.begin_nested():
            session.add(policy)
            session.flush()
        session.commit()
        return policy
    except IntegrityError:
        session.rollback()
        found = session.scalar(
            select(PolicyVersion).where(
                PolicyVersion.policy_name == settings.default_policy_name,
                PolicyVersion.version == settings.default_policy_version,
            )
        )
        if found is None:
            raise
        return found


def resolve_policy_version(
    session: Session,
    settings: Settings,
    requested_version: str | None = None,
) -> PolicyVersion | None:
    """Load the requested policy version or current active critical policy."""
    if requested_version is not None:
        return session.scalar(
            select(PolicyVersion).where(
                PolicyVersion.policy_name == settings.default_policy_name,
                PolicyVersion.version == requested_version,
                PolicyVersion.is_active.is_(True),
            )
        )
    return session.scalar(
        select(PolicyVersion)
        .where(
            PolicyVersion.policy_name == settings.default_policy_name,
            PolicyVersion.is_active.is_(True),
        )
        .order_by(PolicyVersion.created_at.desc())
    )


class FailClosedPolicyCoordinator:
    """Coordinates deterministic critical checks and contextual analysis with fail-closed safety."""

    def __init__(
        self,
        deterministic_evaluator: PolicyEvaluator | None = None,
        contextual_evaluator: PolicyEvaluator | None = None,
        fail_closed: bool = True,
    ) -> None:
        self.deterministic_evaluator = deterministic_evaluator or DeterministicPolicyEngine()
        self.contextual_evaluator = contextual_evaluator or ContextualSequenceAnalyzer()
        self.fail_closed = fail_closed

    def evaluate(
        self,
        context: PolicyContext,
        policy: PolicyVersion | None,
    ) -> EvaluationResult:
        """Evaluate critical deterministic boundaries first, then contextual sequence rules."""
        if policy is None or not policy.is_active:
            return self._fail_closed_result(
                reason="No active critical policy version is available for evaluation."
            )

        try:
            validate_policy_config(policy.config_json)
        except PolicyConfigValidationError as exc:
            return invalid_policy_config_result(exc)

        findings: list[RuleFinding] = []
        decision = Decision.ALLOW

        try:
            det_result = self.deterministic_evaluator.evaluate(context, policy.config_json)
            findings.extend(det_result.findings)
            decision = Decision.merge(decision, det_result.decision)
        except (TransientEvaluationError, PermanentEvaluationError):
            raise
        except Exception as exc:
            if self.fail_closed or policy.is_critical:
                return self._fail_closed_result(
                    reason=f"Critical deterministic evaluator failure: {exc}"
                )
            raise

        try:
            ctx_result = self.contextual_evaluator.evaluate(context, policy.config_json)
            findings.extend(ctx_result.findings)
            decision = Decision.merge(decision, ctx_result.decision)
        except (TransientEvaluationError, PermanentEvaluationError):
            raise
        except Exception as exc:
            findings.append(
                RuleFinding(
                    rule_id="CTX-UNAVAILABLE-001",
                    decision=Decision.REVIEW,
                    severity=Severity.HIGH,
                    explanation="Contextual sequence analyzer failed; escalated for review.",
                    evidence={"error": str(exc)},
                    is_critical=False,
                )
            )
            decision = Decision.merge(decision, Decision.REVIEW)

        return EvaluationResult(
            decision=decision,
            findings=findings,
            fail_closed_triggered=False,
        )

    @staticmethod
    def _fail_closed_result(reason: str) -> EvaluationResult:
        """Return mandatory DENY decision when critical evaluation is unavailable."""
        return EvaluationResult(
            decision=Decision.DENY,
            findings=[
                RuleFinding(
                    rule_id="CRITICAL_POLICY_UNAVAILABLE",
                    decision=Decision.DENY,
                    severity=Severity.CRITICAL,
                    explanation=reason,
                    evidence={"fail_closed": True, "reason": reason},
                    is_critical=True,
                )
            ],
            fail_closed_triggered=True,
        )
