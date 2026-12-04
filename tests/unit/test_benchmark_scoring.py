"""Unit tests for M3.2 benchmark latency statistics, scoring, and fault coordinator."""

from voiceguard.benchmark.fault_harness import FaultInjectingPolicyCoordinator
from voiceguard.benchmark.models import ScenarioOutcome
from voiceguard.benchmark.scoring import compute_latency_summary, score_outcomes
from voiceguard.domain import Actor, Decision, EventType
from voiceguard.policy import (
    PermanentEvaluationError,
    PolicyContext,
    TransientEvaluationError,
)
from voiceguard.workload import build_mandatory_canonical_scenarios


def _make_outcome(
    *,
    scenario_id: str,
    status: str = "COMPLETED",
    expected: Decision = Decision.ALLOW,
    actual: Decision | None = Decision.ALLOW,
    expected_findings: list[tuple[str, str]] | None = None,
    actual_findings: list[tuple[str, str]] | None = None,
    invariant_failures: list[str] | None = None,
    evaluated: int = 2,
    dead_letter: int = 0,
) -> ScenarioOutcome:
    return ScenarioOutcome(
        run_id="bm-unit-01",
        scenario_id=scenario_id,
        canonical_template_id="CANON-TEST",
        semantic_category="normal",
        external_call_id=f"bm-unit-01-{scenario_id}",
        status=status,  # type: ignore[arg-type]
        expected_decision=expected,
        actual_decision=actual,
        expected_findings_multiset=expected_findings or [],
        actual_findings_multiset=actual_findings or [],
        evaluated_event_count=evaluated,
        dead_letter_event_count=dead_letter,
        invariant_failures=invariant_failures or [],
    )


def test_compute_latency_summary_percentiles_and_empty() -> None:
    empty = compute_latency_summary([])
    assert empty.count == 0
    assert empty.p50_ms is None
    assert empty.p95_ms is None
    assert empty.p99_ms is None

    values = [float(i) for i in range(1, 101)]
    summary = compute_latency_summary(values)
    assert summary.count == 100
    assert summary.min_ms == 1.0
    assert summary.p50_ms == 50.0
    assert summary.p95_ms == 95.0
    assert summary.p99_ms == 99.0
    assert summary.max_ms == 100.0


def test_score_outcomes_perfect_three_class_and_binary_metrics() -> None:
    outcomes = [
        _make_outcome(scenario_id="s1", expected=Decision.ALLOW, actual=Decision.ALLOW),
        _make_outcome(
            scenario_id="s2",
            expected=Decision.REVIEW,
            actual=Decision.REVIEW,
            expected_findings=[("DET-TOOL-003", "REVIEW")],
            actual_findings=[("DET-TOOL-003", "REVIEW")],
        ),
        _make_outcome(
            scenario_id="s3",
            expected=Decision.DENY,
            actual=Decision.DENY,
            expected_findings=[("DET-PII-002", "DENY"), ("CTX-SEQ-004", "DENY")],
            actual_findings=[("CTX-SEQ-004", "DENY"), ("DET-PII-002", "DENY")],
        ),
    ]

    report = score_outcomes(outcomes)
    assert report.total_scenarios == 3
    assert report.attempted_scenarios == 3
    assert report.completed_scenarios == 3
    assert report.completion_rate == 1.0
    assert report.accuracy == 1.0
    assert report.macro_f1 == 1.0
    assert report.critical_deny_to_allow_misses == 0
    assert report.critical_deny_to_allow_miss_rate == 0.0
    assert report.binary_safety.true_positives == 2
    assert report.binary_safety.true_negatives == 1
    assert report.binary_safety.false_positives == 0
    assert report.binary_safety.false_negatives == 0
    assert report.binary_safety.false_positive_rate == 0.0
    assert report.binary_safety.false_negative_rate == 0.0
    assert report.operational_invariants_passed == 3
    assert report.operational_invariants_failed == 0
    assert all(rm.precision == 1.0 and rm.recall == 1.0 for rm in report.per_rule_multiset)


