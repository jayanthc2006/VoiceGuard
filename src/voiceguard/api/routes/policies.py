"""Policy evaluation and policy version listing endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from voiceguard.api.deps import get_app_settings, get_db, get_policy_coordinator
from voiceguard.config import Settings
from voiceguard.db.models import PolicyVersion
from voiceguard.policy import (
    FailClosedPolicyCoordinator,
    PolicyContext,
    resolve_policy_version,
)
from voiceguard.schemas.policies import (
    PolicyEvaluateRequest,
    PolicyEvaluateResponse,
    PolicyFindingOut,
    PolicyVersionOut,
)

router = APIRouter(prefix="/api/v1/policies", tags=["policies"])


@router.post("/evaluate", response_model=PolicyEvaluateResponse)
def evaluate_policy(
    request: PolicyEvaluateRequest,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    coordinator: FailClosedPolicyCoordinator = Depends(get_policy_coordinator),
) -> PolicyEvaluateResponse:
    """Evaluate an ad-hoc event context against a specified or active policy version."""
    policy = resolve_policy_version(session, settings, requested_version=request.policy_version)
    context = PolicyContext(
        external_call_id=request.external_call_id,
        sequence_number=request.sequence_number,
        event_type=request.event_type,
        actor=request.actor,
        payload=request.payload,
        history=tuple(request.history),
    )
    result = coordinator.evaluate(context, policy)

    return PolicyEvaluateResponse(
        decision=result.decision,
        policy_name=policy.policy_name if policy else settings.default_policy_name,
        policy_version=policy.version if policy else None,
        fail_closed_triggered=result.fail_closed_triggered,
        findings=[
            PolicyFindingOut(
                rule_id=f.rule_id,
                decision=f.decision,
                severity=f.severity,
                explanation=f.explanation,
                evidence=f.evidence,
                is_critical=f.is_critical,
            )
            for f in result.findings
        ],
    )


@router.get("/versions", response_model=list[PolicyVersionOut])
def list_policy_versions(session: Session = Depends(get_db)) -> list[PolicyVersionOut]:
    """List registered safety policy versions and configuration digests."""
    rows = session.scalars(select(PolicyVersion).order_by(PolicyVersion.created_at.desc())).all()
    return [
        PolicyVersionOut(
            id=row.id,
            policy_name=row.policy_name,
            version=row.version,
            is_active=row.is_active,
            is_critical=row.is_critical,
            config_sha256=row.config_sha256,
            config_json=row.config_json,
        )
        for row in rows
    ]
