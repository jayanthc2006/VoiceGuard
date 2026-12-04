"""VoiceGuard M3.2 Load Generator & Benchmark Harness package."""

from voiceguard.benchmark.fault_harness import FaultInjectingPolicyCoordinator
from voiceguard.benchmark.models import (
    BenchmarkConfig,
    BenchmarkSummary,
    BinarySafetyMetrics,
    ClassMetrics,
    LatencySummary,
    RequestSample,
    RuleMetrics,
    ScenarioOutcome,
    ScoringReport,
    SystemMetricsSnapshot,
)
from voiceguard.benchmark.runner import (
    BenchmarkRunner,
    fetch_system_metrics_snapshot,
    generate_run_id,
    wait_for_api_ready,
)
from voiceguard.benchmark.scoring import compute_latency_summary, score_outcomes

__all__ = [
    "BenchmarkConfig",
    "BenchmarkRunner",
    "BenchmarkSummary",
    "BinarySafetyMetrics",
    "ClassMetrics",
    "FaultInjectingPolicyCoordinator",
    "LatencySummary",
    "RequestSample",
    "RuleMetrics",
    "ScenarioOutcome",
    "ScoringReport",
    "SystemMetricsSnapshot",
    "compute_latency_summary",
    "fetch_system_metrics_snapshot",
    "generate_run_id",
    "score_outcomes",
    "wait_for_api_ready",
]
