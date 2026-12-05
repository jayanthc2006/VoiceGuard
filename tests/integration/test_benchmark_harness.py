"""Integration tests for VoiceGuard M3.2 benchmark harness and in-process fault harness.

Note on database scope: these tests run against an isolated file-backed SQLite database
with Alembic migrations applied to verify functional HTTP ingestion, async worker
draining, idempotency (200/409), out-of-order evaluation, gap reconciliation, artifact
output, and M2.2 retry/dead-letter handling. PostgreSQL FOR UPDATE SKIP LOCKED
concurrency behavior is covered by `tests/concurrency/test_postgres_locking.py` and
formal M3.3 PostgreSQL benchmarks.
"""

import asyncio
import hashlib
import json
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from voiceguard.benchmark.analysis import verify_run_invariants
from voiceguard.benchmark.fault_harness import FaultInjectingPolicyCoordinator
from voiceguard.benchmark.models import BenchmarkConfig
from voiceguard.benchmark.runner import BenchmarkRunner, _ScenarioRunState
from voiceguard.config import Settings
from voiceguard.db.models import AuditFinding, AuditRun, CallEvent, CallSession, PolicyVersion
from voiceguard.domain import Decision, EventType, ProcessingStatus
from voiceguard.main import create_app
from voiceguard.schemas.events import CallAuditResponse, CallEventSummary
from voiceguard.services import AuditCoordinator, MetricsCollector
from voiceguard.worker import AuditWorker, QueueClaimer
from voiceguard.workload import (
    TrafficPattern,
    build_dataset,
    build_mandatory_canonical_scenarios,
    get_profile,
    write_dataset,
)


def _start_background_worker(
    *,
    settings: Settings,
    session_factory,
    policy_coordinator,
    worker_id: str,
) -> tuple[AuditWorker, threading.Thread]:
    """Start a real M2 AuditWorker in a background thread for async-mode testing."""
    worker_audit = AuditCoordinator(
        settings=settings,
        policy_coordinator=policy_coordinator,
        metrics=MetricsCollector(),
    )
    claimer = QueueClaimer(
        session_factory=session_factory,
        lease_seconds=settings.worker_lease_seconds,
        max_event_retries=settings.max_event_retries,
    )
    worker = AuditWorker(
        settings=settings,
        session_factory=session_factory,
        audit_coordinator=worker_audit,
        claimer=claimer,
        worker_id=worker_id,
    )
    worker.write_heartbeat("RUNNING")

    def _loop() -> None:
        while not worker.stop_event.is_set():
            worked = worker.run_once()
            if not worked:
                worker.write_heartbeat("RUNNING")
                time.sleep(0.02)
        worker.write_heartbeat("STOPPED")

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    return worker, thread


