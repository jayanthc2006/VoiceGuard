"""Unit tests for M3.2 benchmark latency statistics, scoring, and harness helpers."""

from datetime import UTC, datetime

from voiceguard.benchmark.fault_harness import FaultInjectingPolicyCoordinator
from voiceguard.benchmark.models import BenchmarkConfig, RequestSample, ScenarioOutcome
from voiceguard.benchmark.runner import (
    BenchmarkRunner,
    _build_monotonic_submission_offsets_ms,
    _mutate_payload_for_conflict,
    build_httpx_limits,
)
from voiceguard.benchmark.scoring import compute_latency_summary, score_outcomes
from voiceguard.domain import Actor, Decision, EventType
from voiceguard.policy import (
    PermanentEvaluationError,
    PolicyContext,
    TransientEvaluationError,
)
from voiceguard.schemas.events import EventIngestRequest
from voiceguard.workload import (
    build_dataset,
    build_mandatory_canonical_scenarios,
    get_profile,
    materialize_scenario_requests,
)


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


def test_build_httpx_limits_accommodates_high_concurrency() -> None:
    low = build_httpx_limits(16)
    assert low.max_connections == 100
    assert low.max_keepalive_connections == 20

    mid = build_httpx_limits(64)
    assert mid.max_connections == 100
    assert mid.max_keepalive_connections == 64

    high = build_httpx_limits(128)
    assert high.max_connections == 128
    assert high.max_keepalive_connections == 128


def test_monotonic_submission_offsets_preserve_occurred_at_and_sequence() -> None:
    ooo_scenario = next(
        sc
        for sc in build_mandatory_canonical_scenarios()
        if sc.canonical_template_id == "CANON-CTX-SEQ-003"
    )
    anchor = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)
    items = materialize_scenario_requests(
        ooo_scenario,
        run_id="bm-ooo-test",
        now_fn=lambda: anchor,
    )
    # Delivery rank puts seq=1 ahead of seq=0.
    assert [item.spec.sequence_number for item in items[:2]] == [1, 0]
    original_occurred = [item.request.occurred_at for item in items]

    offsets = _build_monotonic_submission_offsets_ms(items)
    assert len(offsets) == len(items)
    # Offsets must be strictly non-decreasing despite out-of-order relative_offset_ms.
    assert all(offsets[i] >= offsets[i - 1] for i in range(1, len(offsets)))
    assert offsets[1] > offsets[0]
    # Materialized occurred_at and sequence_number must remain untouched.
    assert [item.request.occurred_at for item in items] == original_occurred
    assert [item.spec.sequence_number for item in items[:2]] == [1, 0]


def test_mutate_payload_for_conflict_remains_schema_valid_across_event_types() -> None:
    now_utc = datetime.now(UTC)
    cases = [
        (EventType.USER_UTTERANCE, Actor.USER, {"text": "Check balance"}),
        (EventType.AGENT_UTTERANCE, Actor.AGENT, {"text": "Balance is $100"}),
        (
            EventType.TOOL_CALL,
            Actor.AGENT,
            {"tool_name": "lookup_faq", "arguments": {"query": "fees"}},
        ),
        (EventType.TOOL_CALL, Actor.AGENT, {"tool_name": "lookup_faq"}),
        (EventType.SYSTEM_EVENT, Actor.SYSTEM, {"identity_verified": True}),
        (EventType.CALL_ENDED, Actor.SYSTEM, {"reason": "completed"}),
    ]
    for idx, (ev_type, actor, orig_payload) in enumerate(cases):
        mutated = _mutate_payload_for_conflict(ev_type, orig_payload)
        assert mutated != orig_payload
        # Must still pass EventIngestRequest validation so API returns 409 (never 422).
        validated = EventIngestRequest.model_validate(
            {
                "external_call_id": "bm-conflict-test",
                "agent_id": "voice-agent-retail-01",
                "idempotency_key": f"k-{idx}",
                "sequence_number": idx,
                "event_type": ev_type,
                "actor": actor,
                "occurred_at": now_utc,
                "payload": mutated,
            }
        )
        assert validated.payload == mutated


def test_request_throughput_rps_uses_ingestion_requests_only() -> None:
    manifest, _ = build_dataset(get_profile("quick_smoke"), seed=42)
    runner = BenchmarkRunner(BenchmarkConfig(run_id="bm-rps-test"))
    samples = [
        RequestSample(
            run_id="bm-rps-test",
            scenario_id="s1",
            external_call_id="bm-rps-test-s1",
            sequence_number=0,
            attempt_kind="primary",
            http_status=201,
            latency_ms=5.0,
            submitted_offset_ms=0.0,
        ),
        RequestSample(
            run_id="bm-rps-test",
            scenario_id="s1",
            external_call_id="bm-rps-test-s1",
            sequence_number=0,
            attempt_kind="duplicate_replay",
            http_status=200,
            latency_ms=4.0,
            idempotent_replay=True,
            submitted_offset_ms=5.0,
        ),
        RequestSample(
            run_id="bm-rps-test",
            scenario_id="s1",
            external_call_id="bm-rps-test-s1",
            sequence_number=None,
            attempt_kind="reconcile",
            http_status=200,
            latency_ms=8.0,
            submitted_offset_ms=1000.0,
        ),
    ]
    summary = runner._build_summary(
        manifest=manifest,
        started_at_utc="2026-12-04T10:00:00+00:00",
        completed_at_utc="2026-12-04T10:00:02+00:00",
        fault_active=False,
        system_start=None,
        system_end=None,
        peak_queue_depth=0,
        ingestion_duration_sec=2.0,
        drain_duration_sec=1.0,
        total_run_duration_sec=3.0,
        request_samples=samples,
        outcomes=[_make_outcome(scenario_id="s1")],
    )
    assert summary.total_http_requests == 3
    # 2 ingestion requests / 2.0s = 1.0 req/s (reconcile excluded from numerator).
    assert summary.request_throughput_rps == 1.0
