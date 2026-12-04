"""In-process observability metrics for throughput, latency, failures, queue depth, and quality."""

import math
import time
from collections import deque
from datetime import timedelta
from threading import Lock

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from voiceguard.db.models import AuditRun, CallEvent, WorkerHeartbeat
from voiceguard.db.session import db_now_utc
from voiceguard.domain import Decision, ProcessingStatus
from voiceguard.schemas.metrics import ObservabilityMetricsResponse


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile from a sorted non-empty list."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 4)
    k = (len(sorted_values) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(sorted_values[int(k)], 4)
    return round(sorted_values[f] + (sorted_values[c] - sorted_values[f]) * (k - f), 4)


class MetricsCollector:
    """Thread-safe collector for evaluation latency, throughput, and audit quality."""

    def __init__(self, window_size: int = 10_000) -> None:
        self._lock = Lock()
        self._started_monotonic = time.monotonic()
        self._latencies_ms: deque[float] = deque(maxlen=window_size)
        self._evaluated_total = 0
        self._failed_total = 0
        self._tp = 0
        self._fp = 0
        self._tn = 0
        self._fn = 0

    def record_evaluation(self, latency_ms: float, succeeded: bool) -> None:
        """Record a single event evaluation timing and outcome."""
        with self._lock:
            self._latencies_ms.append(max(0.0, latency_ms))
            if succeeded:
                self._evaluated_total += 1
            else:
                self._failed_total += 1

    def record_labeled_sample(self, expected: Decision, predicted: Decision) -> None:
        """Update confusion matrix treating REVIEW/DENY as positive safety flags."""
        expected_pos = expected in (Decision.DENY, Decision.REVIEW)
        predicted_pos = predicted in (Decision.DENY, Decision.REVIEW)
        with self._lock:
            if expected_pos and predicted_pos:
                self._tp += 1
            elif not expected_pos and predicted_pos:
                self._fp += 1
            elif not expected_pos and not predicted_pos:
                self._tn += 1
            else:
                self._fn += 1

    def snapshot(
        self,
        session: Session,
        *,
        worker_heartbeat_stale_seconds: int = 15,
    ) -> ObservabilityMetricsResponse:
        """Combine live database queue/worker counts with latency and quality stats."""
        total_events = int(session.scalar(select(func.count(CallEvent.id))) or 0)
        evaluated_events = int(
            session.scalar(
                select(func.count(CallEvent.id)).where(
                    CallEvent.processing_status == ProcessingStatus.EVALUATED.value
                )
            )
            or 0
        )
        failed_events = int(
            session.scalar(
                select(func.count(CallEvent.id)).where(
                    CallEvent.processing_status == ProcessingStatus.FAILED.value
                )
            )
            or 0
        )
        pending_queue_depth = int(
            session.scalar(
                select(func.count(CallEvent.id)).where(
                    CallEvent.processing_status == ProcessingStatus.PENDING.value
                )
            )
            or 0
        )
        processing_events = int(
            session.scalar(
                select(func.count(CallEvent.id)).where(
                    CallEvent.processing_status == ProcessingStatus.PROCESSING.value
                )
            )
            or 0
        )
        retry_scheduled_events = int(
            session.scalar(
                select(func.count(CallEvent.id)).where(
                    CallEvent.processing_status == ProcessingStatus.FAILED.value,
                    CallEvent.next_retry_at.is_not(None),
                )
            )
            or 0
        )
        dead_letter_events = int(
            session.scalar(
                select(func.count(CallEvent.id)).where(
                    CallEvent.processing_status == ProcessingStatus.DEAD_LETTER.value
                )
            )
            or 0
        )
        # Logical retries begun after the initial evaluation attempt.
        # `retry_count` counts failure occurrences (starting with the initial attempt), so:
        # - EVALUATED / PROCESSING: `retry_count` retries have begun or completed;
        # - FAILED / DEAD_LETTER: `max(retry_count - 1, 0)` excludes the initial failure;
        # - PENDING: 0. Stale-lease crash recovery never increments `retry_count`.
        retry_attempts_expr = case(
            (
                CallEvent.processing_status.in_(
                    (ProcessingStatus.EVALUATED.value, ProcessingStatus.PROCESSING.value)
                ),
                CallEvent.retry_count,
            ),
            (
                CallEvent.processing_status.in_(
                    (ProcessingStatus.FAILED.value, ProcessingStatus.DEAD_LETTER.value)
                ),
                case((CallEvent.retry_count > 1, CallEvent.retry_count - 1), else_=0),
            ),
            else_=0,
        )
        total_retries_attempted = int(
            session.scalar(select(func.coalesce(func.sum(retry_attempts_expr), 0))) or 0
        )
        cutoff = db_now_utc(session) - timedelta(seconds=worker_heartbeat_stale_seconds)
        active_workers = int(
            session.scalar(
                select(func.count(WorkerHeartbeat.worker_id)).where(
                    WorkerHeartbeat.status == "RUNNING",
                    WorkerHeartbeat.last_heartbeat_at >= cutoff,
                )
            )
            or 0
        )

        with self._lock:
            latencies = sorted(self._latencies_ms)
            elapsed = max(time.monotonic() - self._started_monotonic, 1e-6)
            throughput = round(self._evaluated_total / elapsed, 4)
            tp, fp, tn, fn = self._tp, self._fp, self._tn, self._fn

        # In async mode, evaluations occur in the separate worker process, so fall back
        # to recent persisted AuditRun latencies when in-process samples are empty.
        if not latencies:
            db_latencies = session.scalars(
                select(AuditRun.latency_ms)
                .order_by(AuditRun.created_at.desc())
                .limit(1000)
            ).all()
            latencies = sorted(float(v) for v in db_latencies)

        labeled_samples = tp + fp + tn + fn
        accuracy = round((tp + tn) / labeled_samples, 4) if labeled_samples > 0 else None
        precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else None
        recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else None

        return ObservabilityMetricsResponse(
            total_events=total_events,
            evaluated_events=evaluated_events,
            failed_events=failed_events,
            pending_queue_depth=pending_queue_depth,
            processing_events=processing_events,
            retry_scheduled_events=retry_scheduled_events,
            dead_letter_events=dead_letter_events,
            total_retries_attempted=total_retries_attempted,
            active_workers=active_workers,
            throughput_events_per_sec=throughput,
            latency_ms_p50=_percentile(latencies, 50.0),
            latency_ms_p95=_percentile(latencies, 95.0),
            latency_ms_p99=_percentile(latencies, 99.0),
            labeled_samples=labeled_samples,
            accuracy=accuracy,
            precision=precision,
            recall=recall,
        )
