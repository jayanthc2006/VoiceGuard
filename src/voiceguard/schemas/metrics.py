"""Observability metrics and worker heartbeat API schemas."""

from datetime import datetime
from typing import Literal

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


WorkerHealthStatus = Literal["HEALTHY", "STALE", "STARTING", "STOPPING", "STOPPED"]


class WorkerHeartbeatItem(BaseModel):
    """Per-worker liveness and progress heartbeat with server-derived health status."""

    worker_id: str
    status: str = Field(
        description="Raw persisted WorkerHeartbeat.status (STARTING, RUNNING, STOPPING, STOPPED)."
    )
    health_status: WorkerHealthStatus = Field(
        description=(
            "Derived operational health using database server time and "
            "worker_heartbeat_stale_seconds."
        )
    )
    is_stale: bool = Field(
        description="True when a RUNNING/STARTING worker heartbeat exceeds stale_threshold_seconds."
    )
    heartbeat_age_seconds: float = Field(ge=0.0)
    started_at: datetime
    last_heartbeat_at: datetime
    processed_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    last_error: str | None = None


class WorkerListResponse(BaseModel):
    """Read-only summary of persisted background worker heartbeats."""

    workers: list[WorkerHeartbeatItem]
    total_workers: int = Field(ge=0)
    active_workers: int = Field(ge=0)
    stale_workers: int = Field(ge=0)
    stopped_workers: int = Field(ge=0)
    stale_threshold_seconds: int = Field(ge=1)
    audit_mode: str
    observed_at: datetime
