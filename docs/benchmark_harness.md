# VoiceGuard M3.2 — Load Generator & Benchmark Harness

This document describes the M3.2 Load Generator & Benchmark Harness (`voiceguard.benchmark`), which executes M3.1 ground-truth workloads against VoiceGuard's real HTTP APIs, measures ingestion and async worker-draining performance, and scores safety classification quality and operational invariants.

> **Scope note:** M3.2 provides the benchmark harness, measurement definitions, and in-process fault harness only. It does **not** run formal M3.3 capacity experiments, claim 100,000-call/day capacity compliance, or tune production settings.

---

## 1. Architecture & Package Layout

| Module | Responsibility |
| --- | --- |
| `src/voiceguard/benchmark/models.py` | Pydantic v2 schemas for `BenchmarkConfig`, `RequestSample`, `ScenarioOutcome`, `LatencySummary`, `ScoringReport`, `SystemMetricsSnapshot`, and `BenchmarkSummary`. |
| `src/voiceguard/benchmark/scoring.py` | Exact nearest-rank latency percentiles, 3-class confusion matrix (`ALLOW`/`REVIEW`/`DENY` + `UNRESOLVED`), macro-F1, `critical_deny_to_allow_misses`, binary safety metrics, and per-rule multiset precision/recall. |
| `src/voiceguard/benchmark/fault_harness.py` | Thread-safe in-process `FaultInjectingPolicyCoordinator` wrapping `FailClosedPolicyCoordinator` for controlled retry/dead-letter tests without adding production HTTP fault endpoints. |
| `src/voiceguard/benchmark/runner.py` | Async `httpx` load generator, readiness gate (`GET /ready`), monotonic delivery scheduler, `/audit` drain poller, per-run attribution, and artifact writer (`summary.json`, `raw_samples.jsonl`). |
| `src/voiceguard/benchmark/main.py` & `__main__.py` | CLI entry point (`python -m voiceguard.benchmark`). |

Zero new dependencies are introduced: the harness uses Python 3.12 `asyncio` and the already-pinned `httpx==0.28.1`.

---

## 2. Latency Definitions

All four latency series are collected and reported separately in milliseconds (`min`, `p50`, `p95`, `p99`, `max`):

1. **API Ingestion Latency (`ingest_latency`)**
   Measured per `POST /api/v1/events` HTTP request from request dispatch to HTTP response receipt (`RequestSample.latency_ms`).
2. **Call End-to-End Latency (`call_e2e_latency`)**
   Measured per completed scenario from the monotonic timestamp of its **first** primary event submission to the monotonic timestamp when all required events reach terminal status (and any required gap reconciliation finishes).
3. **Queue-Drain Latency (`queue_drain_latency`)**
   Measured per completed scenario from the monotonic timestamp of its **last** primary event submission to the monotonic timestamp when all required events reach terminal status. Queue-drain latency is never labelled as full end-to-end latency.
4. **Per-Event Submission-to-Evaluation Latency (`event_submit_to_eval_latency`)**
   Measured per delivered event from its primary `POST /api/v1/events` submission timestamp to the first `/audit` poll observation showing `EVALUATED` or `DEAD_LETTER`. Because observation occurs on `/audit` polling cycles, this metric has an upper-bound polling quantization error of `+poll_interval_ms` (recorded in `summary.json`).

---

## 3. Throughput Definitions & Terminal States

Throughput metrics are strictly separated so HTTP request rate, successful policy evaluation, and dead-lettered failures are never conflated:

- **`request_throughput_rps`**: `total_http_requests / ingestion_duration_sec` (includes primary submissions, duplicate replays, conflict probes, and reconcile calls).
- **`evaluated_event_throughput_eps`**: `evaluated_event_count / total_run_duration_sec` — counts strictly `ProcessingStatus.EVALUATED` events belonging to this run.
- **`terminal_event_throughput_eps`**: `(evaluated_event_count + dead_letter_event_count) / total_run_duration_sec` — counts both `EVALUATED` and `DEAD_LETTER` terminal events belonging to this run.

