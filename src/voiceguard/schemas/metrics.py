"""Observability metrics API schemas."""

from pydantic import BaseModel, Field


class ObservabilityMetricsResponse(BaseModel):
    """Runtime throughput, latency, failure, queue, and quality metrics."""

    total_events: int
    evaluated_events: int
    failed_events: int
    pending_queue_depth: int
    processing_events: int = 0
    retry_scheduled_events: int = 0
    dead_letter_events: int = 0
    total_retries_attempted: int = Field(
        default=0,
        description=(
            "Logical retries begun after the initial evaluation attempt across all events. "
            "Excludes initial evaluation failures and stale-lease crash recoveries."
        ),
    )
    active_workers: int = 0
    throughput_events_per_sec: float
    latency_ms_p50: float
    latency_ms_p95: float
    latency_ms_p99: float
    labeled_samples: int
    accuracy: float | None
    precision: float | None
    recall: float | None
