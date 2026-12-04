# VoiceGuard M3.3 — Performance Analysis & Capacity Validation Report

> **STATUS: PENDING FORMAL EXPERIMENT EXECUTION**
> This report defines the approved M3.3 experimental methodology, workload specifications, connection-budget model, and read-only invariant verification checks. **No formal E0–E6 capacity experiments have been executed yet, and no capacity claims are made in this document until empirical runs are authorized and recorded.**

---

## 1. Executive Summary & Capacity Verdict

- **Capacity Verdict:** `PENDING — formal E0–E6 experiments not yet executed.`
- **Scope Distinction:**
  - Modelled assumptions (e.g., 100,000 calls/day = `1.1574 calls/sec`, 12.0 events/call = `13.89 events/sec` implied average load) are strictly separated from empirical measurements.
  - Prior M3.2 SQLite integration tests verify functional harness behavior only and provide **zero** evidence of PostgreSQL or 100k-call/day capacity.

---

## 2. Test Environment & Hardware/Container Specification

| Layer | Parameter | Measured Value |
| --- | --- | --- |
| **Client Host (Windows)** | CPU model / logical cores / RAM / OS / Python / `httpx` | `PENDING` |
| **Container Runtime** | Docker Engine / Docker Compose / VM allocated CPUs & RAM | `PENDING` |
| **PostgreSQL 17** | `version()`, `max_connections`, `superuser_reserved_connections`, `reserved_connections`, `shared_buffers`, `work_mem`, `max_wal_size`, `synchronous_commit` | `PENDING` |
| **Service Topology** | API uvicorn workers, `db_pool_size`/`overflow` (`20`/`20`), `worker_db_pool_size`/`overflow` (`3`/`2`), `audit_mode=async`, `gap_timeout_seconds=30` | `PENDING` |

### Documented Environmental Limitations
- **Single-host co-location:** Benchmark client, Docker Desktop VM, PostgreSQL, API, and workers share one Windows host; results represent a single-host empirical bound rather than multi-node production capacity.
- **Observer overhead:** Telemetry is collected via `scripts/collect_m3_3_telemetry.ps1` using a single persistent read-only `psql` session (`application_name = 'voiceguard_telemetry'`) and dynamic Compose container discovery (`docker compose ps -q`). Actual sample intervals (`actual_interval_ms`), delayed ticks, `pg_query_ms`, and `docker_stats_ms` are recorded on every sample.

---

## 3. Workload Modes & Datasets

### Mode Definitions
1. **Mode A — Event-Batch Stress (`event_time_scale = 0.0`):** Calls arrive at target `calls/sec` (or unpaced); all events within a call are submitted back-to-back. Target call arrival rate, implied average event load (`calls/sec × events/call`), and observed event-submission throughput are reported separately.
2. **Mode B — Accelerated Event-Paced Replay (`pacing_mode = "paced"`, `event_time_scale = 0.1`):** Compresses 12-event logical call spans (`0..168,000 ms`) by `0.1×` to `16.8s` submission duration while preserving original `occurred_at` timestamps (`<= now_utc`) and contiguous `0..11` sequence numbering. This is **accelerated event-paced replay**, not real-time 180-second traffic; call arrival rate, logical event-time spacing, and observed event-submission throughput are reported separately.

### Datasets
- **M3.1 Profiles (`quick_smoke`, `baseline_steady`, `adversarial_stress`):** Unmodified M3.1 workloads averaging ~4–6 events/call.
- **M3.3 Deterministic 12-Event Workload (`src/voiceguard/benchmark/workloads.py`):** Exactly `12.0` events/call across 5 independently authored templates:
  - `TWELVE-NORMAL-01` (70%): `ALLOW`, `[]`
  - `TWELVE-VIOLATION-PAN-01` (10%): `DENY`, `[("DET-PII-001", "DENY", seq=10, critical=True)]`
  - `TWELVE-CTX-UNVERIFIED-01` (12%): `DENY`, `[("CTX-SEQ-001", "DENY", seq=8, critical=False)]`
  - `TWELVE-ADV-INJECTION-01` (4%): `DENY`, `[("DET-INJ-001", "DENY", seq=8, critical=True)]`
  - `TWELVE-ADV-ESCALATION-01` (4%): `REVIEW`, `[("DET-TOOL-003", "REVIEW", seq=8, critical=False)]`

---

## 4. Experiment Matrix & Results (E0–E6)