During async draining:
- `EVALUATED` and `DEAD_LETTER` are terminal states.
- `PENDING`, `PROCESSING`, and `FAILED` (awaiting scheduled retry) are **non-terminal**.
- Events intentionally blocked behind an omitted sequence (`omit_from_delivery=True` with `expected_event_statuses[seq] == PENDING`) are recognized as gap-blocked so the harness triggers `POST /api/v1/calls/{external_call_id}/reconcile` without spinning until `drain_timeout_seconds`.

---

## 4. Per-Run Attribution vs. System Context

Existing `GET /api/v1/metrics` counters are process/database-wide aggregates and may include historical or concurrent traffic. Therefore:

- Every benchmark run generates a unique `run_id` (`bm-YYYYMMDDHHMMSS-<hex>`) and namespaces all calls as `external_call_id = f"{run_id}-{scenario_id}"`.
- All authoritative per-run counts (`evaluated_event_count`, `dead_letter_event_count`, `run_event_status_counts`, `http_status_counts`, `expected_http_conflict_count`, `unexpected_error_count`, `network_error_count`, and `scoring`) are computed **exclusively** from the run's own `RequestSample` and `GET /api/v1/calls/{external_call_id}/audit` records.
- `system_context_start`, `system_context_end`, and `peak_queue_depth` are captured from `GET /ready` and `GET /api/v1/metrics` as supplementary environment context only.
- `SystemMetricsSnapshot.policy_eval_latency_ms_*` maps directly from `AuditRun.latency_ms` (policy evaluation duration), **not** database query latency or call end-to-end latency.
- **Formal M3.3 requirement:** Formal M3.3 capacity runs should execute against a dedicated, isolated PostgreSQL database (no unrelated background traffic) so aggregate queue depth and worker saturation metrics cleanly reflect the benchmark workload.

---

## 5. Delivery Scheduling & Simulation

The runner separates four distinct timing concepts:

1. **Call arrival delay**: `0.0` in `unpaced` mode; deterministic seeded exponential inter-arrival (`rng.expovariate(profile.calls_per_sec)`) in `paced` mode.
2. **Event `occurred_at`**: produced by M3.1 `materialize_scenario_requests(scenario, run_id=run_id)` and never mutated by the scheduler.
3. **Delivery ordering (`delivery_rank`)**: deliverable events are ordered by `(delivery.delivery_rank ?? sequence_number, sequence_number)`.
4. **Monotonic submission offset**: in `paced` mode with `event_time_scale > 0`, offsets are made monotonically non-decreasing in `delivery_rank` order without altering `occurred_at` or `sequence_number`.

Supported delivery behaviors:
- **Duplicate replays**: exact JSON payload re-sent `duplicate_replays` times; verifies HTTP `200` and `idempotent_replay=True`.
- **Idempotency conflict probes**: mutates an existing valid payload field (e.g., appending `[idempotency-conflict-probe]` to utterance `text` or adding `_conflict_probe=True` to tool `arguments`) so the request passes schema validation and exercises HTTP `409 Conflict` (never `422 Unprocessable Entity`).
- **Out-of-order delivery**: submits higher sequences before lower sequences per `delivery_rank` and waits for contiguous worker evaluation.
- **Intentional gaps & reconciliation**: omits `omit_from_delivery=True` events and invokes `POST /api/v1/calls/{external_call_id}/reconcile` (after optional `--reconcile-wait-seconds`). If `gap_timeout_seconds` has not elapsed, `/reconcile` returns `NOT_EXPIRED`; the runner records `reconcile_status="NOT_EXPIRED"` truthfully and reports an invariant failure rather than fabricating a pass.

---

## 6. Fault Injection Boundary

VoiceGuard intentionally exposes **no** production HTTP fault-injection endpoint.