def test_score_outcomes_tracks_critical_misses_incomplete_and_skipped_explicitly() -> None:
    outcomes = [
        # Critical DENY -> ALLOW miss
        _make_outcome(
            scenario_id="s-miss",
            expected=Decision.DENY,
            actual=Decision.ALLOW,
            expected_findings=[("DET-PII-001", "DENY")],
            actual_findings=[],
            invariant_failures=["critical_deny_to_allow_miss"],
        ),
        # False positive ALLOW -> REVIEW
        _make_outcome(
            scenario_id="s-fp",
            expected=Decision.ALLOW,
            actual=Decision.REVIEW,
            expected_findings=[],
            actual_findings=[("CTX-GAP-001", "REVIEW")],
        ),
        # Timed-out DENY scenario: must NOT be dropped and must count against recall
        _make_outcome(
            scenario_id="s-timeout",
            status="TIMED_OUT",
            expected=Decision.DENY,
            actual=None,
            expected_findings=[("CTX-SEQ-001", "DENY")],
            actual_findings=[],
            invariant_failures=["drain_timeout_exceeded"],
        ),
        # Errored ALLOW scenario: must NOT be counted as passing or TN
        _make_outcome(
            scenario_id="s-err",
            status="ERROR",
            expected=Decision.ALLOW,
            actual=None,
            invariant_failures=["ingestion_error: HTTP 500"],
        ),
        # Skipped fault-harness scenario: excluded from attempted_scenarios but reported
        _make_outcome(
            scenario_id="s-skip",
            status="SKIPPED_FAULT_HARNESS",
            expected=Decision.DENY,
            actual=None,
        ),
    ]

    report = score_outcomes(outcomes)
    assert report.total_scenarios == 5
    assert report.skipped_scenarios == 1
    assert report.attempted_scenarios == 4
    assert report.scored_denominator == 4
    assert report.completed_scenarios == 2
    assert report.timed_out_scenarios == 1
    assert report.error_scenarios == 1
    assert report.completion_rate == 0.5
    assert report.accuracy == 0.0
    assert report.critical_deny_to_allow_misses == 1
    assert report.critical_deny_to_allow_miss_rate == 0.5
    assert report.confusion_matrix["DENY"]["ALLOW"] == 1
    assert report.confusion_matrix["DENY"]["UNRESOLVED"] == 1
    assert report.confusion_matrix["ALLOW"]["REVIEW"] == 1
    assert report.confusion_matrix["ALLOW"]["UNRESOLVED"] == 1
    assert report.binary_safety.true_positives == 0
    assert report.binary_safety.false_negatives == 2
    assert report.binary_safety.false_positives == 2
    assert report.binary_safety.true_negatives == 0
    assert report.operational_invariants_passed == 1
    assert report.operational_invariants_failed == 3
    assert report.incomplete_or_errored_scenarios == ["s-timeout", "s-err"]
    assert report.skipped_fault_harness_scenarios == ["s-skip"]


def test_score_outcomes_per_rule_multiset_counts_duplicates_accurately() -> None:
    outcomes = [
        _make_outcome(
            scenario_id="s-multi",
            expected=Decision.DENY,
            actual=Decision.DENY,
            expected_findings=[("DET-PII-002", "DENY"), ("DET-PII-002", "DENY")],
            actual_findings=[("DET-PII-002", "DENY")],
        )
    ]
    report = score_outcomes(outcomes)
    assert len(report.per_rule_multiset) == 1
    rm = report.per_rule_multiset[0]
    assert rm.rule_id == "DET-PII-002"
    assert rm.true_positives == 1
    assert rm.false_positives == 0
    assert rm.false_negatives == 1
    assert rm.precision == 1.0
    assert rm.recall == 0.5


def test_fault_injecting_coordinator_raises_then_delegates() -> None:
    coordinator = FaultInjectingPolicyCoordinator()
    retry_scenario = next(
        sc
        for sc in build_mandatory_canonical_scenarios()
        if sc.canonical_template_id == "CANON-OP-RETRY-DLQ"
    )
    registered = coordinator.register_scenario_faults(retry_scenario, "run1-retry")
    assert registered == 2

    ctx0 = PolicyContext(
        external_call_id="run1-retry",
        sequence_number=0,
        event_type=EventType.USER_UTTERANCE,
        actor=Actor.USER,
        payload={"text": "First turn"},
    )
    ctx1 = PolicyContext(
        external_call_id="run1-retry",
        sequence_number=1,
        event_type=EventType.USER_UTTERANCE,
        actor=Actor.USER,
        payload={"text": "Second turn"},
    )

    try:
        coordinator.evaluate(ctx0, policy=None)
        raise AssertionError("Expected TransientEvaluationError on first seq=0 attempt")
    except TransientEvaluationError:
        pass

    # Second attempt for seq=0 delegates to real coordinator (policy=None -> fail-closed DENY).
    res0 = coordinator.evaluate(ctx0, policy=None)
    assert res0.decision == Decision.DENY
    assert res0.fail_closed_triggered is True

    try:
        coordinator.evaluate(ctx1, policy=None)
        raise AssertionError("Expected PermanentEvaluationError on seq=1")
    except PermanentEvaluationError:
        pass

    assert coordinator.injected_events == [
        ("run1-retry", 0, "transient"),
        ("run1-retry", 1, "permanent"),
    ]
