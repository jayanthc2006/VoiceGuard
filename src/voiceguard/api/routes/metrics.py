"""Observability metrics endpoint."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from voiceguard.api.deps import get_app_settings, get_db, get_metrics_collector
from voiceguard.config import Settings
from voiceguard.schemas.metrics import ObservabilityMetricsResponse
from voiceguard.services import MetricsCollector

router = APIRouter(prefix="/api/v1", tags=["observability"])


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