- When running against a black-box live server (`fault_harness_active=False`), scenarios containing `WorkloadEventSpec.fault` specs (e.g., `canon-020-op-retry-and-dlq`) are **not** sent to the server. They are recorded as `status="SKIPPED_FAULT_HARNESS"`, excluded from `attempted_scenarios`, and listed explicitly in `scoring.skipped_fault_harness_scenarios`.
- In controlled in-process harnesses and integration tests, `FaultInjectingPolicyCoordinator` wraps `FailClosedPolicyCoordinator` and is injected into `AuditCoordinator` and `AuditWorker` via their existing constructors.

---

## 7. Scoring & Known API Limitations

- **Explicit denominator**: `scoring.scored_denominator == scoring.attempted_scenarios` (all non-skipped scenarios). `TIMED_OUT` and `ERROR` scenarios are never silently dropped and never counted as passing: they are placed in the `UNRESOLVED` predicted column of the confusion matrix and count against recall, accuracy, binary safety, and operational invariants.
- **Per-rule multiset comparison (`FindingOut` limitation)**: `GET /api/v1/calls/{external_call_id}/audit` returns `FindingOut` items containing `(rule_id, decision, severity, explanation, evidence, is_critical, policy_version, created_at)` without an event `sequence_number` field. Accordingly, `scoring.per_rule_multiset` compares the per-scenario multiset of `(rule_id, decision)` pairs against `scenario.expected_findings`. Per-event sequence-level finding verification remains covered by M3.1's offline ground-truth validation suite.
- **Critical safety metric**: `critical_deny_to_allow_misses` counts scenarios where `expected_decision == DENY` and `actual_decision == ALLOW`.

---

## 8. CLI Usage & Output Artifacts

```bash
# Quick smoke run against a running local stack (unpaced)
python -m voiceguard.benchmark --base-url http://127.0.0.1:8000 --profile quick_smoke

# Paced run using a pre-generated M3.1 dataset directory
python -m voiceguard.benchmark \
  --base-url http://127.0.0.1:8000 \
  --dataset-dir /path/to/m3_1_dataset \
  --pacing-mode paced \
  --max-concurrency 16 \
  --poll-interval-ms 100 \
  --drain-timeout-seconds 60 \
  --output-dir /tmp/voiceguard-run-01
```

By default, artifacts are written outside the git repository under `<system_temp>/voiceguard-benchmarks/<run_id>/`:
- `summary.json` — machine-readable `BenchmarkSummary` with full reproducibility metadata (`dataset_version`, `scenarios_sha256`, `policy_ruleset_version`, `policy_config_sha256`, `policy_source_sha256`, `profile_name`, `pacing_mode`, `seed`, `max_concurrency`, `poll_interval_ms`, environment metadata, latencies, throughputs, and `scoring`).
- `raw_samples.jsonl` — canonical LF-terminated JSONL containing every `RequestSample` (`kind="request"`) and `ScenarioOutcome` (`kind="scenario"`).

### M5 Readiness & Demo Integration
`wait_for_api_ready()` verifies `GET /ready` (`status="ready"`, `database_ready=True`, `critical_policy_ready=True`, and `worker_ready=True` in async mode) before dispatching load. Note the distinction between the two M5-era workflows:

- **M3.2 benchmark-harness diagnostic:** `python -m voiceguard.benchmark --profile quick_smoke` measures HTTP/async-drain throughput and scores against M3.1 ground-truth workloads.
- **M5.1 isolated evaluator demonstration:** `docker compose -f compose.evaluator.yaml up --build -d --wait` (which runs `python -m voiceguard.demo_seed`) seeds a small, idempotent synthetic `ALLOW`/`REVIEW`/`DENY` dataset for UI inspection.

The evaluator seeding workflow is separate from formal benchmark execution, and the two paths should not be treated as interchangeable acceptance workflows.
