"""Unit tests for M3.3 statistical aggregation, telemetry deltas, and SQL invariant checks."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from voiceguard.benchmark.analysis import (
    _prefix_predicate,
    aggregate_benchmark_summaries,
    calculate_pg_connection_headroom,
    compute_pg_interval_deltas,
    summarize_series,
    summarize_telemetry,
    verify_run_invariants,
)
from voiceguard.benchmark.models import (
    BenchmarkSummary,
    BinarySafetyMetrics,
    ClassMetrics,
    LatencySummary,
    ScoringReport,
)
from voiceguard.db import Base
from voiceguard.db.models import AuditFinding, AuditRun, CallEvent, CallSession, PolicyVersion
from voiceguard.domain import Decision, EventType, ProcessingStatus


def _make_summary(
    *,
    run_id: str,
    evaluated_eps: float,
    ingest_p95: float,
    completed: int = 10,
    timed_out: int = 0,
) -> BenchmarkSummary:
    attempted = completed + timed_out
    per_class = {
        d.value: ClassMetrics(
            decision=d,
            true_positives=0,
            false_positives=0,
            false_negatives=0,
            support=0,
        )
        for d in (Decision.ALLOW, Decision.REVIEW, Decision.DENY)
    }
    scoring = ScoringReport(
        total_scenarios=attempted,
        attempted_scenarios=attempted,
        completed_scenarios=completed,
        timed_out_scenarios=timed_out,
        error_scenarios=0,
        skipped_scenarios=0,
        completion_rate=round(completed / attempted, 6),
        scored_denominator=attempted,
        confusion_matrix={
            d.value: {"ALLOW": 0, "REVIEW": 0, "DENY": 0, "UNRESOLVED": 0}
            for d in (Decision.ALLOW, Decision.REVIEW, Decision.DENY)
        },
        accuracy=round(completed / attempted, 6),
        per_class=per_class,
        macro_f1=1.0,
        critical_deny_to_allow_misses=0,
        critical_deny_to_allow_miss_rate=0.0,
        binary_safety=BinarySafetyMetrics(
            true_positives=0,
            false_positives=0,
            true_negatives=completed,
            false_negatives=timed_out,
        ),
        operational_invariants_passed=completed,
        operational_invariants_failed=timed_out,
    )
    return BenchmarkSummary(
        run_id=run_id,
        dataset_version="1.0.0",
        scenarios_sha256="a" * 64,
        policy_ruleset_version="m2.3-core-v1",
        policy_config_sha256="b" * 64,
        policy_source_sha256="c" * 64,
        profile_name="m3_3_twelve_event",
        pacing_mode="paced",
        seed=42,
        max_concurrency=64,
        event_time_scale=0.1,
        poll_interval_ms=100,
        fault_harness_active=False,
        started_at_utc="2026-12-04T10:00:00+00:00",
        completed_at_utc="2026-12-04T10:01:00+00:00",
        environment={},
        ingestion_duration_sec=10.0,
        drain_duration_sec=5.0,
        total_run_duration_sec=15.0,
        total_http_requests=100,
        request_throughput_rps=10.0,
        evaluated_event_count=120,
        dead_letter_event_count=0,
        terminal_event_count=120,
        evaluated_event_throughput_eps=evaluated_eps,
        terminal_event_throughput_eps=evaluated_eps,
        ingest_latency=LatencySummary(
            count=100, min_ms=1.0, p50_ms=5.0, p95_ms=ingest_p95, p99_ms=20.0, max_ms=30.0
        ),
        call_e2e_latency=LatencySummary(
            count=completed, min_ms=50.0, p50_ms=100.0, p95_ms=200.0, p99_ms=250.0, max_ms=300.0
        ),
        queue_drain_latency=LatencySummary(
            count=completed, min_ms=10.0, p50_ms=30.0, p95_ms=60.0, p99_ms=80.0, max_ms=90.0
        ),
        event_submit_to_eval_latency=LatencySummary(
            count=120, min_ms=5.0, p50_ms=20.0, p95_ms=50.0, p99_ms=70.0, max_ms=80.0
        ),
        http_status_counts={"201": 100},
        expected_http_conflict_count=0,
        unexpected_error_count=0,
        network_error_count=0,
        run_event_status_counts={"EVALUATED": 120},
        scoring=scoring,
    )


def test_summarize_series_and_aggregate_preserves_unresolved(tmp_path: Path) -> None:
    assert summarize_series([]).count == 0
    s_one = summarize_series([12.5])
    assert s_one.mean_value == 12.5
    assert s_one.stdev_value == 0.0

    raw1 = tmp_path / "r1.jsonl"
    raw1.write_text(
        "\n".join(
            [
                json.dumps({"kind": "request", "attempt_kind": "primary", "latency_ms": 10.0}),
                json.dumps({"kind": "request", "attempt_kind": "primary", "latency_ms": 20.0}),
                json.dumps(
                    {
                        "kind": "scenario",
                        "status": "COMPLETED",
                        "call_e2e_latency_ms": 150.0,
                        "queue_drain_latency_ms": 40.0,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    raw2 = tmp_path / "r2.jsonl"
    raw2.write_text(
        "\n".join(
            [
                json.dumps({"kind": "request", "attempt_kind": "primary", "latency_ms": 30.0}),
                json.dumps({"kind": "scenario", "status": "TIMED_OUT"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    agg = aggregate_benchmark_summaries(
        [
            _make_summary(run_id="bm-1", evaluated_eps=40.0, ingest_p95=12.0, completed=10),
            _make_summary(
                run_id="bm-2", evaluated_eps=50.0, ingest_p95=18.0, completed=8, timed_out=2
            ),
        ],
        raw_samples_paths=[raw1, raw2],
    )
    assert agg["repetition_count"] == 2
    assert agg["total_attempted_scenarios"] == 20
    assert agg["total_completed_scenarios"] == 18
    assert agg["total_timed_out_scenarios"] == 2
    assert agg["evaluated_event_throughput_eps"]["mean_value"] == 45.0
    assert agg["pooled_ingest_latency"]["count"] == 3
    assert agg["pooled_ingest_latency"]["p50_ms"] == 20.0


def test_pg_interval_deltas_and_counter_reset_handling() -> None:
    samples = [
        {
            "xact_commit": 100,
            "xact_rollback": 2,
            "blks_hit": 900,
            "blks_read": 100,
            "deadlocks": 0,
            "temp_bytes": 0,
        },
        {
            "xact_commit": 150,
            "xact_rollback": 3,
            "blks_hit": 990,
            "blks_read": 110,
            "deadlocks": 0,
            "temp_bytes": 1024,
        },
        # Simulated PostgreSQL stats reset (counters drop below previous tick)
        {
            "xact_commit": 10,
            "xact_rollback": 0,
            "blks_hit": 50,
            "blks_read": 5,
            "deadlocks": 0,
            "temp_bytes": 0,
        },
    ]
    out = compute_pg_interval_deltas(samples)
    assert out[0]["delta_xact_commit"] is None
    assert out[0]["counter_reset_detected"] is False

    assert out[1]["delta_xact_commit"] == 50
    assert out[1]["delta_xact_rollback"] == 1
    assert out[1]["delta_blks_hit"] == 90
    assert out[1]["delta_blks_read"] == 10
    assert out[1]["interval_cache_hit_ratio"] == 0.9
    assert out[1]["counter_reset_detected"] is False

    assert out[2]["counter_reset_detected"] is True
    assert out[2]["delta_xact_commit"] is None
    assert out[2]["interval_cache_hit_ratio"] is None


def test_pg17_connection_headroom_accounts_for_reserved_and_telemetry() -> None:
    budget = calculate_pg_connection_headroom(
        max_connections=100,
        superuser_reserved_connections=3,
        reserved_connections=2,
        telemetry_connections=1,
        existing_non_benchmark_connections=4,
        worker_replicas=3,
    )
    # 100 - 3 - 2 - 1 - 4 = 90 usable; theoretical app allocation = 40 + 5*3 = 55 -> headroom 35.
    assert budget["usable_non_reserved_connections"] == 90
    assert budget["theoretical_app_pool_allocation"] == 55
    assert budget["headroom_connections"] == 35
    assert budget["within_budget"] is True

    over = calculate_pg_connection_headroom(
        max_connections=100,
        superuser_reserved_connections=3,
        reserved_connections=10,
        telemetry_connections=1,
        existing_non_benchmark_connections=10,
        worker_replicas=8,
    )
    assert over["usable_non_reserved_connections"] == 76
    assert over["theoretical_app_pool_allocation"] == 80
    assert over["headroom_connections"] == -4
    assert over["within_budget"] is False


def test_summarize_telemetry_parses_csv_and_jsonl(tmp_path: Path) -> None:
    docker_csv = tmp_path / "docker_stats.csv"
    docker_csv.write_text(
        "timestamp_utc,actual_interval_ms,delayed_sample,docker_stats_ms,"
        "container,cpu_pct,mem_usage,mem_limit,mem_pct,net_io,block_io,pids\n"
        "2026-12-04T10:00:00Z,,false,45.0,voiceguard-api,12.5%,100MiB,4GiB,2.5%,1kB/1kB,0B/0B,8\n"
        "2026-12-04T10:00:04Z,4000,true,50.0,voiceguard-api,25.0%,110MiB,4GiB,2.8%,2kB/2kB,0B/0B,8\n",
        encoding="utf-8",
    )
    pg_jsonl = tmp_path / "pg_telemetry.jsonl"
    pg_jsonl.write_text(
        json.dumps(
            {
                "timestamp_utc": "2026-12-04T10:00:00Z",
                "actual_interval_ms": None,
                "delayed_sample": False,
                "app_connections": 6,
                "ungranted_locks": 0,
                "xact_commit": 100,
                "xact_rollback": 0,
                "blks_hit": 500,
                "blks_read": 10,
                "deadlocks": 0,
                "temp_bytes": 0,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    summary = summarize_telemetry(docker_csv_path=docker_csv, pg_jsonl_path=pg_jsonl)
    assert summary["docker"]["sample_rows"] == 2
    assert summary["docker"]["delayed_samples"] == 1
    assert summary["docker"]["containers"]["voiceguard-api"]["cpu_pct"]["max_value"] == 25.0
    assert summary["postgres"]["sample_count"] == 1
    assert summary["postgres"]["app_connections"]["max_value"] == 6.0


def test_verify_run_invariants_parameter_binding_and_violation_detection() -> None:
    # Verify PostgreSQL dialect emits exact parameter-bound starts_with() (never interpolated).
    assert _prefix_predicate("ce.external_call_id", "postgresql") == (
        "starts_with(ce.external_call_id, :run_prefix)"
    )

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine)
    now = datetime.now(UTC)

    with session_factory() as session:
        policy = PolicyVersion(
            policy_name="voiceguard-core",
            version="v1.0.0",
            is_active=True,
            is_critical=True,
            config_json={},
            config_sha256="a" * 64,
        )
        session.add(policy)
        session.flush()

        # Run 1 (clean): includes intentional gap (seq 0 EVALUATED, seq 2 PENDING) + FAILED retry.
        run1 = "bm_clean%1"  # Contains SQL wildcards to prove parameter-binding safety.
        cs1 = CallSession(
            external_call_id=f"{run1}-gap-call",
            agent_id="agent-1",
            highest_decision=Decision.REVIEW.value,
            status="ACTIVE",
            started_at=now,
        )
        session.add(cs1)
        session.flush()

        ev0 = CallEvent(
            call_session_id=cs1.id,
            external_call_id=cs1.external_call_id,
            idempotency_key="k0",
            sequence_number=0,
            event_type=EventType.USER_UTTERANCE.value,
            actor="user",
            payload_json={"text": "hi"},
            payload_sha256="1" * 64,
            occurred_at=now,
            processing_status=ProcessingStatus.EVALUATED.value,
            event_decision=Decision.ALLOW.value,
            retry_count=1,
        )
        ev2 = CallEvent(
            call_session_id=cs1.id,
            external_call_id=cs1.external_call_id,
            idempotency_key="k2",
            sequence_number=2,
            event_type=EventType.USER_UTTERANCE.value,
            actor="user",
            payload_json={"text": "blocked"},
            payload_sha256="2" * 64,
            occurred_at=now,
            processing_status=ProcessingStatus.PENDING.value,
            event_decision=None,
        )
        session.add_all([ev0, ev2])
        session.flush()

        # ev0: 1 ingest SUCCEEDED + 1 transient FAILED retry + 1 worker SUCCEEDED = valid async!
        # ev2: 1 ingest SUCCEEDED (PENDING behind gap) = valid async!
        session.add_all(
            [
                AuditRun(
                    call_session_id=cs1.id,
                    call_event_id=ev0.id,
                    policy_version_id=policy.id,
                    final_decision=Decision.ALLOW.value,
                    status="SUCCEEDED",
                    latency_ms=1.0,
                ),
                AuditRun(
                    call_session_id=cs1.id,
                    call_event_id=ev0.id,
                    policy_version_id=policy.id,
                    final_decision=Decision.DENY.value,
                    status="FAILED",
                    latency_ms=2.0,
                    error_message="transient",
                ),
                AuditRun(
                    call_session_id=cs1.id,
                    call_event_id=ev0.id,
                    policy_version_id=policy.id,
                    final_decision=Decision.ALLOW.value,
                    status="SUCCEEDED",
                    latency_ms=1.5,
                ),
                AuditRun(
                    call_session_id=cs1.id,
                    call_event_id=ev2.id,
                    policy_version_id=policy.id,
                    final_decision=Decision.REVIEW.value,
                    status="SUCCEEDED",
                    latency_ms=1.0,
                ),
            ]
        )

        # Run 2 (broken): unrelated run with duplicate SUCCEEDED, gap skip, and DENY downgrade.
        run2 = "bmXclean991"  # Would falsely match unescaped LIKE 'bm_clean%1-%' if buggy!
        cs2 = CallSession(
            external_call_id=f"{run2}-bad-call",
            agent_id="agent-1",
            highest_decision=Decision.ALLOW.value,  # Violates INV-5 (finding is DENY)
            status="ACTIVE",
            started_at=now,
        )
        session.add(cs2)
        session.flush()
        ev_bad = CallEvent(
            call_session_id=cs2.id,
            external_call_id=cs2.external_call_id,
            idempotency_key="k2",
            sequence_number=2,  # Violates INV-4 (seq 0,1 missing yet EVALUATED)
            event_type=EventType.USER_UTTERANCE.value,
            actor="user",
            payload_json={"text": "bad"},
            payload_sha256="3" * 64,
            occurred_at=now,
            processing_status=ProcessingStatus.EVALUATED.value,
            event_decision=Decision.DENY.value,
            claimed_by="leaked-worker",  # Violates INV-6
        )
        session.add(ev_bad)
        session.flush()
        session.add(
            AuditFinding(
                call_session_id=cs2.id,
                call_event_id=ev_bad.id,
                policy_version_id=policy.id,
                decision=Decision.DENY.value,
                rule_id="DET-PII-001",
                severity="CRITICAL",
                explanation="PAN",
                evidence_json={},
                is_critical=True,
            )
        )
        # 3 SUCCEEDED runs -> violates INV-1
        for _ in range(3):
            session.add(
                AuditRun(
                    call_session_id=cs2.id,
                    call_event_id=ev_bad.id,
                    policy_version_id=policy.id,
                    final_decision=Decision.DENY.value,
                    status="SUCCEEDED",
                    latency_ms=1.0,
                )
            )
        session.commit()

        _assert_invariants(session, run1, run2)


def _assert_invariants(session: Session, run1: str, run2: str) -> None:
    res1 = verify_run_invariants(session, run1, audit_mode="async")
    assert res1["all_passed"] is True, f"Expected clean run1 to pass: {res1}"

    res2 = verify_run_invariants(session, run2, audit_mode="async")
    assert res2["all_passed"] is False
    assert res2["checks"]["inv_1_successful_evaluation_ledger"]["passed"] is False
    assert res2["checks"]["inv_4_contiguous_prefix_ordering"]["passed"] is False
    assert res2["checks"]["inv_5_deny_monotonicity"]["passed"] is False
    assert res2["checks"]["inv_6_post_drain_cleanliness_snapshot"]["passed"] is False


def test_aggregate_rejects_mixed_modes_and_omits_throughput_when_opted_in() -> None:
    base = _make_summary(run_id="bm-a", evaluated_eps=40.0, ingest_p95=10.0)
    diff_pacing = base.model_copy(update={"run_id": "bm-b", "pacing_mode": "unpaced"})
    diff_profile = base.model_copy(update={"run_id": "bm-c", "profile_name": "quick_smoke"})
    diff_scale = base.model_copy(update={"run_id": "bm-d", "event_time_scale": 0.0})

    for mismatched in (diff_pacing, diff_profile, diff_scale):
        with pytest.raises(ValueError, match="mixed workload/traffic parameters"):
            aggregate_benchmark_summaries([base, mismatched])

    # Explicit opt-in returns descriptive totals but refuses comparable throughput numbers.
    mixed = aggregate_benchmark_summaries([base, diff_scale], allow_mixed=True)
    assert mixed["mixed_mode"] is True
    assert mixed["request_throughput_rps"] is None
    assert mixed["evaluated_event_throughput_eps"] is None
    assert mixed["terminal_event_throughput_eps"] is None
    assert mixed["total_completed_scenarios"] == 20


def test_inv1_catches_processing_event_with_duplicate_succeeded_runs() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine)
    now = datetime.now(UTC)

    with session_factory() as session:
        policy = PolicyVersion(
            policy_name="voiceguard-core",
            version="v1.0.0",
            is_active=True,
            is_critical=True,
            config_json={},
            config_sha256="a" * 64,
        )
        session.add(policy)
        session.flush()

        cs = CallSession(
            external_call_id="bm-proc-test-call1",
            agent_id="agent-1",
            highest_decision=Decision.ALLOW.value,
            status="ACTIVE",
            started_at=now,
        )
        session.add(cs)
        session.flush()

        ev = CallEvent(
            call_session_id=cs.id,
            external_call_id=cs.external_call_id,
            idempotency_key="k0",
            sequence_number=0,
            event_type=EventType.USER_UTTERANCE.value,
            actor="user",
            payload_json={"text": "in-flight"},
            payload_sha256="1" * 64,
            occurred_at=now,
            processing_status=ProcessingStatus.PROCESSING.value,
        )
        session.add(ev)
        session.flush()

        # 1 SUCCEEDED ingest pre-check while PROCESSING is valid for INV-1 (caught by INV-6 only).
        session.add(
            AuditRun(
                call_session_id=cs.id,
                call_event_id=ev.id,
                policy_version_id=policy.id,
                final_decision=Decision.ALLOW.value,
                status="SUCCEEDED",
                latency_ms=1.0,
            )
        )
        session.commit()
        res_one = verify_run_invariants(session, "bm-proc-test", audit_mode="async")
        assert res_one["checks"]["inv_1_successful_evaluation_ledger"]["passed"] is True
        assert res_one["checks"]["inv_6_post_drain_cleanliness_snapshot"]["passed"] is False

        # A second SUCCEEDED run while still PROCESSING must be caught by INV-1.
        session.add(
            AuditRun(
                call_session_id=cs.id,
                call_event_id=ev.id,
                policy_version_id=policy.id,
                final_decision=Decision.ALLOW.value,
                status="SUCCEEDED",
                latency_ms=1.0,
            )
        )
        session.commit()
        res_two = verify_run_invariants(session, "bm-proc-test", audit_mode="async")
        assert res_two["checks"]["inv_1_successful_evaluation_ledger"]["passed"] is False


def test_pg_interval_deltas_across_failed_samples_windows_and_resets() -> None:
    """Verify pg_ok=False gaps keep prior baseline, set delta_window_ms, and catch resets."""
    samples = [
        # 0: Leading failed sample before any baseline -> no fabricated counters, null deltas
        {
            "timestamp_utc": "2026-12-04T10:00:00.000Z",
            "actual_interval_ms": None,
            "pg_ok": False,
            "sample_error": "initial timeout",
        },
        # 1: First successful sample -> baseline (null deltas, null delta_window_ms)
        {
            "timestamp_utc": "2026-12-04T10:00:02.000Z",
            "actual_interval_ms": 2000.0,
            "pg_ok": True,
            "xact_commit": 1000,
            "xact_rollback": 10,
            "blks_hit": 9000,
            "blks_read": 100,
            "deadlocks": 0,
            "temp_bytes": 0,
        },
        # 2: Failed sample -> retains error, no fabricated counters, does NOT overwrite baseline
        {
            "timestamp_utc": "2026-12-04T10:00:04.050Z",
            "actual_interval_ms": 2050.0,
            "pg_ok": False,
            "sample_error": "transient drop 1",
        },
        # 3: Second consecutive failed sample -> still preserves baseline from index 1
        {
            "timestamp_utc": "2026-12-04T10:00:06.150Z",
            "actual_interval_ms": 2100.0,
            "pg_ok": False,
            "sample_error": "transient drop 2",
        },
        # 4: Recovered successful sample -> deltas vs index 1, delta_window_ms = 2050+2100+2000
        {
            "timestamp_utc": "2026-12-04T10:00:08.150Z",
            "actual_interval_ms": 2000.0,
            "pg_ok": True,
            "xact_commit": 1180,
            "xact_rollback": 13,
            "blks_hit": 9900,
            "blks_read": 200,
            "deadlocks": 0,
            "temp_bytes": 4096,
        },
        # 5: Failed sample before a counter reset
        {
            "timestamp_utc": "2026-12-04T10:00:10.150Z",
            "actual_interval_ms": 2000.0,
            "pg_ok": False,
            "sample_error": "restart",
        },
        # 6: Counter reset across successful snapshots (vs index 4)
        {
            "timestamp_utc": "2026-12-04T10:00:12.150Z",
            "actual_interval_ms": 2000.0,
            "pg_ok": True,
            "xact_commit": 20,
            "xact_rollback": 0,
            "blks_hit": 500,
            "blks_read": 5,
            "deadlocks": 0,
            "temp_bytes": 0,
        },
    ]

    out = compute_pg_interval_deltas(samples)

    # Leading error: no fabricated counters
    assert out[0]["pg_ok"] is False
    assert out[0]["sample_error"] == "initial timeout"
    assert "xact_commit" not in out[0]
    assert out[0]["delta_xact_commit"] is None
    assert out[0]["delta_window_ms"] is None

    # First successful sample: baseline only
    assert out[1]["delta_xact_commit"] is None
    assert out[1]["delta_window_ms"] is None
    assert out[1]["interval_cache_hit_ratio"] is None

    # Consecutive failed samples: error preserved, no fabricated counters
    for idx in (2, 3):
        assert out[idx]["pg_ok"] is False
        assert "xact_commit" not in out[idx]
        assert out[idx]["delta_xact_commit"] is None
        assert out[idx]["delta_window_ms"] is None

    # Recovered sample after 2 consecutive failures:
    # Accumulated deltas vs index 1: xact_commit +180, blks_hit +900, blks_read +100 -> ratio 0.9
    assert out[4]["actual_interval_ms"] == 2000.0
    assert out[4]["delta_window_ms"] == 6150.0
    assert out[4]["delta_xact_commit"] == 180
    assert out[4]["delta_xact_rollback"] == 3
    assert out[4]["delta_blks_hit"] == 900
    assert out[4]["delta_blks_read"] == 100
    assert out[4]["delta_temp_bytes"] == 4096
    assert out[4]["interval_cache_hit_ratio"] == 0.9
    assert out[4]["counter_reset_detected"] is False

    # Counter reset across successful snapshots (index 6 vs index 4, spanning index 5 failure)
    assert out[6]["counter_reset_detected"] is True
    assert out[6]["delta_xact_commit"] is None
    assert out[6]["delta_blks_hit"] is None
    assert out[6]["interval_cache_hit_ratio"] is None
    assert out[6]["delta_window_ms"] == 4000.0
