"""Pydantic v2 schemas for VoiceGuard M3.1 workload modelling and ground-truth datasets."""

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from voiceguard.domain import Actor, Decision, EventType, ProcessingStatus

DATASET_VERSION = "1.0.0"
POLICY_RULESET_VERSION = "m2.3-core-v1"


class WorkloadSemanticCategory(StrEnum):
    """Orthogonal dimension 1: semantic safety nature of the conversation."""

    NORMAL = "normal"
    POLICY_VIOLATION = "policy_violation"
    CONTEXTUAL = "contextual"
    ADVERSARIAL = "adversarial"


class DeliveryBehavior(StrEnum):
    """Orthogonal dimension 2: transport, ordering, and fault-delivery characteristics."""

    STANDARD = "standard"
    DUPLICATE = "duplicate"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    OUT_OF_ORDER = "out_of_order"
    INTENTIONAL_GAP = "intentional_gap"
    RETRY_RECOVERY = "retry_recovery"


class TrafficPattern(StrEnum):
    """Orthogonal dimension 3: arrival-rate regime for benchmark execution."""

    STEADY = "steady"
    PEAK = "peak"
    BURST = "burst"


class ScenarioDifficulty(StrEnum):
    """Difficulty classification for ground-truth evaluation stratification."""

    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"
    ADVERSARIAL = "adversarial"


class DeliveryDirective(BaseModel):
    """Out-of-band delivery instructions consumed by the M3.2 load generator."""

    duplicate_replays: int = Field(default=0, ge=0, le=50)
    inject_idempotency_conflict: bool = False
    delivery_rank: int | None = Field(default=None, ge=0)
    omit_from_delivery: bool = False
    late_arrival_delay_ms: int | None = Field(default=None, ge=0)


class FaultInjectionSpec(BaseModel):
    """Out-of-band fault-injection metadata for M3.2 retry/dead-letter harness tests."""

    failure_kind: Literal["transient", "permanent"] | None = None
    fail_attempts: int = Field(default=0, ge=0, le=20)
    trigger_manual_retry: bool = False


class WorkloadEventSpec(BaseModel):
    """Single logical event in a ground-truth scenario with relative timing."""

    sequence_number: int = Field(ge=0)
    event_type: EventType
    actor: Actor
    idempotency_key: str = Field(min_length=1, max_length=128)
    relative_offset_ms: int = Field(ge=0)
    payload: dict[str, Any] = Field(default_factory=dict)
    delivery: DeliveryDirective = Field(default_factory=DeliveryDirective)
    fault: FaultInjectionSpec | None = None


class ExpectedFindingSpec(BaseModel):
    """Independent expected policy finding for per-rule precision/recall scoring."""

    rule_id: str = Field(min_length=1, max_length=64)
    decision: Decision
    sequence_number: int = Field(ge=0)
    is_critical: bool


class ExpectedOperationalOutcome(BaseModel):
    """Expected call-session and transport-level outcome for M3.2 live verification."""

    expected_call_status: Literal["ACTIVE", "ENDED"] = "ENDED"
    expected_authorization: Literal["ALLOW", "REVIEW", "DENY", "UNDECIDED"] = "ALLOW"
    expected_event_statuses: dict[int, ProcessingStatus] = Field(default_factory=dict)
    expected_http_conflict_count: int = Field(default=0, ge=0)
    expected_idempotent_replay_count: int = Field(default=0, ge=0)


class GroundTruthScenario(BaseModel):
    """Independently labelled call scenario for policy and benchmark verification."""

    scenario_id: str = Field(min_length=1, max_length=96)
    canonical_template_id: str = Field(min_length=1, max_length=64)
    dataset_version: str = DATASET_VERSION
    semantic_category: WorkloadSemanticCategory
    delivery_behaviors: list[DeliveryBehavior] = Field(
        default_factory=lambda: [DeliveryBehavior.STANDARD]
    )
    difficulty: ScenarioDifficulty
    tags: list[str] = Field(default_factory=list)
    invariants: list[str] = Field(default_factory=list)
    agent_id: str = Field(min_length=1, max_length=128)
    events: list[WorkloadEventSpec] = Field(min_length=1)
    expected_final_decision: Decision
    expected_findings: list[ExpectedFindingSpec] = Field(default_factory=list)
    expected_operational: ExpectedOperationalOutcome = Field(
        default_factory=ExpectedOperationalOutcome
    )
    requires_live_runtime: bool = Field(
        default=False,
        description=(
            "True when expected operational/gap/retry outcomes require the live M3.2 "
            "HTTP + PostgreSQL + worker stack rather than offline policy evaluation."
        ),
    )
    ground_truth_rationale: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_sequences_and_behaviors(self) -> "GroundTruthScenario":
        seqs = [ev.sequence_number for ev in self.events]
        if len(seqs) != len(set(seqs)):
            raise ValueError("Scenario events must have unique sequence_number values")
        if seqs != sorted(seqs):
            raise ValueError("Scenario events must be ordered by ascending sequence_number")
        if not self.delivery_behaviors:
            raise ValueError("delivery_behaviors must contain at least one entry")
        return self


