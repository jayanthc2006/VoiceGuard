"""Observability metrics endpoint."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from voiceguard.api.deps import get_db, get_metrics_collector
from voiceguard.schemas.metrics import ObservabilityMetricsResponse
from voiceguard.services import MetricsCollector

router = APIRouter(prefix="/api/v1", tags=["observability"])


@router.get("/metrics", response_model=ObservabilityMetricsResponse)
def get_metrics(
    session: Session = Depends(get_db),
    metrics: MetricsCollector = Depends(get_metrics_collector),
) -> ObservabilityMetricsResponse:
    """Return throughput, latency percentiles, queue depth, failures, and quality metrics."""
    return metrics.snapshot(session)
