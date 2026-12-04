"""Liveness and readiness endpoints."""

from datetime import timedelta

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from voiceguard.api.deps import get_app_settings, get_db
from voiceguard.config import Settings
from voiceguard.db.models import WorkerHeartbeat
from voiceguard.db.session import check_database_ready, db_now_utc
from voiceguard.policy import resolve_policy_version
from voiceguard.schemas.health import HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])


def count_active_workers(session: Session, stale_seconds: int) -> int:
    """Count workers with a fresh RUNNING heartbeat using database server time."""
    cutoff = db_now_utc(session) - timedelta(seconds=stale_seconds)
    return int(
        session.scalar(
            select(func.count(WorkerHeartbeat.worker_id)).where(
                WorkerHeartbeat.status == "RUNNING",
                WorkerHeartbeat.last_heartbeat_at >= cutoff,
            )
        )
        or 0
    )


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
    active_workers = 0
    if db_ok:
        try:
            active_policy = resolve_policy_version(session, settings)
        except Exception:
            active_policy = None
        try:
            active_workers = count_active_workers(
                session, settings.worker_heartbeat_stale_seconds
            )
        except Exception:
            active_workers = 0

    policy_ok = active_policy is not None and active_policy.is_active
    core_ready = db_ok and policy_ok

    if settings.audit_mode == "async":
        worker_ready: bool | None = db_ok and active_workers > 0
        if not core_ready:
            status_text = "not_ready"
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        elif active_workers == 0:
            status_text = "degraded"
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        else:
            status_text = "ready"
    else:
        worker_ready = None
        if not core_ready:
            status_text = "not_ready"
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        else:
            status_text = "ready"

    return ReadinessResponse(
        status=status_text,
        database_ready=db_ok,
        critical_policy_ready=policy_ok,
        active_policy_version=active_policy.version if active_policy else None,
        audit_mode=settings.audit_mode,
        worker_ready=worker_ready,
        active_workers=active_workers,
    )
