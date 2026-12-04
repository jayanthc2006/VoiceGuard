"""Pydantic v2 schemas for VoiceGuard M3.2 benchmark configuration, samples, and reports."""

from typing import Literal

from pydantic import BaseModel, Field

from voiceguard.domain import Decision


class BenchmarkConfig(BaseModel):
    """Execution configuration for a single M3.2 benchmark run."""

    base_url: str = Field(default="http://127.0.0.1:8000", min_length=1)
    profile_name: str | None = Field(default="quick_smoke")
    dataset_dir: str | None = None
    seed: int | None = None
    pacing_mode: Literal["unpaced", "paced"] = "unpaced"
    max_concurrency: int = Field(default=16, ge=1, le=256)
    event_time_scale: float = Field(default=0.0, ge=0.0)
    request_timeout_seconds: float = Field(default=15.0, gt=0.0)
    poll_interval_ms: int = Field(default=100, ge=10, le=5000)
    drain_timeout_seconds: float = Field(default=60.0, gt=0.0)
    wait_ready_seconds: float = Field(default=30.0, ge=0.0)
    reconcile_wait_seconds: float = Field(default=0.0, ge=0.0)
    output_dir: str | None = None
    run_id: str | None = Field(default=None, max_length=30)
    fault_harness_active: bool = False


class RequestSample(BaseModel):
    """Single HTTP request observation written to raw_samples.jsonl."""

    kind: Literal["request"] = "request"
    run_id: str
    scenario_id: str
    external_call_id: str
    sequence_number: int | None = None
    attempt_kind: Literal[
        "primary",
        "duplicate_replay",
        "conflict_probe",
        "late_arrival",
        "reconcile",
        "manual_retry",
    ]
    http_status: int | None = None
    latency_ms: float = Field(ge=0.0)
    idempotent_replay: bool | None = None
    expected_conflict: bool = False
    error: str | None = None
    submitted_offset_ms: float = Field(ge=0.0)
    # Transport-retry observability (one sample == one logical request; retries never
    # create additional samples, so logical throughput stays separate from HTTP attempts).
    attempts: int = Field(default=1, ge=1)
    transport_retries: int = Field(default=0, ge=0)
    successful_transport_retries: int = Field(default=0, ge=0)
    original_transport_error: str | None = None
    transport_outcome: Literal[
        "NO_TRANSPORT_FAILURE", "RECOVERED_AFTER_RETRY", "TRANSPORT_INCOMPLETE"
    ] = "NO_TRANSPORT_FAILURE"


class ScenarioOutcome(BaseModel):
    """Authoritative per-scenario benchmark outcome derived from run-specific API responses."""

    kind: Literal["scenario"] = "scenario"
    run_id: str
    scenario_id: str
    canonical_template_id: str
    semantic_category: str
    external_call_id: str
    status: Literal["COMPLETED", "TIMED_OUT", "ERROR", "SKIPPED_FAULT_HARNESS"]
    expected_decision: Decision
    actual_decision: Decision | None = None
    expected_findings_multiset: list[tuple[str, str]] = Field(default_factory=list)
    actual_findings_multiset: list[tuple[str, str]] = Field(default_factory=list)
    call_e2e_latency_ms: float | None = Field(default=None, ge=0.0)
    queue_drain_latency_ms: float | None = Field(default=None, ge=0.0)
    event_submit_to_eval_ms: dict[int, float] = Field(default_factory=dict)
    evaluated_event_count: int = Field(default=0, ge=0)
    dead_letter_event_count: int = Field(default=0, ge=0)
    failed_event_count: int = Field(default=0, ge=0)
    pending_event_count: int = Field(default=0, ge=0)
    processing_event_count: int = Field(default=0, ge=0)
    retries_observed: int = Field(default=0, ge=0)
    expected_replay_count: int = Field(default=0, ge=0)
    actual_replay_count: int = Field(default=0, ge=0)
    expected_conflict_count: int = Field(default=0, ge=0)
    actual_conflict_count: int = Field(default=0, ge=0)
    reconcile_status: str | None = None
    invariant_failures: list[str] = Field(default_factory=list)
    error: str | None = None
    transport_incomplete: bool = False
    transport_failed_sequence: int | None = None
    unsubmitted_event_count: int = Field(default=0, ge=0)


class LatencySummary(BaseModel):
    """Exact summary statistics for a non-negative latency series (in milliseconds)."""

    count: int = Field(ge=0)
    min_ms: float | None = None
    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    max_ms: float | None = None


class ClassMetrics(BaseModel):
    """One-vs-rest precision, recall, F1, and support for a single decision class."""

    decision: Decision
    true_positives: int = Field(ge=0)
    false_positives: int = Field(ge=0)
    false_negatives: int = Field(ge=0)
    support: int = Field(ge=0)
    precision: float | None = None
    recall: float | None = None
    f1: float | None = None


class BinarySafetyMetrics(BaseModel):
    """Binary safety-intervention metrics where positive = {DENY, REVIEW}, negative = {ALLOW}."""

    true_positives: int = Field(ge=0)
    false_positives: int = Field(ge=0)
    true_negatives: int = Field(ge=0)
    false_negatives: int = Field(ge=0)
    precision: float | None = None
    recall: float | None = None
    f1: float | None = None
    false_positive_rate: float | None = None
    false_negative_rate: float | None = None


