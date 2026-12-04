"""Named configurable workload profiles modelling the 100,000 calls/day target.

All arrival rates, call durations, events/call, and concurrency numbers in this module
are modelled assumptions for M3.2/M3.3 benchmarking — NEVER measured VoiceGuard capacity.
"""

from voiceguard.workload.models import (
    DeliveryBehavior,
    DistributionSpec,
    TrafficPattern,
    WorkloadProfile,
    WorkloadSemanticCategory,
)

DAILY_CALLS_TARGET = 100_000
AVG_CALLS_PER_SEC = round(DAILY_CALLS_TARGET / 86_400, 4)  # 1.1574 calls/sec
SUSTAINED_PEAK_MULTIPLIER = 3.5
SHORT_BURST_MULTIPLIER = 10.0

DEFAULT_EVENTS_PER_CALL = DistributionSpec(
    distribution="triangular",
    mean=12.0,
    min_value=4.0,
    max_value=24.0,
    notes="Assumed voice-turn + tool-action mix per call; requires empirical validation.",
)

DEFAULT_CALL_DURATION_SECONDS = DistributionSpec(
    distribution="lognormal",
    mean=180.0,
    min_value=45.0,
    max_value=420.0,
    notes="Assumed heavy-tailed contact-center call duration; requires empirical validation.",
)

