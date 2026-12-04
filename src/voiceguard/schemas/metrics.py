"""Observability metrics API schemas."""

from pydantic import BaseModel


class ObservabilityMetricsResponse(BaseModel):
    """Runtime throughput, latency, failure, queue, and quality metrics."""

    total_events: int
    evaluated_events: int
    failed_events: int
    pending_queue_depth: int
    processing_events: int = 0
    active_workers: int = 0
    throughput_events_per_sec: float
    latency_ms_p50: float
    latency_ms_p95: float
    latency_ms_p99: float
    labeled_samples: int
    accuracy: float | None
    precision: float | None
    recall: float | None