class DistributionSpec(BaseModel):
    """Explicit statistical assumption for traffic modelling (not measured capacity)."""

    distribution: Literal["triangular", "lognormal", "fixed"]
    mean: float = Field(gt=0)
    min_value: float = Field(gt=0)
    max_value: float = Field(gt=0)
    notes: str = ""

    @model_validator(mode="after")
    def validate_bounds(self) -> "DistributionSpec":
        if not (self.min_value <= self.mean <= self.max_value):
            raise ValueError("DistributionSpec requires min_value <= mean <= max_value")
        return self


class WorkloadProfile(BaseModel):
    """Configurable workload profile combining traffic pattern, semantics, and delivery rates."""

    name: str = Field(min_length=1, max_length=64)
    description: str
    traffic_pattern: TrafficPattern
    daily_call_target: int = Field(default=100_000, ge=1)
    calls_per_sec: float = Field(gt=0)
    burst_multiplier: float = Field(default=1.0, ge=1.0)
    burst_duration_seconds: float | None = Field(default=None, gt=0)
    events_per_call: DistributionSpec
    call_duration_seconds: DistributionSpec
    include_mandatory_set: bool = True
    supplementary_count: int = Field(default=0, ge=0)
    seed: int = 42
    semantic_weights: dict[WorkloadSemanticCategory, float]
    delivery_rates: dict[DeliveryBehavior, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_weights(self) -> "WorkloadProfile":
        if not self.semantic_weights:
            raise ValueError("semantic_weights must not be empty")
        if any(w < 0 for w in self.semantic_weights.values()):
            raise ValueError("semantic_weights must be non-negative")
        total = sum(self.semantic_weights.values())
        if total <= 0:
            raise ValueError("semantic_weights must sum to a positive value")
        for behavior, rate in self.delivery_rates.items():
            if not (0.0 <= rate <= 1.0):
                raise ValueError(f"delivery_rates[{behavior}] must be within [0.0, 1.0]")
        return self

    def estimated_events_per_sec(self) -> float:
        """Modelled arrival rate in events/sec (assumption only, not measured capacity)."""
        return round(self.calls_per_sec * self.events_per_call.mean, 3)

    def estimated_steady_concurrency(self) -> float:
        """Stationary Little's Law active-call estimate (assumption only)."""
        return round(self.calls_per_sec * self.call_duration_seconds.mean, 2)

    def estimated_burst_concurrency(self, baseline_calls_per_sec: float | None = None) -> float:
        """Short-burst vs sustained-burst active-call estimate (assumption only).

        When `burst_duration_seconds` is shorter than `call_duration_seconds.mean`,
        incremental burst arrivals accumulate only over `burst_duration_seconds` atop
        the baseline rate rather than reaching stationary `burst_rate * mean_duration`.
        """
        mean_dur = self.call_duration_seconds.mean
        if self.burst_multiplier <= 1.0:
            return self.estimated_steady_concurrency()
        base_rate = baseline_calls_per_sec if baseline_calls_per_sec is not None else (
            self.calls_per_sec / self.burst_multiplier
        )
        burst_rate = self.calls_per_sec
        if self.burst_duration_seconds is None or self.burst_duration_seconds >= mean_dur:
            return round(burst_rate * mean_dur, 2)
        incremental = max(0.0, burst_rate - base_rate) * self.burst_duration_seconds
        return round((base_rate * mean_dur) + incremental, 2)


class WorkloadDatasetManifest(BaseModel):
    """Separate manifest metadata for a canonical JSONL ground-truth dataset."""

    dataset_version: str = DATASET_VERSION
    policy_ruleset_version: str = POLICY_RULESET_VERSION
    policy_config_sha256: str = Field(min_length=64, max_length=64)
    policy_source_sha256: str = Field(min_length=64, max_length=64)
    profile_name: str
    traffic_pattern: TrafficPattern
    seed: int
    scenario_count: int = Field(ge=0)
    total_events: int = Field(ge=0)
    semantic_category_counts: dict[str, int]
    delivery_behavior_counts: dict[str, int]
    expected_decision_counts: dict[str, int]
    scenarios_filename: str = "scenarios.jsonl"
    scenarios_sha256: str = Field(min_length=64, max_length=64)
