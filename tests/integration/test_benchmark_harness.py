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
from pathlib import Path

import httpx

from voiceguard.benchmark.fault_harness import FaultInjectingPolicyCoordinator
from voiceguard.benchmark.models import BenchmarkConfig
from voiceguard.benchmark.runner import BenchmarkRunner
from voiceguard.config import Settings
from voiceguard.domain import Decision, ProcessingStatus
from voiceguard.main import create_app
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
) -> None:
    """Run M3.1 quick_smoke through BenchmarkRunner + ASGI app + real async AuditWorker."""
    settings = Settings(
        env="test",
        database_url=db_url,
        audit_mode="async",
        fail_closed=True,
        gap_timeout_seconds=1,
        worker_poll_interval_seconds=0.05,
        worker_heartbeat_stale_seconds=30,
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
) -> None:
    """Verify CANON-OP-RETRY-DLQ via FaultInjectingPolicyCoordinator + real M2.2 AuditWorker."""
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
