"""Observability metrics and worker heartbeat endpoints."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from voiceguard.api.deps import get_app_settings, get_db, get_metrics_collector
from voiceguard.config import Settings
from voiceguard.db.models import WorkerHeartbeat
from voiceguard.db.session import db_now_utc
from voiceguard.schemas.metrics import (
    ObservabilityMetricsResponse,
    WorkerHealthStatus,
    WorkerHeartbeatItem,
    WorkerListResponse,
)
from voiceguard.services import MetricsCollector

router = APIRouter(prefix="/api/v1", tags=["observability"])


def _ensure_utc(value: datetime) -> datetime:
    """Normalize SQLite naive UTC datetimes to timezone-aware UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _derive_worker_health(
    raw_status: str,
    last_heartbeat_utc: datetime,
    cutoff_utc: datetime,
) -> tuple[WorkerHealthStatus, bool]:
    """Classify worker health consistently with /ready and /api/v1/metrics."""
    expired = last_heartbeat_utc < cutoff_utc
    if raw_status == "RUNNING":
        return ("STALE", True) if expired else ("HEALTHY", False)
    if raw_status == "STARTING":
        return ("STALE", True) if expired else ("STARTING", False)
    if raw_status == "STOPPING":
        return ("STOPPING", False)
    if raw_status == "STOPPED":
        return ("STOPPED", False)
    return ("STALE", True) if expired else ("STOPPED", False)


@router.get("/metrics", response_model=ObservabilityMetricsResponse)
def get_metrics(
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    metrics: MetricsCollector = Depends(get_metrics_collector),
) -> ObservabilityMetricsResponse:
    """Return throughput, latency percentiles, queue depth, failures, and quality metrics."""
    return metrics.snapshot(
        session,
        worker_heartbeat_stale_seconds=settings.worker_heartbeat_stale_seconds,
    )


@router.get("/workers", response_model=WorkerListResponse)
def list_workers(
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> WorkerListResponse:
    """Return persisted worker heartbeats with database-time age and staleness status."""
    now = _ensure_utc(db_now_utc(session))
    stale_seconds = settings.worker_heartbeat_stale_seconds
    cutoff = now - timedelta(seconds=stale_seconds)

    rows = session.scalars(
        select(WorkerHeartbeat).order_by(
            WorkerHeartbeat.last_heartbeat_at.desc(),
            WorkerHeartbeat.worker_id.asc(),
        )
    ).all()

    workers: list[WorkerHeartbeatItem] = []
    active_workers = 0
    stale_workers = 0
    stopped_workers = 0

    for row in rows:
        last_hb_utc = _ensure_utc(row.last_heartbeat_at)
        started_utc = _ensure_utc(row.started_at)
        age_seconds = max(0.0, round((now - last_hb_utc).total_seconds(), 3))
        health_status, is_stale = _derive_worker_health(row.status, last_hb_utc, cutoff)

        if row.status == "RUNNING" and not is_stale:
            active_workers += 1
        if health_status == "STALE":
            stale_workers += 1
        if health_status == "STOPPED":
            stopped_workers += 1

        workers.append(
            WorkerHeartbeatItem(
                worker_id=row.worker_id,
                status=row.status,
                health_status=health_status,
                is_stale=is_stale,
                heartbeat_age_seconds=age_seconds,
                started_at=started_utc,
                last_heartbeat_at=last_hb_utc,
                processed_count=row.processed_count,
                failed_count=row.failed_count,
                last_error=row.last_error,
            )
        )

    return WorkerListResponse(
        workers=workers,
        total_workers=len(workers),
        active_workers=active_workers,
        stale_workers=stale_workers,
        stopped_workers=stopped_workers,
        stale_threshold_seconds=stale_seconds,
        audit_mode=settings.audit_mode,
        observed_at=now,
    )