def test_benchmark_runner_quick_smoke_end_to_end_async_worker(
    db_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run M3.1 quick_smoke through BenchmarkRunner + ASGI app + real async AuditWorker."""
    monkeypatch.setenv("VOICEGUARD_VOICE_GATEWAY_TOKEN", "test-bm-vg-token")
    monkeypatch.setenv("VOICEGUARD_IDENTITY_VERIFIER_TOKEN", "test-bm-id-token")
    monkeypatch.setenv("VOICEGUARD_TOOL_RUNNER_TOKEN", "test-bm-tool-token")
    settings = Settings(
        env="test",
        database_url=db_url,
        audit_mode="async",
        fail_closed=True,
        gap_timeout_seconds=1,
        worker_poll_interval_seconds=0.05,
        worker_heartbeat_stale_seconds=30,
        voice_gateway_token="test-bm-vg-token",
        identity_verifier_token="test-bm-id-token",
        tool_runner_token="test-bm-tool-token",
    )
    app = create_app(settings=settings, init_schema=False, seed_default_policy=True)
    out_dir = tmp_path / "quick_smoke_out"

    async def _execute():
        async with app.router.lifespan_context(app):
            worker, thread = _start_background_worker(
                settings=settings,
                session_factory=app.state.session_factory,
                policy_coordinator=app.state.policy_coordinator,
                worker_id="bm-test-worker-1",
            )
            try:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport,
                    base_url="http://testserver",
                ) as client:
                    cfg = BenchmarkConfig(
                        base_url="http://testserver",
                        profile_name="quick_smoke",
                        seed=42,
                        pacing_mode="unpaced",
                        max_concurrency=4,
                        poll_interval_ms=50,
                        drain_timeout_seconds=30.0,
                        wait_ready_seconds=5.0,
                        reconcile_wait_seconds=1.1,
                        output_dir=str(out_dir),
                        run_id="bm-smoke-int",
                        fault_harness_active=False,
                    )
                    runner = BenchmarkRunner(cfg, client=client)
                    return await runner.run()
            finally:
                worker.request_stop()
                thread.join(timeout=5.0)

    summary, artifact_dir = asyncio.run(_execute())
    assert artifact_dir == out_dir

    # quick_smoke has 28 scenarios: 27 runnable + 1 fault-injected (skipped without fault harness).
    assert summary.scoring.total_scenarios == 28
    assert summary.scoring.skipped_scenarios == 1
    assert summary.scoring.skipped_fault_harness_scenarios == ["canon-020-op-retry-and-dlq"]
    assert summary.scoring.attempted_scenarios == 27
    assert summary.scoring.completed_scenarios == 27
    assert summary.scoring.timed_out_scenarios == 0
    assert summary.scoring.error_scenarios == 0
    assert summary.scoring.critical_deny_to_allow_misses == 0
    assert summary.scoring.accuracy == 1.0
    assert summary.scoring.operational_invariants_failed == 0

    # Verify idempotency conflict probe returned HTTP 409 (and zero HTTP 422).
    assert summary.expected_http_conflict_count >= 1
    assert summary.http_status_counts.get("409", 0) == summary.expected_http_conflict_count
    assert summary.http_status_counts.get("422", 0) == 0
    assert summary.unexpected_error_count == 0

    # Verify separated latencies and throughputs were recorded.
    assert summary.ingest_latency.count > 0
    assert summary.call_e2e_latency.count == 27
    assert summary.queue_drain_latency.count == 27
    assert summary.event_submit_to_eval_latency.count > 0
    assert summary.evaluated_event_count > 0
    assert summary.dead_letter_event_count == 0
    assert summary.evaluated_event_throughput_eps > 0.0

    # Verify persisted summary.json and raw_samples.jsonl integrity (LF endings).
    summary_bytes = (out_dir / "summary.json").read_bytes()
    raw_bytes = (out_dir / "raw_samples.jsonl").read_bytes()
    assert b"\r\n" not in summary_bytes
    assert b"\r\n" not in raw_bytes
    parsed_summary = json.loads(summary_bytes.decode("utf-8"))
    assert parsed_summary["run_id"] == "bm-smoke-int"
    raw_lines = [json.loads(line) for line in raw_bytes.decode("utf-8").splitlines() if line]
    scenario_rows = [row for row in raw_lines if row["kind"] == "scenario"]
    assert len(scenario_rows) == 28


def test_fault_harness_executes_retry_recovery_and_dead_letter(
    db_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CANON-OP-RETRY-DLQ via FaultInjectingPolicyCoordinator + real M2.2 AuditWorker."""
    monkeypatch.setenv("VOICEGUARD_VOICE_GATEWAY_TOKEN", "test-bm-fault-vg-token")
    settings = Settings(
        env="test",
        database_url=db_url,
        audit_mode="async",
        fail_closed=True,
        retry_base_delay_seconds=0.1,
        retry_max_delay_seconds=0.2,
        retry_jitter_ratio=0.0,
        max_event_retries=3,
        worker_poll_interval_seconds=0.02,
        worker_heartbeat_stale_seconds=30,
        voice_gateway_token="test-bm-fault-vg-token",
    )
    app = create_app(settings=settings, init_schema=False, seed_default_policy=True)
    fault_coordinator = FaultInjectingPolicyCoordinator(delegate=app.state.policy_coordinator)

    # Write a 1-scenario dataset containing only CANON-OP-RETRY-DLQ.
    retry_scenario = next(
        sc
        for sc in build_mandatory_canonical_scenarios()
        if sc.canonical_template_id == "CANON-OP-RETRY-DLQ"
    )
    base_profile = get_profile("quick_smoke")
    manifest, _ = build_dataset(base_profile, seed=42)
    single_manifest = manifest.model_copy(
        update={
            "profile_name": "fault_harness_single",
            "traffic_pattern": TrafficPattern.STEADY,
            "scenario_count": 1,
            "total_events": len(retry_scenario.events),
        }
    )
    dataset_dir = tmp_path / "fault_dataset"
    from voiceguard.workload.dataset import serialize_scenarios_jsonl

    sha256_hex = hashlib.sha256(serialize_scenarios_jsonl([retry_scenario])).hexdigest()
    single_manifest = single_manifest.model_copy(update={"scenarios_sha256": sha256_hex})
    write_dataset(dataset_dir, single_manifest, [retry_scenario])

    out_dir = tmp_path / "fault_out"

    async def _execute():
        async with app.router.lifespan_context(app):
            worker, thread = _start_background_worker(
                settings=settings,
                session_factory=app.state.session_factory,
                policy_coordinator=fault_coordinator,
                worker_id="bm-fault-worker-1",
            )
            try:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport,
                    base_url="http://testserver",
                ) as client:
                    cfg = BenchmarkConfig(
                        base_url="http://testserver",
                        profile_name=None,
                        dataset_dir=str(dataset_dir),
                        pacing_mode="unpaced",
                        max_concurrency=2,
                        poll_interval_ms=30,
                        drain_timeout_seconds=15.0,
                        wait_ready_seconds=5.0,
                        output_dir=str(out_dir),
                        run_id="bm-fault-int",
                        fault_harness_active=True,
                    )
                    runner = BenchmarkRunner(
                        cfg,
                        client=client,
                        fault_coordinator=fault_coordinator,
                    )
                    return await runner.run()
            finally:
                worker.request_stop()
                thread.join(timeout=5.0)

    summary, _ = asyncio.run(_execute())
    assert summary.fault_harness_active is True
    assert summary.scoring.attempted_scenarios == 1
    assert summary.scoring.completed_scenarios == 1
    assert summary.scoring.skipped_scenarios == 0
    assert summary.scoring.accuracy == 1.0
    assert summary.scoring.operational_invariants_failed == 0

    # Throughput separation: 1 EVALUATED event + 1 DEAD_LETTER event = 2 terminal events.
    assert summary.evaluated_event_count == 1
    assert summary.dead_letter_event_count == 1
    assert summary.terminal_event_count == 2
    assert summary.run_event_status_counts[ProcessingStatus.EVALUATED.value] == 1
    assert summary.run_event_status_counts[ProcessingStatus.DEAD_LETTER.value] == 1
    assert summary.terminal_event_throughput_eps > summary.evaluated_event_throughput_eps

    # Confirm both transient and permanent faults were actually injected in-process.
    assert fault_coordinator.injected_events == [
        ("bm-fault-int-canon-020-op-retry-and-dlq", 0, "transient"),
        ("bm-fault-int-canon-020-op-retry-and-dlq", 1, "permanent"),
    ]
    raw_lines = [
        json.loads(line)
        for line in (out_dir / "raw_samples.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    scenario_row = next(row for row in raw_lines if row["kind"] == "scenario")
    assert scenario_row["actual_decision"] == Decision.DENY.value
    assert scenario_row["retries_observed"] >= 1


def test_non_blocking_reconcile_does_not_stall_unrelated_scenarios() -> None:
    """Prove non-gap scenarios finish polling while a gap scenario waits on reconcile_wait_seconds.

    This test fails immediately if a blocking `await asyncio.sleep(reconcile_wait_seconds)`
    is reintroduced inside `_drain_scenarios()`.
    """
    mandatory = build_mandatory_canonical_scenarios()
    gap_scenario = next(
        sc for sc in mandatory if sc.canonical_template_id == "CANON-OP-GAP-001"
    )
    fast_scenario = next(
        sc
        for sc in mandatory
        if sc.expected_final_decision == Decision.ALLOW and not sc.requires_live_runtime
    )

    reconcile_wait_sec = 0.8
    cfg = BenchmarkConfig(
        run_id="bm-nonblock",
        poll_interval_ms=20,
        drain_timeout_seconds=5.0,
        reconcile_wait_seconds=reconcile_wait_sec,
    )
    runner = BenchmarkRunner(cfg)
    now_utc = datetime.now(UTC)

    gap_state = _ScenarioRunState(
        scenario=gap_scenario,
        external_call_id="bm-nonblock-gap",
        delivered_sequences=[0, 2],
        first_submit_perf=time.perf_counter(),
        last_submit_perf=time.perf_counter(),
    )
    fast_state = _ScenarioRunState(
        scenario=fast_scenario,
        external_call_id="bm-nonblock-fast",
        delivered_sequences=[ev.sequence_number for ev in fast_scenario.events],
        first_submit_perf=time.perf_counter(),
        last_submit_perf=time.perf_counter(),
    )

    poll_count_fast = 0
    reconcile_called_at: list[float] = []

    async def _fake_fetch_audit(_client, external_call_id: str) -> CallAuditResponse:
        nonlocal poll_count_fast
        if external_call_id == "bm-nonblock-gap":
            return CallAuditResponse(
                call_session_id=uuid.uuid4(),
                external_call_id=external_call_id,
                agent_id=gap_scenario.agent_id,
                highest_decision=Decision.REVIEW,
                status="ACTIVE",
                events=[
                    CallEventSummary(
                        id=uuid.uuid4(),
                        sequence_number=0,
                        event_type=EventType.USER_UTTERANCE,
                        actor="user",
                        occurred_at=now_utc,
                        processing_status=ProcessingStatus.EVALUATED,
                        event_decision=Decision.ALLOW,
                        retry_count=0,
                        last_error=None,
                    ),
                    CallEventSummary(
                        id=uuid.uuid4(),
                        sequence_number=2,
                        event_type=EventType.USER_UTTERANCE,
                        actor="user",
                        occurred_at=now_utc,
                        processing_status=ProcessingStatus.PENDING,
                        event_decision=None,
                        retry_count=0,
                        last_error=None,
                    ),
                ],
                findings=[],
            )

        poll_count_fast += 1
        # Fast scenario becomes EVALUATED on its 2nd poll (~20ms after drain starts).
        status = (
            ProcessingStatus.EVALUATED if poll_count_fast >= 2 else ProcessingStatus.PENDING
        )
        return CallAuditResponse(
            call_session_id=uuid.uuid4(),
            external_call_id=external_call_id,
            agent_id=fast_scenario.agent_id,
            highest_decision=Decision.ALLOW,
            status="ENDED",
            events=[
                CallEventSummary(
                    id=uuid.uuid4(),
                    sequence_number=ev.sequence_number,
                    event_type=ev.event_type,
                    actor=ev.actor,
                    occurred_at=now_utc,
                    processing_status=status,
                    event_decision=Decision.ALLOW if status == ProcessingStatus.EVALUATED else None,
                    retry_count=0,
                    last_error=None,
                )
                for ev in fast_scenario.events
            ],
            findings=[],
        )

    async def _fake_reconcile(*, client, state, run_start_perf, request_samples) -> None:
        state.reconcile_attempted = True
        state.reconcile_status = "RECONCILED"
        reconcile_called_at.append(time.perf_counter())

    runner._fetch_audit = _fake_fetch_audit  # type: ignore[method-assign]
    runner._trigger_reconcile = _fake_reconcile  # type: ignore[method-assign]

    # Put gap_scenario FIRST in active_states so a blocking sleep would stall fast_scenario.
    active_states = {
        gap_scenario.scenario_id: gap_state,
        fast_scenario.scenario_id: fast_state,
    }
    drain_start = time.perf_counter()

    async def _run_drain() -> None:
        transport = httpx.MockTransport(lambda _req: httpx.Response(404))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await runner._drain_scenarios(
                client=client,
                active_states=active_states,
                run_start_perf=drain_start,
                request_samples=[],
                initial_peak_queue_depth=0,
            )

    asyncio.run(_run_drain())

    assert fast_state.terminal_perf is not None
    assert gap_state.terminal_perf is not None
    assert len(reconcile_called_at) == 1

    fast_elapsed = fast_state.terminal_perf - drain_start
    gap_elapsed = reconcile_called_at[0] - drain_start
    # Fast scenario MUST complete well before reconcile_wait_seconds (proves non-blocking).
    assert fast_elapsed < reconcile_wait_sec * 0.5
    # Gap scenario MUST wait at least reconcile_wait_seconds before calling /reconcile.
    assert gap_elapsed >= reconcile_wait_sec * 0.95


def test_verify_run_invariants_against_postgresql_17(pg_test_url: str | None) -> None:
    """Validate PostgreSQL-specific SQL (`starts_with`, `generate_series`, `IS DISTINCT FROM`).

    Uses a rolled-back transaction against `VOICEGUARD_TEST_PG_URL` so zero rows are persisted.
    """
    if pg_test_url is None:
        pytest.skip("VOICEGUARD_TEST_PG_URL not configured")

    engine = create_engine(pg_test_url)
    session_factory = sessionmaker(bind=engine)
    now = datetime.now(UTC)
    run_clean = f"bm_pg_clean%{uuid.uuid4().hex[:6]}"
    run_bad = f"bmXpgXbad{uuid.uuid4().hex[:6]}"

    try:
        with session_factory() as session:
            policy = PolicyVersion(
                policy_name=f"vg-pg-inv-{uuid.uuid4().hex[:8]}",
                version="v1.0.0",
                is_active=True,
                is_critical=True,
                config_json={},
                config_sha256="a" * 64,
            )
            session.add(policy)
            session.flush()

            # Clean async run: seq 0 EVALUATED (2 SUCCEEDED + 1 FAILED retry), seq 2 PENDING (gap).
            cs1 = CallSession(
                external_call_id=f"{run_clean}-gap",
                agent_id="agent-pg",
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
                payload_json={"text": "hello"},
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
            )
            session.add_all([ev0, ev2])
            session.flush()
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
                        latency_ms=1.5,
                        error_message="transient",
                    ),
                    AuditRun(
                        call_session_id=cs1.id,
                        call_event_id=ev0.id,
                        policy_version_id=policy.id,
                        final_decision=Decision.ALLOW.value,
                        status="SUCCEEDED",
                        latency_ms=1.2,
                    ),
                    AuditRun(
                        call_session_id=cs1.id,
                        call_event_id=ev2.id,
                        policy_version_id=policy.id,
                        final_decision=Decision.REVIEW.value,
                        status="SUCCEEDED",
                        latency_ms=0.9,
                    ),
                ]
            )

            # Broken run: violates INV-1, INV-4 (gap skip), INV-5 (DENY downgrade), INV-6 (lease).
            cs2 = CallSession(
                external_call_id=f"{run_bad}-bad",
                agent_id="agent-pg",
                highest_decision=Decision.ALLOW.value,
                status="ACTIVE",
                started_at=now,
            )
            session.add(cs2)
            session.flush()
            ev_bad = CallEvent(
                call_session_id=cs2.id,
                external_call_id=cs2.external_call_id,
                idempotency_key="k2",
                sequence_number=2,
                event_type=EventType.USER_UTTERANCE.value,
                actor="user",
                payload_json={"text": "bad"},
                payload_sha256="3" * 64,
                occurred_at=now,
                processing_status=ProcessingStatus.EVALUATED.value,
                event_decision=Decision.DENY.value,
                claimed_by="leaked-worker",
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
            session.flush()

            res_clean = verify_run_invariants(session, run_clean, audit_mode="async")
            assert res_clean["dialect"] == "postgresql"
            assert res_clean["all_passed"] is True, f"Expected clean PG run to pass: {res_clean}"

            res_bad = verify_run_invariants(session, run_bad, audit_mode="async")
            assert res_bad["dialect"] == "postgresql"
            assert res_bad["all_passed"] is False
            assert res_bad["checks"]["inv_1_successful_evaluation_ledger"]["passed"] is False
            assert res_bad["checks"]["inv_4_contiguous_prefix_ordering"]["passed"] is False
            assert res_bad["checks"]["inv_5_deny_monotonicity"]["passed"] is False
            assert res_bad["checks"]["inv_6_post_drain_cleanliness_snapshot"]["passed"] is False

            # Roll back everything so zero test rows persist in PostgreSQL.
            session.rollback()
    finally:
        engine.dispose()