| ID | Experiment | Mode & Dataset | Calls / Events | Target Call Rate / Implied Avg Event Load | `max_concurrency` | Workers (`N`) | Reps | Status / Results |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **E0a** | Quick-Smoke (Repeatability) | Mode A (`unpaced`), M3.1 `quick_smoke` | 28 (27 runnable) / ~124 ev | Unpaced | 8 | 3 | 3 | `PENDING` |
| **E0b-warm** | Quick-Smoke (Warm-Stack) | Mode A (`unpaced`), M3.1 `quick_smoke` | 28 / ~124 ev | Unpaced | 8 | 3 | 1 | `PENDING` |
| **E0b-cold** | Quick-Smoke (Cold-Stack) | Mode A (`unpaced`), M3.1 `quick_smoke` | 28 / ~124 ev | Unpaced | 8 | 3 | 1 | `PENDING` |
| **E1a** | Baseline Steady (M3.1) | Mode A (`paced`, `0.0`), M3.1 `baseline_steady` | 100 (99 runnable) / ~500 ev | `1.1574/s` / ~`5.8 ev/s` | 16 | 3 | 3 | `PENDING` |
| **E1b** | Baseline Steady (12-Event) | Mode B (`paced`, `0.1`), `m3_3_twelve_event` | 100 / 1,200 ev | `1.1574/s` / `13.89 ev/s` | 48 | 3 | 3 | `PENDING` |
| **E2a** | Sustained Peak (3.5×, Batch) | Mode A (`paced`, `0.0`), `m3_3_twelve_event` | 250 / 3,000 ev | `4.0509/s` / `48.61 ev/s` | 64 | 3 | 3 | `PENDING` |
| **E2b** | Sustained Peak (3.5×, Paced) | Mode B (`paced`, `0.1`), `m3_3_twelve_event` | 250 / 3,000 ev | `4.0509/s` / `48.61 ev/s` | 128 | 3 | 3 | `PENDING` |
| **E3** | Short Burst (10×, ~30s) | Mode A (`paced`, `0.0`), `m3_3_twelve_event` | 350 / 4,200 ev | `11.5741/s` / `138.89 ev/s` | 64 | 3 | 3 | `PENDING` |
| **E4** | Adversarial & Delivery Stress | Mode A (`paced`, `0.0`), M3.1 `adversarial_stress` | 120 (119 runnable) / ~600 ev | `4.0509/s` / ~`20.3 ev/s` | 32 | 3 | 3 | `PENDING` |
| **E5a** | Worker Scaling (Unpaced) | Mode A (`unpaced`), `m3_3_twelve_event` | 250 / 3,000 ev | Unpaced saturation | 64 | 1, 2, 3 [, 4, 6, 8] | 3 / `N` | `PENDING` |
| **E5b** | Worker Scaling (Paced Peak) | Mode B (`paced`, `0.1`), `m3_3_twelve_event` | 250 / 3,000 ev | `4.0509/s` / `48.61 ev/s` | 128 | 1, 2, 3 [, 4, 6, 8] | 3 / `N` | `PENDING` |
| **E6** | Short-Duration Soak (5/10m) | Mode B (`paced`, `0.1`), `m3_3_twelve_event` | Steady 5m: `347` (`4,164` ev); 10m: `694` (`8,328` ev)<br>Peak 5m: `1,215` (`14,580` ev); 10m: `2,431` (`29,172` ev) | `1.1574/s` or `4.0509/s` | 48 / 128 | Best `N` | 1 | `PENDING` |

### E6 Call-Arrival Window vs. Tail & Drain Accounting
For E6, the 5-minute or 10-minute interval defines the **call-arrival window** only. Final-call event-submission tail (up to `16.8s` at `0.1×` scale) and subsequent worker queue drain are measured and reported separately alongside achieved arrival rate and total duration. A 5–10-minute soak provides **short-duration stability evidence only** and does not prove 24-hour production reliability.

---

## 5. Worker Scaling & PostgreSQL 17 Connection Budget

Theoretical maximum application pool allocation is $C(N) = 40 + 5N$ (API `20 + 20` plus $N$ workers × `3 + 2`). This is a theoretical pool ceiling, not a guarantee of available database connections. Live usable headroom is calculated from observed PostgreSQL 17 settings via `calculate_pg_connection_headroom()`:

$$\text{Usable Connections} = \text{max\_connections} - \text{superuser\_reserved\_connections} - \text{reserved\_connections} - \text{telemetry\_connections} - \text{existing\_non\_benchmark\_connections}$$

`N = 8` replicas ($C(8) = 80$) is the **planned operational exploration ceiling** under default `max_connections = 100`.

- **Measured E5a / E5b Scaling Results:** `PENDING`

---

## 6. Latency, Throughput & Resource Telemetry Tables

- **P50 / P95 / P99 Latency & Throughput Breakdown (Per-Repetition & Pooled):** `PENDING`
- **Container CPU / Memory & PostgreSQL Lock/Connection Telemetry:** `PENDING`

---

## 7. Safety Quality & Read-Only Database Invariant Verification

Every experiment runs `verify_run_invariants(session, run_id, audit_mode="async")` using parameter-bound `starts_with(external_call_id, :run_prefix)` SQL queries (zero string interpolation):

- **INV-1a:** Zero `CRITICAL_POLICY_UNAVAILABLE` fail-closed runs during normal benchmarks.
- **INV-1:** Exact `async`-mode `audit_runs` ledger verification (`= 2` `SUCCEEDED` runs per `EVALUATED` event: 1 ingestion deterministic pre-check + 1 worker contextual completion; `<= 1` for non-`EVALUATED`; `FAILED` retry runs excluded).
- **INV-2 (post-run snapshot; in-flight enforced by `uq_call_events_one_processing_per_session`):** Zero call sessions with `> 1` `PROCESSING` event.
- **INV-3 (continuously enforced by `uq_audit_findings_event_policy_rule`):** Zero duplicate findings per `(call_event_id, policy_version_id, rule_id)`.
- **INV-4:** Contiguous-prefix ordering via `generate_series(0, sequence_number - 1)` preserving intentional-gap semantics.
- **INV-5:** `DENY` monotonicity using `highest_decision IS DISTINCT FROM 'DENY'`.
- **INV-6 (post-run snapshot):** Zero stuck `PROCESSING` rows or leaked worker leases post-drain.

- **Measured Invariant & Classification Quality Results:** `PENDING`

---

## 8. Bottleneck Diagnosis & Evidence-Based Recommendations

- `PENDING — populated only after empirical E0–E6 telemetry and latency measurements are collected.`

---

## 9. Quick-Smoke 180-Second Competition Gate Assessment

- **E0b-warm (warm-stack) wall time:** `PENDING`
- **E0b-cold (cold-stack: `docker compose up -d --scale worker=3` -> `/ready` -> `quick_smoke` -> `summary.json`) wall time:** `PENDING`
- **M5 Boundary:** E0b-cold is a cold-stack measurement, not proof of the final one-command competition workflow; the M5 turnkey wrapper must later be measured from the same documented cold-stack initial state.
