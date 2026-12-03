"""Liveness and readiness endpoints."""

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from voiceguard.api.deps import get_app_settings, get_db
from voiceguard.config import Settings
from voiceguard.db.session import check_database_ready
from voiceguard.policy import resolve_policy_version
from voiceguard.schemas.health import HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health_check(settings: Settings = Depends(get_app_settings)) -> HealthResponse:
    """Report basic process liveness."""
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
    )


@router.get("/ready", response_model=ReadinessResponse)
def readiness_check(
    response: Response,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> ReadinessResponse:
    """Verify database connectivity and active critical policy availability."""
    db_ok = check_database_ready(session)
    active_policy = None
    if db_ok:
        try:
            active_policy = resolve_policy_version(session, settings)
        except Exception:
            active_policy = None

    policy_ok = active_policy is not None and active_policy.is_active
    ready = db_ok and policy_ok
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        database_ready=db_ok,
        critical_policy_ready=policy_ok,
        active_policy_version=active_policy.version if active_policy else None,
    )