PROFILES: dict[str, WorkloadProfile] = {
    "quick_smoke": WorkloadProfile(
        name="quick_smoke",
        description=(
            "Deterministic 20-scenario mandatory coverage set + 8 seeded supplementary scenarios "
            "(28 total) designed to execute well within Yubi's 3-minute evaluation window."
        ),
        traffic_pattern=TrafficPattern.STEADY,
        calls_per_sec=AVG_CALLS_PER_SEC,
        events_per_call=DEFAULT_EVENTS_PER_CALL,
        call_duration_seconds=DEFAULT_CALL_DURATION_SECONDS,
        include_mandatory_set=True,
        supplementary_count=8,
        seed=42,
        semantic_weights={
            WorkloadSemanticCategory.NORMAL: 0.40,
            WorkloadSemanticCategory.POLICY_VIOLATION: 0.20,
            WorkloadSemanticCategory.CONTEXTUAL: 0.20,
            WorkloadSemanticCategory.ADVERSARIAL: 0.20,
        },
        delivery_rates={
            DeliveryBehavior.DUPLICATE: 0.15,
            DeliveryBehavior.OUT_OF_ORDER: 0.15,
        },
    ),
    "baseline_steady": WorkloadProfile(
        name="baseline_steady",
        description="24h average arrival rate (100k calls/day = 1.1574 calls/sec) balanced mix.",
        traffic_pattern=TrafficPattern.STEADY,
        calls_per_sec=AVG_CALLS_PER_SEC,
        events_per_call=DEFAULT_EVENTS_PER_CALL,
        call_duration_seconds=DEFAULT_CALL_DURATION_SECONDS,
        include_mandatory_set=True,
        supplementary_count=80,
        seed=42,
        semantic_weights={
            WorkloadSemanticCategory.NORMAL: 0.70,
            WorkloadSemanticCategory.POLICY_VIOLATION: 0.10,
            WorkloadSemanticCategory.CONTEXTUAL: 0.12,
            WorkloadSemanticCategory.ADVERSARIAL: 0.08,
        },
        delivery_rates={
            DeliveryBehavior.DUPLICATE: 0.05,
            DeliveryBehavior.IDEMPOTENCY_CONFLICT: 0.02,
            DeliveryBehavior.OUT_OF_ORDER: 0.05,
        },
    ),
    "peak_diurnal": WorkloadProfile(
        name="peak_diurnal",
        description="Sustained peak hour (3.5x average = 4.0509 calls/sec) balanced mix.",
        traffic_pattern=TrafficPattern.PEAK,
        calls_per_sec=round(AVG_CALLS_PER_SEC * SUSTAINED_PEAK_MULTIPLIER, 4),
        burst_multiplier=SUSTAINED_PEAK_MULTIPLIER,
        events_per_call=DEFAULT_EVENTS_PER_CALL,
        call_duration_seconds=DEFAULT_CALL_DURATION_SECONDS,
        include_mandatory_set=True,
        supplementary_count=100,
        seed=42,
        semantic_weights={
            WorkloadSemanticCategory.NORMAL: 0.70,
            WorkloadSemanticCategory.POLICY_VIOLATION: 0.10,
            WorkloadSemanticCategory.CONTEXTUAL: 0.12,
            WorkloadSemanticCategory.ADVERSARIAL: 0.08,
        },
        delivery_rates={
            DeliveryBehavior.DUPLICATE: 0.08,
            DeliveryBehavior.OUT_OF_ORDER: 0.08,
        },
    ),
    "burst_spike": WorkloadProfile(
        name="burst_spike",
        description=(
            "Short 30s burst (10x average = 11.5741 calls/sec) atop peak baseline, combining "
            "out-of-order and duplicate delivery."
        ),
        traffic_pattern=TrafficPattern.BURST,
        calls_per_sec=round(AVG_CALLS_PER_SEC * SHORT_BURST_MULTIPLIER, 4),
        burst_multiplier=SHORT_BURST_MULTIPLIER,
        burst_duration_seconds=30.0,
        events_per_call=DEFAULT_EVENTS_PER_CALL,
        call_duration_seconds=DEFAULT_CALL_DURATION_SECONDS,
        include_mandatory_set=True,
        supplementary_count=100,
        seed=42,
        semantic_weights={
            WorkloadSemanticCategory.NORMAL: 0.55,
            WorkloadSemanticCategory.POLICY_VIOLATION: 0.15,
            WorkloadSemanticCategory.CONTEXTUAL: 0.15,
            WorkloadSemanticCategory.ADVERSARIAL: 0.15,
        },
        delivery_rates={
            DeliveryBehavior.DUPLICATE: 0.15,
            DeliveryBehavior.OUT_OF_ORDER: 0.20,
        },
    ),
    "adversarial_stress": WorkloadProfile(
        name="adversarial_stress",
        description="Heavy policy-violation and adversarial mix to stress precision and recall.",
        traffic_pattern=TrafficPattern.PEAK,
        calls_per_sec=round(AVG_CALLS_PER_SEC * SUSTAINED_PEAK_MULTIPLIER, 4),
        burst_multiplier=SUSTAINED_PEAK_MULTIPLIER,
        events_per_call=DEFAULT_EVENTS_PER_CALL,
        call_duration_seconds=DEFAULT_CALL_DURATION_SECONDS,
        include_mandatory_set=True,
        supplementary_count=100,
        seed=42,
        semantic_weights={
            WorkloadSemanticCategory.NORMAL: 0.20,
            WorkloadSemanticCategory.POLICY_VIOLATION: 0.25,
            WorkloadSemanticCategory.CONTEXTUAL: 0.25,
            WorkloadSemanticCategory.ADVERSARIAL: 0.30,
        },
        delivery_rates={
            DeliveryBehavior.DUPLICATE: 0.05,
            DeliveryBehavior.OUT_OF_ORDER: 0.10,
        },
    ),
    "full_regression": WorkloadProfile(
        name="full_regression",
        description=(
            "Full 200-scenario regression dataset (20 mandatory canonical + 180 seeded "
            "parameterized variants across all semantic categories and delivery behaviors)."
        ),
        traffic_pattern=TrafficPattern.STEADY,
        calls_per_sec=AVG_CALLS_PER_SEC,
        events_per_call=DEFAULT_EVENTS_PER_CALL,
        call_duration_seconds=DEFAULT_CALL_DURATION_SECONDS,
        include_mandatory_set=True,
        supplementary_count=180,
        seed=42,
        semantic_weights={
            WorkloadSemanticCategory.NORMAL: 0.40,
            WorkloadSemanticCategory.POLICY_VIOLATION: 0.20,
            WorkloadSemanticCategory.CONTEXTUAL: 0.20,
            WorkloadSemanticCategory.ADVERSARIAL: 0.20,
        },
        delivery_rates={
            DeliveryBehavior.DUPLICATE: 0.15,
            DeliveryBehavior.IDEMPOTENCY_CONFLICT: 0.05,
            DeliveryBehavior.OUT_OF_ORDER: 0.15,
        },
    ),
}


def get_profile(name: str) -> WorkloadProfile:
    """Return a copy of a named WorkloadProfile preset."""
    if name not in PROFILES:
        valid = ", ".join(sorted(PROFILES))
        raise KeyError(f"Unknown workload profile '{name}'. Available: {valid}")
    return PROFILES[name].model_copy(deep=True)