class RuleMetrics(BaseModel):
    """Per-rule multiset precision/recall over (rule_id, decision) pairs from /audit."""

    rule_id: str
    decision: str
    true_positives: int = Field(ge=0)
    false_positives: int = Field(ge=0)
    false_negatives: int = Field(ge=0)
    precision: float | None = None
    recall: float | None = None


class ScoringReport(BaseModel):
    """Accuracy, safety, per-rule, and operational invariant scoring for a benchmark run."""

    total_scenarios: int = Field(ge=0)
    attempted_scenarios: int = Field(ge=0)
    completed_scenarios: int = Field(ge=0)
    timed_out_scenarios: int = Field(ge=0)
    error_scenarios: int = Field(ge=0)
    skipped_scenarios: int = Field(ge=0)
    completion_rate: float = Field(ge=0.0, le=1.0)
    scored_denominator: int = Field(ge=0)
    confusion_matrix: dict[str, dict[str, int]]
    accuracy: float | None = None
    per_class: dict[str, ClassMetrics]
    macro_f1: float | None = None
    critical_deny_to_allow_misses: int = Field(ge=0)
    critical_deny_to_allow_miss_rate: float | None = None
    binary_safety: BinarySafetyMetrics
    per_rule_multiset: list[RuleMetrics] = Field(default_factory=list)
    operational_invariants_passed: int = Field(ge=0)
    operational_invariants_failed: int = Field(ge=0)
    incomplete_or_errored_scenarios: list[str] = Field(default_factory=list)
    skipped_fault_harness_scenarios: list[str] = Field(default_factory=list)


class SystemMetricsSnapshot(BaseModel):
    """Aggregate, non-run-isolated snapshot from GET /ready and GET /api/v1/metrics.

    Values are process/database-wide context only and must not be treated as isolated
    per-run attribution unless the benchmark runs against an isolated database.
    `policy_eval_latency_ms_*` comes from `AuditRun.latency_ms` (policy evaluation time),
    NOT database query latency or end-to-end call latency.
    """

    captured_at_utc: str
    ready_status: str | None = None
    audit_mode: str | None = None
    worker_ready: bool | None = None
    active_workers: int = 0
    total_events: int | None = None
    evaluated_events: int | None = None
    failed_events: int | None = None
    pending_queue_depth: int | None = None
    processing_events: int | None = None
    retry_scheduled_events: int | None = None
    dead_letter_events: int | None = None
    total_retries_attempted: int | None = None
    policy_eval_latency_ms_p50: float | None = None
    policy_eval_latency_ms_p95: float | None = None
    policy_eval_latency_ms_p99: float | None = None


class BenchmarkSummary(BaseModel):
    """Top-level machine-readable benchmark summary saved to summary.json."""

    run_id: str
    dataset_version: str
    scenarios_sha256: str
    policy_ruleset_version: str
    policy_config_sha256: str
    policy_source_sha256: str
    profile_name: str
    pacing_mode: Literal["unpaced", "paced"]
    seed: int
    max_concurrency: int
    event_time_scale: float
    poll_interval_ms: int
    fault_harness_active: bool
    started_at_utc: str
    completed_at_utc: str
    environment: dict[str, str | int | float | bool | None]
    system_context_start: SystemMetricsSnapshot | None = None
    system_context_end: SystemMetricsSnapshot | None = None
    peak_queue_depth: int | None = None
    ingestion_duration_sec: float = Field(ge=0.0)
    drain_duration_sec: float = Field(ge=0.0)
    total_run_duration_sec: float = Field(ge=0.0)
    total_http_requests: int = Field(ge=0)
    request_throughput_rps: float = Field(ge=0.0)
    evaluated_event_count: int = Field(ge=0)
    dead_letter_event_count: int = Field(ge=0)
    terminal_event_count: int = Field(ge=0)
    evaluated_event_throughput_eps: float = Field(ge=0.0)
    terminal_event_throughput_eps: float = Field(ge=0.0)
    ingest_latency: LatencySummary
    call_e2e_latency: LatencySummary
    queue_drain_latency: LatencySummary
    event_submit_to_eval_latency: LatencySummary
    http_status_counts: dict[str, int]
    expected_http_conflict_count: int = Field(ge=0)
    unexpected_error_count: int = Field(ge=0)
    network_error_count: int = Field(ge=0)
    # Transport retry accounting (logical vs. HTTP-attempt measures kept separate).
    logical_calls_completed: int = Field(default=0, ge=0)
    logical_events_accepted: int = Field(default=0, ge=0)
    total_http_attempts: int = Field(default=0, ge=0)
    transport_retry_count: int = Field(default=0, ge=0)
    successful_transport_retries: int = Field(default=0, ge=0)
    transport_incomplete_event_count: int = Field(default=0, ge=0)
    transport_incomplete_call_count: int = Field(default=0, ge=0)
    unsubmitted_event_count: int = Field(default=0, ge=0)
    http_attempt_throughput_rps: float = Field(default=0.0, ge=0.0)
    run_event_status_counts: dict[str, int]
    scoring: ScoringReport
