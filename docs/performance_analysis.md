# VoiceGuard M3.3 / M5.2 — Performance Analysis & Capacity Validation Report

**Status:** **COMPLETE — EMPIRICAL E0–E6 RESULTS AUDITED (M5.2 EVIDENCE CHECKPOINT)**
**Original M3.3 Benchmark Execution:** `VoiceGuard` / `m3/m3-3-performance-analysis` (commit `c859c82`)
**M5.2 Documentation & Evidence Review:** `VoiceGuard` / `m5/m5-2-performance-analysis` (review baseline `25822b7`)
**Artifact Root:** `%TEMP%\voiceguard-benchmarks\` (`C:\Users\jayan\AppData\Local\Temp\voiceguard-benchmarks\`)

> **Provenance note:** M5.2 audits and extends the original M3.3 empirical performance report without altering historical M3.3 benchmark runs or claiming that those benchmark executions occurred on the M5.2 branch.

---

## 1. Executive Summary & Honest Capacity Verdict

### Capacity Verdict (Single-Host Empirical Bound)
- **Baseline Steady (1× = `1.1574 calls/sec`, 12 events/call = `13.89 ev/s` implied load):** **PROVEN on single-host testbed** across both M3.1 `baseline_steady` (**E1a**, mean `1.2100 calls/s`) and deterministic 12-event Mode B accelerated replay (**E1b**, mean `1.2001 calls/s`, pooled HTTP ingest `P95 = 70.91 ms`, `0` critical misses, `21/21` SQL invariants passed).
- **Sustained Peak (3.5× = `4.0509 calls/sec`, 12 events/call = `48.61 ev/s` implied load):** **PROVEN on single-host testbed** in both Mode A batch (**E2a**, mean `4.1474 calls/s`, `48.056 ev/s` evaluated, pooled ingest `P95 = 125.65 ms`) and Mode B accelerated replay (**E2b**, mean `4.1466 calls/s`, `37.545 ev/s` evaluated, pooled ingest `P95 = 213.55 ms`), with `100%` classification accuracy and `42/42` SQL invariants passed.
- **Short Burst (10× target = `11.5741 calls/sec`, `138.89 ev/s` implied load):** **10× BURST TARGET NOT ACHIEVED.** Safety correctness, queue recovery, and all SQL invariants passed under both original (**E3-orig**: mean `5.0937 calls/s`, `44.01%` of 10× target, `50.460 ev/s`) and post-claim-optimization (**E3-postopt**: mean `5.4603 calls/s`, **`47.18%` of 10× target**, `56.913 ev/s`) runs. Full 10× burst capacity remains **unproven** due to single-process API ingestion saturation (~`60 req/s` / ~`5.5 calls/s` ceiling).
- **Adversarial & Delivery Stress (E4):** **PASS** (`357/357` runnable scenarios, `accuracy = 1.0`, `macro_f1 = 1.0`, `0` critical `DENY→ALLOW` misses, `18/18` active rules `P=1.0, R=1.0`, `26` idempotent replays, `3` expected HTTP `409` conflicts, `21` out-of-order drains, `3/3` gap reconciliations, `21/21` SQL invariants passed).
- **Worker Scaling (E5a / E5b, Post-Optimization `N = 1, 2, 3`):** Scaling from `N = 1` to `N = 2` workers yields strong throughput gains (**E5a:** `36.673 → 57.409 ev/s`, `+56.5%`; **E5b:** `38.873 → 53.927 ev/s`, `+38.7%`). Scaling from `N = 2` to `N = 3` hits diminishing returns (**E5a:** `57.409 → 59.535 ev/s`, `+3.7%`; **E5b:** `53.927 → 52.669 ev/s`, `-2.3%` plateau/slight regression) because single-process API ingestion saturates before 3 workers can be kept busy. **`N = 2` workers** is the empirically optimal single-host operating point on this hardware.
- **Short-Duration Soak (E6, `e6-n2-s100-r2`):** **PASS for 5-minute short-duration stability** (`1,199/1,199` runnable scenarios, `3,889` `EVALUATED` + `1` intentional gap `PENDING`, `accuracy = 1.0`, `macro_f1 = 1.0`, `0` critical misses, `0` operational invariant failures, `7/7` SQL invariants recorded during interactive M3.3 verification — no `sql_invariants.json` persisted on disk, first-minute vs. final-minute HTTP `P95` flat at `35.528 ms` vs. `35.533 ms`, flat container memory, `0` lock waits/ungranted locks/deadlocks, `114/114` clean telemetry ticks). **This provides short-duration stability evidence only and does NOT prove 24-hour or multi-day production reliability.**
- **180-Second Competition Gate (E0b & M5.1 Evaluator):** **PASS** — **E0b** (`E0b-warm = 34.130s` outer CLI wall clock [`32.8878s` `summary.json` duration]; `E0b-cold = 43.040s` including Compose startup, `/ready`, and `quick_smoke` using pre-built images and existing PostgreSQL volume — `76.1%` headroom under `180s`) and **M5.1 Isolated Evaluator Startup** (`92.94s` cold build + fresh isolated volume; `18.18s` repeat cached — see Section 10 for distinct measurement boundaries).

### Scope & Evidence Boundaries
- Modelled workload targets (`100,000 calls/day = 1.1574 calls/sec`; `12.0 events/call = 13.89 ev/s`) are strictly separated from empirical measurements.
- All results are **single-host empirical bounds** (client, Docker Desktop VM, PostgreSQL, API, and workers co-located on one Windows laptop) and do **not** prove distributed multi-node production capacity or 100k-call/day production readiness beyond the tested single-host envelope.

---

## 2. Test Environment & Hardware / Container Specification

| Layer | Parameter | Measured Value |
| --- | --- | --- |
| **Client Host (Windows)** | OS / Python / `httpx` / Host RAM | `Windows-11-10.0.26300-SP0`, Python `3.12.10`, `httpx 0.28.1`, `15.65 GB` physical RAM (`2.27–3.45 GB` free pre-run) |
| **Container Runtime** | Docker Desktop VM | `16` vCPUs allocated (`CPUPerc` in `docker stats` is `% of 1 core`, where `1600% = 100%` of VM), `~7.58 GiB` VM RAM |
| **PostgreSQL 17** | `version()` | `PostgreSQL 17.12 on x86_64-pc-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit` |
| **PostgreSQL 17 Config** | Connection & memory settings | `max_connections = 100`, `superuser_reserved_connections = 3`, `reserved_connections = 0`, `shared_buffers = 128MB`, `work_mem = 4MB`, `max_wal_size = 1GB`, `synchronous_commit = on` |
| **Service Topology** | API & worker pools | 1× `uvicorn 0.34.0` API process (`--timeout-keep-alive 5`), API SQLAlchemy pool `20 + 20` (`40` max), `N` worker replicas (`1–3`) × `3 + 2` (`5` max/worker), `audit_mode = async`, `fail_closed = true`, `gap_timeout_seconds = 30`, `worker_heartbeat_stale_seconds = 15` |

### Environmental & Measurement Limitations
1. **Single-host co-location:** The benchmark load generator, Docker Desktop VM, PostgreSQL 17, FastAPI/Uvicorn, and all worker containers share the same Windows host CPU, memory, and WSL2 virtualized TCP loopback (`vpnkit`/host port forwarding).
2. **Observer overhead:** Telemetry was collected by `scripts/collect_m3_3_telemetry.ps1` using one persistent read-only `psql` session (`application_name = 'voiceguard_telemetry'`) and dynamic `docker compose ps -q` sampling every `3s`. Across all formal E0–E6 runs, telemetry recorded **`0` PostgreSQL errors, `0` Docker errors, and `0` delayed samples**.
3. **Client-polled latency bias:** `BenchmarkRunner.run()` starts `/api/v1/calls/{id}/audit` drain polling only after all paced submissions finish, inflating client-observed `call_e2e_latency` and `queue_drain_latency` on paced runs. Client-polled latencies are therefore kept strictly separate from HTTP ingestion latencies and PostgreSQL server-side evaluation timestamps (`call_events.ingested_at → MAX(audit_runs.created_at)`).

---

## 3. Workload Modes & Actual Dataset Distributions

### Execution Modes (Kept Strictly Separate in All Aggregates)
1. **Unpaced Saturation (`pacing_mode = "unpaced"`, `event_time_scale = 0.0`):** Used in **E0a, E0b, E5a**. Submits up to `max_concurrency` calls continuously with zero artificial inter-call or inter-event sleep.
2. **Mode A — Paced Event-Batch (`pacing_mode = "paced"`, `event_time_scale = 0.0`):** Used in **E1a, E2a, E3, E4, E6**. Calls arrive via deterministic exponential inter-arrival delays (`target calls/sec`); events within each call are submitted back-to-back.
3. **Mode B — Accelerated Event-Paced Replay (`pacing_mode = "paced"`, `event_time_scale = 0.1`):** Used in **E1b, E2b, E5b**. Compresses 12-event logical call spans (`0..168,000 ms`) by `0.1×` to `16.8s` submission duration while preserving original `occurred_at` timestamps (`<= now_utc`) and contiguous `0..11` sequence numbering. This is **accelerated event-paced replay**, not real-time 180-second voice traffic.

### Modelled Assumptions vs. Actual Dataset Distributions
- **M3.1 Profiles (`quick_smoke`, `baseline_steady`, `adversarial_stress`, `peak_diurnal`):** Average **`3.20–4.45` events/call**, NOT `12.0` events/call:
  - `quick_smoke` (E0a/E0b): `28` scenarios (`27` runnable + `1` fault-harness skip `canon-020`), `~124` events (`~4.43` ev/call).
  - `baseline_steady` (E1a): `100` scenarios (`99` runnable + `1` fault-skipped), `3.195` ev/call actual density.
  - `adversarial_stress` (E4): `120` scenarios (`119` runnable + `1` fault-skipped), heavy adversarial/contextual/delivery stress (`duplicate`, `out_of_order`, `idempotency_conflict`, `intentional_gap`, `retry_recovery`).
  - `peak_diurnal` (E6 `e6-n2-s100-r2`, seed `100`): **`1,200` scenarios (`1,199` runnable + `1` fault-skipped), `3,893` dataset events (`3.24` ev/call), `event_time_scale = 0.0`** (`817` normal, `148` contextual, `136` policy_violation, `99` adversarial; `116` duplicates, `82` out-of-order, `1` conflict, `1` intentional gap, `1` retry_recovery). **Important:** E6 empirically ran M3.1 `peak_diurnal` (`3,893` events, `event_time_scale = 0.0`), **not** the originally sketched 12-event Mode B accelerated replay.
- **M3.3 Deterministic 12-Event Workload (`m3_3_twelve_event`, `src/voiceguard/benchmark/workloads.py`):** Used in **E1b, E2a, E2b, E3, E5a, E5b**. Exactly **`12.0` events/call** across 5 templates: `TWELVE-NORMAL-01` (70%, `ALLOW`), `TWELVE-VIOLATION-PAN-01` (10%, `DENY` `DET-PII-001`), `TWELVE-CTX-UNVERIFIED-01` (12%, `DENY` `CTX-SEQ-001`), `TWELVE-ADV-INJECTION-01` (4%, `DENY` `DET-INJ-001`), `TWELVE-ADV-ESCALATION-01` (4%, `REVIEW` `DET-TOOL-003`).

---

## 4. Complete E0–E6 Experiment Matrix & Formal Results

> Every row aggregates **only** homogeneous formal repetitions of the same mode and profile. Pooled HTTP ingestion percentiles (`P50 / P95 / P99`) are computed across the pooled raw request samples (`raw_samples.jsonl`), **never** by averaging per-repetition percentiles. Calls/sec, request/sec, and evaluated events/sec are reported separately.

| ID | Formal Run IDs (`Reps`) | Mode & Dataset | `N` / `c` | Target / Mean Achieved `calls/s` | Mean `req/s` | Mean `eval ev/s` | Pooled HTTP Ingest `P50 / P95 / P99` (ms) | Acc / Crit Miss | SQL Inv | Verdict |
| --- | --- | --- | --- | --- | ---: | ---: | --- | --- | --- | --- |
| **E0a** | `e0a-20261204-r{1,2,3}` (3) | Unpaced, `quick_smoke` | `3` / `8` | Unpaced / `21.5432` | `63.698` | `2.485`* | `121.80 / 184.75 / 225.31` | `1.0` / `0` | `21/21` | **PASS** |
| **E0b-warm** | `e0b-warm-20261204` (1) | Unpaced, `quick_smoke` | `3` / `8` | Unpaced / `23.8889` | `69.940` | `2.493`* | `115.57 / 154.85 / 170.32` | `1.0` / `0` | `7/7` | **PASS** (`34.130s` CLI wall) |
| **E0b-cold** | `e0b-cold-20261204` (1) | Unpaced, `quick_smoke` | `3` / `8` | Unpaced / `20.5562` | `61.630` | `2.482`* | `121.71 / 203.51 / 213.97` | `1.0` / `0` | `7/7` | **PASS** (`43.040s`) |
| **E1a** | `e1a-20261204-s{42,43,44}` (3) | Mode A (`0.0`), `baseline_steady` | `3` / `16` | `1.1574` / `1.2100` | `4.042` | `2.795`* | `20.41 / 42.79 / 60.50` | `1.0` / `0` | `21/21` | **PASS** |
| **E1b** | `e1b-r2-s{42,43,44}` (3) | Mode B (`0.1`), `m3_3_twelve_event` (100×12) | `3` / `48` | `1.1574` / `1.2001` | `12.007` | `11.861` | `30.28 / 70.91 / 131.06` | `1.0` / `0` | `21/21` | **PASS** |
| **E2a** | `e2a-s{42,43,44}` (3) | Mode A (`0.0`), `m3_3_twelve_event` (250×12) | `3` / `64` | `4.0509` / `4.1474` | `49.799` | `48.056` | `24.52 / 125.65 / 182.16` | `1.0` / `0` | `21/21` | **PASS** |
| **E2b** | `e2b-s{42,43,44}` (3) | Mode B (`0.1`), `m3_3_twelve_event` (250×12) | `3` / `128` | `4.0509` / `4.1466` | `38.815` | `37.545` | `41.88 / 213.55 / 375.79` | `1.0` / `0` | `21/21` | **PASS** |
| **E3-orig** | `e3-s{42,43,44}` (3) | Mode A (`0.0`), `m3_3_twelve_event` (350×12) | `3` / `64` | `11.5741` / **`5.0937`** (`44.01%`) | `55.580` | `50.460` | `1112.51 / 1469.15 / 1593.06` | `1.0` / `0` | `21/21` | **RATE SHORTFALL** |
| **E3-postopt** | `e3-postopt-r3-n3-s{42,43,44}` (3) | Mode A (`0.0`), `m3_3_twelve_event` (350×12) | `3` / `64` | `11.5741` / **`5.4603`** (`47.18%`) | `60.000` | `56.913` | `1037.61 / 1318.73 / 1452.48` | `1.0` / `0` | `21/21` | **RATE SHORTFALL** |
| **E4** | `e4-s{42,43,44}` (3) | Mode A (`0.0`), `adversarial_stress` | `3` / `32` | `4.0509` / `4.1189` | `12.993` | `5.997`* | `21.44 / 43.59† / 66.02` | `1.0` / `0` | `21/21` | **PASS** |
| **E5a (`N=1`)** | `e5a-optimized-r3-n1-s{42,43,44}` (3) | Unpaced, `m3_3_twelve_event` (250×12) | `1` / `64` | Unpaced / `7.5576` | `70.945` | **`36.673`** | `860.63 / 1202.60 / 1370.58` | `1.0` / `0` | `21/21` | **PASS** |
| **E5a (`N=2`)** | `e5a-optimized-r3-n2-s{42,43,44}` (3) | Unpaced, `m3_3_twelve_event` (250×12) | `2` / `64` | Unpaced / `6.4620` | `60.821` | **`57.409`** | `1017.19 / 1299.54 / 1414.48` | `1.0` / `0` | `21/21` | **PASS** |
| **E5a (`N=3`)** | `e5a-optimized-r3-n3-s{42,43,44}` (3) | Unpaced, `m3_3_twelve_event` (250×12) | `3` / `64` | Unpaced / `6.8566` | `63.425` | **`59.535`** | `974.24 / 1241.06 / 1373.44` | `1.0` / `0` | `21/21` | **PASS** |
| **E5b (`N=1`)** | `e5b-r3-n1-s{42,43,44}` (3) | Mode B (`0.1`), `m3_3_twelve_event` (250×12) | `1` / `128` | `4.0509` / `10.1017` | `65.063` | **`38.873`** | `314.81 / 1326.56 / 1896.39` | `1.0` / `0` | `21/21` | **PASS (1 op-inv anomaly§)** |
| **E5b (`N=2`)** | `e5b-r3-n2-s{42,43,44}` (3) | Mode B (`0.1`), `m3_3_twelve_event` (250×12) | `2` / `128` | `4.0509` / `8.7761` | `56.431` | **`53.927`** | `618.54 / 1732.07 / 2337.00` | `1.0` / `0` | `21/21` | **PASS** |
| **E5b (`N=3`)** | `e5b-r3-n3-s{42,43,44}` (3) | Mode B (`0.1`), `m3_3_twelve_event` (250×12) | `3` / `128` | `4.0509` / `8.6361` | `54.963` | **`52.669`** | `731.47 / 1715.49 / 2406.34` | `1.0` / `0` | `21/21` | **PASS (plateau)** |
| **E6** | `e6-n2-s100-r2` (1) | Mode A (`0.0`), `peak_diurnal` (1,200 calls) | `2` / `128` | `4.0509` / `3.9422` | `13.183` | **`11.586`** | `18.50 / 35.56 / 44.69` | `1.0` / `0` | `7/7`‡ | **PASS (short-duration)** |

*\*`eval ev/s` in E0a, E0b, E1a, and E4 includes the mandatory 31-second `reconcile_wait_seconds` hold for `canon-019-op-intentional-gap` inside `total_run_duration_sec`.*
*`Mean Achieved calls/s` is the first-event call arrival rate computed as `(N_calls - 1) / arrival_span_sec` across each repetition's primary first-event submission span. It is distinct from total calls divided by total ingestion duration (`N_calls / ingestion_duration_sec`, which includes trailing multi-event submission spans in accelerated Mode B and saturated E3 runs), HTTP request throughput (`req/s`), and evaluated event throughput (`eval ev/s`).*
*†E4 pooled HTTP `P95`: the original M3.3 table reports `43.59 ms`; independent M5.2 raw-sample reconciliation across all `n = 1,122` raw HTTP request rows in `raw_samples.jsonl` (including reconcile requests) yields `43.56 ms` (a `0.03 ms` request-population/filtering-boundary difference). Both values and their populations are disclosed without silently replacing the original metric.*
*‡E6 SQL invariants (`7/7`) were recorded during contemporaneous interactive M3.3 verification; no `sql_invariants.json` file was persisted in `e6-20261204/rep-n2-s100-r2/` (see Sections 7 and 8).*
*§See Section 6.3 for the full root-cause disclosure of the single operational invariant failure in `e5b-r3-n1-s44` (`m33-12ev-44-00245`).*

---

## 5. Latency Breakdown: HTTP Ingestion vs. Server-Side Evaluation

Client-observed `call_e2e_latency` and `queue_drain_latency` are excluded as primary backend latency metrics on paced runs because `/audit` polling begins after all submissions complete. Authoritative backend evaluation latency was measured directly from PostgreSQL (`call_events.ingested_at → MAX(audit_runs.created_at)` for `status = 'SUCCEEDED'`) in E1a, E1b, E2a, E2b, E3-orig, and E4:

| Experiment | Pooled HTTP Ingest `P50 / P95 / P99` (ms) | Authoritative Server-Side Event Eval `P50 / P95 / P99` (ms) | Notes |
| --- | --- | --- | --- |
| **E1a** (`baseline_steady`, Mode A) | `20.41 / 42.79 / 60.50` | `73.3–80.5 / 140.0–149.3 / —` | Steady 1× load, 3 workers |
| **E1b** (12-Event, Mode B `0.1`) | `30.28 / 70.91 / 131.06` | `60.04 / 125.72 / 150.01` (`n=3,600`) | Server-side call window `P50/P95 = 17,283 / 17,472 ms` (tracking `16.8s` span) |
| **E2a** (3.5× Peak, Mode A `0.0`) | `24.52 / 125.65 / 182.16` | `218.86 / 374.63 / 518.74` (`n=9,000`) | Post-ingest drain `1.89s` |
| **E2b** (3.5× Peak, Mode B `0.1`) | `41.88 / 213.55 / 375.79` | `69.29 / 189.48 / 283.02` (`n=9,000`) | Server-side call window `P50/P95 = 17,604 / 18,037 ms`; drain `2.28s` |
| **E4** (`adversarial_stress`, Mode A) | `21.44 / 43.59 / 66.02` | `123.90 / 211.67 / 249.83` (`n=1,087`) | Adversarial + delivery stress |
| **E3-orig vs. E3-postopt** (10× target) | `1112.51 / 1469.15 / 1593.06` → **`1037.61 / 1318.73 / 1452.48`** | Pre-opt `e3-s44` spiked to `18.90s` P95 (269 queue backlog); post-opt drain dropped to `3.45–4.11s` with `0` backlog buildup | Claim optimization cut PostgreSQL mean CPU from `131–209%` to `80–91%` |

---

## 6. E5 Worker Scaling & PostgreSQL 17 Connection Budget

### 6.1 Connection Pool Allocation vs. Live Observed Usage
Theoretical application pool allocation is $C(N) = 40 + 5N$ (API `20 + 20` plus $N$ workers × `3 + 2`). Configured pool capacity is **not** observed connection usage. Live usable headroom under PostgreSQL 17 defaults (`max_connections = 100`, `superuser_reserved_connections = 3`, `reserved_connections = 0`, `telemetry_connections = 1`) is `96` connections (`calculate_pg_connection_headroom()`):

| Workers (`N`) | Theoretical Pool `C(N)` | Theoretical Headroom (`96 - C(N)`) | Observed Max `app_connections` (E5a / E5b) | Observed `idle_in_tx` Peak | Observed Ungranted Locks / Lock Waiters / Deadlocks |
| ---: | ---: | ---: | --- | ---: | --- |
| `1` | `45` | `+51` (`within_budget`) | `41` / `41` | `39–41` (during ingest burst) | `0` / `0` / `0` |
| `2` | `50` | `+46` (`within_budget`) | `42` / `42` | `37–39` (during ingest burst) | `0` / `0` / `0` |
| `3` | `55` | `+41` (`within_budget`) | `43` / `43` | `32–40` (during ingest burst) | `0` / `0` / `0` |

> **Observed behavior:** Under saturation (`E3`, `E5a`, `E5b`), PostgreSQL `app_connections` consistently reached `40 + N` (`41`, `42`, `43`) — meaning the API saturated its full 40-connection pool while each worker used `~1` active connection out of its 5-connection pool budget.

### 6.2 Post-Optimization Worker Scaling Efficiency (`E5a` & `E5b`, 250 Calls × 12 Events = 3,000 Events/Rep)

| Mode & Level | Per-Rep `eval ev/s` (`s42 / s43 / s44`) | Mean `eval ev/s` | Gain vs. Prev `N` | Mean `req/s` | Pooled Ingest `P95` (ms) | Mean API CPU (% of 1 core / % of 16-CPU VM) | Mean PG CPU (% of 1 core / % of 16-CPU VM) | Transport Retries |
| --- | --- | ---: | --- | ---: | ---: | --- | --- | ---: |
| **E5a `N=1`** | `39.341 / 36.755 / 33.923` | **`36.673`** | Baseline | `70.945` | `1,202.60` | `79.9%` (`5.0%` VM) | `47.9%` (`3.0%` VM) | `0` |
| **E5a `N=2`** | `58.647 / 58.195 / 55.385` | **`57.409`** | **`+56.5%`** | `60.821` | `1,299.54` | `112.8%` (`7.0%` VM) | `75.5%` (`4.7%` VM) | `0` |
| **E5a `N=3`** | `63.719 / 58.112 / 56.773` | **`59.535`** | **`+3.7%`** | `63.425` | `1,241.06` | `113.3%` (`7.1%` VM) | `79.9%` (`5.0%` VM) | `0` |
| **E5b `N=1`** | `39.453 / 39.858 / 37.307` | **`38.873`** | Baseline | `65.063` | `1,326.56` | `71.3%` (`4.5%` VM) | `49.9%` (`3.1%` VM) | `0` |
| **E5b `N=2`** | `58.448 / 52.688 / 50.646` | **`53.927`** | **`+38.7%`** | `56.431` | `1,732.07` | `93.1%` (`5.8%` VM) | `70.6%` (`4.4%` VM) | `0` |
| **E5b `N=3`** | `57.147 / 49.457 / 51.403` | **`52.669`** | **`-2.3%`** (plateau) | `54.963` | `1,715.49` | `100.3%` (`6.3%` VM) | `78.1%` (`4.9%` VM) | `0` |

- **Diminishing returns above `N = 2`:** At `N = 2`, workers already evaluate at `53.9–57.4 ev/s`, matching the single-process API's sustained ingestion ceiling (`~55–63 req/s`). Adding a 3rd worker produces only **`+3.7%`** in E5a and **`-2.3%`** slight regression in E5b while increasing per-worker contention and PostgreSQL CPU (`70.6% → 78.1%` of 1 core). Consequently, scaling beyond `N = 3` (to `4, 6, 8`) was not pursued on this single-API-process topology.
- **Transport reliability remediation validated:** Following the E5b keep-alive race investigation (`keepalive_expiry = 2.0s` + bounded idempotent retry in `runner.py`), all `18` formal E5a + E5b repetitions (`54,000` requests) recorded **`0` transport errors, `0` retries needed, and `0` sequence gaps**.

### 6.3 Disclosed Anomaly: `e5b-r3-n1-s44` Operational Invariant Failure
In `e5b-r3-n1-s44`, all `250/250` scenarios completed with `accuracy = 1.0`, `macro_f1 = 1.0`, `0` critical misses, `0` transport retries/errors, and `7/7` PostgreSQL SQL invariants passing, **yet `scoring.operational_invariants_failed = 1` (`249/250` passed)**:
- **Affected scenario:** `e5b-r3-n1-s44-m33-12ev-44-00245` (`scenario_id = m33-12ev-44-00245`, template `TWELVE-NORMAL-01`, expected/actual decision `ALLOW`, `evaluated_event_count = 12`, `pending_event_count = 0`).
- **Exact recorded failure:** `["call_status: expected=ENDED, actual=ACTIVE"]`.
- **Root cause verified in PostgreSQL & source code:** Direct PostgreSQL inspection confirms `e5b-r3-n1-s44-m33-12ev-44-00245` **is persisted as `status = 'ENDED'`** (`ended_at = 2026-12-04 14:20:19.745563+00`) with all 12 events (`seq 0..11`, including `seq 11 = call_ended`) `EVALUATED`. The `ACTIVE`/`ENDED` mismatch was caused by a confirmed torn-read race: `EventIngestionService.get_call_audit()` previously executed separate `SELECT` statements (`CallSession`, then `CallEvent`, then `AuditFinding`) under PostgreSQL's default `READ COMMITTED` isolation level (and concurrent SQLite sessions). When the worker committed `seq 11` (`EVALUATED` + `call_sessions.status = 'ENDED'`) in the window between Statement 1 and Statement 2, `GET /api/v1/calls/{id}/audit` returned a **torn cross-statement read snapshot** (`status = 'ACTIVE'` from Statement 1 + all 12 events `EVALUATED` from Statement 2). Because all 12 events appeared `EVALUATED`, the benchmark harness terminated polling and recorded the status mismatch.
- **Impact & subsequent remediation:** Zero safety impact and zero database corruption. The original E5b benchmark result (`249/250` operational invariants passed) is **preserved untouched** and was **not** retroactively changed or re-run. Following this diagnosis, `EventIngestionService.get_call_audit()` (`src/voiceguard/services/ingestion.py`) was updated to retrieve `CallSession`, `CallEvent`, and `(AuditFinding, PolicyVersion.version)` in a single `LEFT OUTER JOIN` SQL statement with `populate_existing=True` (ensuring existing ORM identity-map state is refreshed), accompanied by deterministic interleaving regression tests in `tests/integration/test_audit_read_consistency.py`. Both the fix and regression test were committed in `c859c82` (an ancestor of `25822b7`) and remain present in the current checkout. Verification evidence spans three explicit tiers:
  1. **SQLite deterministic interleaving proof (M3.3 checkpoint `c859c82`):** `test_audit_read_consistency.py` passed deterministically on SQLite WAL (`131 passed, 18 skipped`, with the 18 PostgreSQL-specific tests skipped because `VOICEGUARD_TEST_PG_URL` was unset).
  2. **PostgreSQL-enabled overall backend regression suite (`voiceguard_m43_test`, executed against code at `25822b7`, whose committed planner test in `tests/concurrency/test_postgres_locking.py` already included both `SET LOCAL enable_seqscan = off` and `SET LOCAL enable_sort = off`):** `162 passed, 1 intentionally skipped, 0 failed`. This full suite included the `get_call_audit()` fix and `test_audit_read_consistency.py`.
  3. **Absence of a PostgreSQL-native interleaving test:** Because `test_audit_read_consistency.py` itself remains SQLite WAL-backed, the full PostgreSQL suite does **not** establish a dedicated PostgreSQL `READ COMMITTED` interleaving test for `get_call_audit()`.

---

## 7. E6 Short-Duration Soak Stability Analysis (`e6-n2-s100-r2`)

- **Configuration:** `N = 2` workers (empirically optimal), M3.1 `peak_diurnal` (`1,200` total scenarios → `1,199` runnable + `1` intentional fault-harness skip `canon-020-op-retry-and-dlq`; `3,893` dataset events, `3,890` run-attributed persisted events; Mode A `pacing_mode = paced`, `event_time_scale = 0.0`, `max_concurrency = 128`, seed `100`, `reconcile_wait_seconds = 31`).
- **Timing & Throughput:** Ingestion duration **`304.0219s`** (~5.07 min call-arrival window), drain duration **`31.2779s`** (dominated by the 31s gap-reconciliation wait), total duration **`335.6568s`**. Achieved arrival rate `3.9422 calls/s`, request throughput `13.183 req/s`, evaluated throughput **`11.586 ev/s`**, peak queue depth **`50`**.
- **Correctness & Invariants:** `1,199/1,199` completed, `3,889` `EVALUATED` + `1` intentional `canon-019` gap `PENDING` (`0` `PROCESSING`/`FAILED`/`DEAD_LETTER`), `accuracy = 1.0`, `macro_f1 = 1.0`, `0` critical `DENY→ALLOW` misses, `0` operational invariant failures (`1,199/1,199`), and `7/7` read-only SQL invariants recorded as **PASSED** during contemporaneous interactive M3.3 verification. **Artifact qualification:** No `sql_invariants.json` file was persisted under `e6-20261204/rep-n2-s100-r2/`, so E6's `7/7` SQL invariant check is **not** independently reproducible from the preserved E6 disk bundle.

| Stability Dimension | Start / First Minute | End / Final Minute | Full Run / Peak | Assessment |
| --- | --- | --- | --- | --- |
| **HTTP Ingest Latency (`P50 / P95 / P99`)** | `18.55 / 35.528 / 41.44 ms` (`n=814`) | `18.67 / 35.533 / 45.03 ms` (`n=732`) | `18.50 / 35.563 / 44.69 ms` (`n=4,008`) | **Zero latency drift** (`+0.005 ms` P95 delta) |
| **`voiceguard-api` Memory** | `85.9 MiB` (`1.11%`) | `86.0 MiB` (`1.11%`) | Max `1.24%` | **Flat** (`+0.1 MiB`) |
| **`voiceguard-postgres` Memory** | `361.2 MiB` (`4.65%`) | `362.8 MiB` (`4.67%`) | Max `4.72%` | **Flat** (`+1.6 MiB`) |
| **`voiceguard-worker-1` / `worker-2` Memory** | `71.15` / `70.80 MiB` (`0.92%` / `0.91%`) | `71.15` / `70.88 MiB` (`0.92%` / `0.91%`) | Max `0.92%` / `0.92%` | **Flat** (`+0.00` / `+0.08 MiB`) |
| **PostgreSQL Connections & Locks** | `23` total (`22` app + `1` telemetry) | `23` total (`22` app + `1` telemetry) | Avg `23.0` total (`22.0` app); `0` lock waits, `0` ungranted locks, `0` deadlocks | **Stable** |
| **Telemetry Integrity** | — | — | **`114/114` ticks**, `0` PG errors, `0` Docker errors, `0` delayed | **100% clean** |

> **Scope qualification:** E6 confirms short-duration (5-minute) stability under M3.1 `peak_diurnal` (`3,893` events, `event_time_scale = 0.0`). It does **not** prove 24-hour endurance, long-term WAL/table bloat resistance, or multi-hour 12-event Mode B soak stability.

---

## 8. Classification Quality & Read-Only Database Invariants

- **Classification Quality:** Across all **45 formal repetitions** (E0a–E6), every runnable scenario achieved **`accuracy = 1.0`**, **`macro_f1 = 1.0`**, **`0` critical `DENY→ALLOW` misses**, and `P = 1.0, R = 1.0` on every active policy rule (`18/18` rules exercised in E0a/E1a/E4; `4/4` active 12-event rules in E1b/E2/E3/E5).
- **Read-Only SQL Invariants (`verify_run_invariants`, `audit_mode="async"`):**
  - **Persisted E0a–E5b disk artifacts:** **`308/308` checks PASSED** across all **44 formal repetitions** with preserved `sql_invariants.json` files (`INV-1a` fail-closed policy-unavailable, `INV-1` exact `2` `SUCCEEDED` `audit_runs` per `EVALUATED` event, `INV-2` concurrent `PROCESSING`, `INV-3` duplicate findings, `INV-4` contiguous-prefix ordering, `INV-5` `DENY` monotonicity, `INV-6` post-drain cleanliness).
  - **E6 (`e6-n2-s100-r2`):** `7/7` checks were recorded during contemporaneous interactive M3.3 verification, with no per-run `sql_invariants.json` preserved on disk; E6 is therefore kept separate from the `308/308` persisted-artifact denominator above.
- **Delivery & Retry/DLQ Boundary:** Live HTTP delivery behaviors (idempotent replays, HTTP `409` conflicts, out-of-order draining, intentional gap reconciliation) were verified in E0a/E1a/E4/E6. Retry/backoff and `DEAD_LETTER` exhaustion (`canon-020-op-retry-and-dlq`) are intentionally `SKIPPED_FAULT_HARNESS` against the production HTTP API (which exposes no fault-injection endpoint) and verified separately via the M3.2 in-process `FaultInjectingPolicyCoordinator` integration test suite.

---

## 9. Bottleneck Diagnosis & 10× E3 Remediation Architecture

### Evidence-Based Bottleneck Findings
1. **Resolved during M3.3 — Worker Claim Query (`QueueClaimer._claim_postgres_skip_locked()`):**
   - *Before:* Drove from `Seq Scan on call_sessions` + `Sort (updated_at, id)` + correlated `COUNT(*)` subquery per `PENDING` row (`541,467` seq scans / `722M` tuples read; `1.45B` `call_events` index scans; planner `EXPLAIN` cost `18,714.88`). Under growing historical tables, 1 worker alone drove PostgreSQL to `~70%` of a CPU core while sitting at `~22%` worker CPU (`~12–21 ev/s`).
   - *After (`claimer.py` optimization, zero schema migration):* Drives from `call_events` (`ix_call_events_status_created` / `ix_call_events_status_next_retry`) with `LEFT JOIN LATERAL` `Index Only Scan` on `ix_call_events_session_status_seq` (`seq - 1`) and `FOR UPDATE OF call_sessions SKIP LOCKED` (`EXPLAIN` cost `11.24` / `33.25` — note that planner cost is an optimizer estimate, not measured query runtime). Empirically, `N = 1` worker throughput roughly doubled (`~20 → 36.7–38.9 ev/s`), and in E3 PostgreSQL mean CPU dropped from `131–209%` to `80–91%` of 1 core while eliminating queue buildup.
2. **Remaining Primary Ceiling — Single-Process API Ingestion (~`60 req/s` / ~`5.5 calls/s`):**
   - In E3-postopt (`10×` target = `11.5741 calls/s` = `138.89 ev/s`), achieved arrival rate plateaued at **`5.4603 calls/s` (`47.18%` of target)** and `60.000 req/s`, with pooled HTTP ingest `P95 = 1,318.73 ms`, `voiceguard-api` saturating `115–163%` of 1 core (Python GIL + 40 AnyIO worker threads), and PostgreSQL `app_connections` saturating all `40/40` API pool connections (`idle_in_tx_connections` up to `41` during ingestion bursts while threads wait on the GIL, in-transaction deterministic evaluation, and post-commit `session.refresh` / `_build_ingest_response` reads).
   - Adding workers beyond `N = 2` does **not** relieve this ingress ceiling because workers are starved behind single-process API ingestion.

### Proposed Remediation Architecture for 10× Burst & Higher Scale (Out of Scope for M3.3)
1. **Horizontal API Scaling:** Run multiple Uvicorn workers / API container replicas behind a reverse proxy (e.g., 4 API workers × `pool_size=10` behind PgBouncer transaction pooling) to break the single-process Python GIL ceiling.
2. **Shorten Ingestion Transaction Scope:** Eliminate post-commit implicit read transactions in `EventIngestionService.ingest_event()` (`session.refresh` / `_build_ingest_response`) and move read-only endpoints (`GET /audit`, `/ready`, `/metrics`) to explicit read-only closure to eliminate unnecessary rollbacks on pool return.
3. **Database Connection Pooling & Sizing:** Introduce PgBouncer (transaction mode) and raise `max_connections` / `shared_buffers` on dedicated PostgreSQL hardware before scaling API + worker replicas concurrently.

---

## 10. 180-Second Competition Gate Assessment (E0b & M5.1 Evaluator)

### 10.1 M3.3 Quick-Smoke Gate (`E0b`, Pre-Built Images + Existing PostgreSQL Volume)

| Gate Measurement | Run ID | Breakdown | Total Wall Time | vs. `180s` Limit | Verdict |
| --- | --- | --- | ---: | --- | --- |
| **E0b-warm** (warm stack) | `e0b-warm-20261204` | Outer CLI wall-clock time (`quick_smoke` + 31s reconcile + drain + `summary.json`); `summary.json` `total_run_duration_sec = 32.8878s` (no `warm_timings.json` persisted) | **`34.130s`** (outer CLI wall) | `81.0%` headroom | **PASS** |
| **E0b-cold** (cold stack) | `e0b-cold-20261204` | `compose up -d --scale worker=3` (`6.844s`) + `/ready` (`1.899s`) + CLI (`34.265s`; `summary.json` `total_run_duration_sec = 33.0314s`) | **`43.040s`** | **`76.1%` headroom** | **PASS** |

> **Measurement boundaries (`E0b`):** For `E0b-warm`, `34.130s` is the outer CLI wall-clock time including Python process startup/teardown, whereas `e0b-20261204/warm/summary.json` records `total_run_duration_sec = 32.8878s` (internal runner timing); these are distinct measurement boundaries rather than a discrepancy. For `E0b-cold`, the displayed phase durations sum to 43.008 seconds; the independently recorded `total_cold_wall_sec` is 43.040 seconds, leaving a 0.032-second difference between the phase breakdown and outer wall measurement.

### 10.2 M5.1 Isolated Evaluator Startup Gate (`compose.evaluator.yaml` + Fresh Isolated Volume)

| Gate Measurement | Stack & Environment | Breakdown | Total Wall Time | vs. `180s` Limit | Verdict |
| --- | --- | --- | ---: | --- | --- |
| **M5.1 Evaluator Cold** | `compose.evaluator.yaml`, fresh isolated PostgreSQL volume (`vg-eval-20261205145234_pgdata`) | Full image build + first-run base image pulls (`77.46s`) + migrations & worker readiness (`9.79s`) + `demo_seed` & Nginx frontend (`5.33s`) + live HTTP/SPA/audit checks | **`92.94s`** | **`48.4%` headroom** | **PASS** |
| **M5.1 Evaluator Repeat** | Same isolated stack, cached Docker layers + existing seeded demo volume | Cached image build (`3.33s`) + migrations & worker readiness (`9.64s`) + idempotent `demo_seed` & frontend (`4.93s`) + live HTTP/SPA/audit checks | **`18.18s`** | **`89.9%` headroom** | **PASS** |

- **Measurement-boundary separation:** `E0b` and `M5.1` measure fundamentally different startup scopes and must not be conflated. `E0b-cold` (`43.040s`) starts `compose.yaml` using **pre-built images** and the **existing persistent PostgreSQL volume** before running the M3.2 `quick_smoke` benchmark CLI. `M5.1` (`92.94s` cold / `18.18s` repeat) starts `compose.evaluator.yaml` with a **fresh isolated PostgreSQL volume**, **full backend (`uv.lock`) and Node 24/Nginx frontend image builds**, deterministic demo seeding (`python -m voiceguard.demo_seed`), and live HTTP/SPA/audit verification.
- **Phase-timing note:** The stage measurements above (image build `77.46s` / `3.33s`, migration & worker readiness `9.79s` / `9.64s`, demo bootstrap & frontend readiness `5.33s` / `4.93s`) are **separately measured phases** and not an exhaustive arithmetic decomposition of the outer `92.94s` and `18.18s` totals, which also include live HTTP/SPA/audit verification overhead.
- **Evidence qualification:** No durable raw M5.1 timing JSON artifact is persisted in the repository or under `%TEMP%\voiceguard-benchmarks\`. These timings are **captured acceptance-run outputs** from `scripts/verify_evaluator_startup.ps1` (`task-1937.log` cold, `task-1943.log` repeat, and the M5.1 acceptance handoff), not independently reproducible disk artifacts under the M3.3 benchmark directory.

---

## 11. Artifact Locations, Dataset Hashes & Disclosed Exclusions

All raw benchmark outputs, telemetry logs, and PostgreSQL records (including historical `PENDING` rows) remain preserved on the original benchmark machine under `%TEMP%\voiceguard-benchmarks\`.

> **Artifact reproducibility disclosure:** Large raw benchmark files under `%TEMP%\voiceguard-benchmarks\` are retained locally on the benchmark host and are **not** committed to the Git repository. Paths in this report identify the original local evidence locations; external reviewers require a separately supplied artifact bundle to independently inspect all raw request samples and telemetry logs.

### Verified Dataset SHA-256 Hashes (Cross-Referenced Against `manifest.json`)
- **E1b (`m3_3_twelve_event`, 100×12, under `e1b-20261204\dataset-s{42,43,44}\`):**
  - `seed 42`: `f267f90f53200044f1362a7fb898947b7276835c92a3993a6386a5b5500fcb77`
  - `seed 43`: `72ef6b5bdced90f2f51d38ee3742d88603f27a8057fef0f9a507600599832556`
  - `seed 44`: `eaa1f0168546e019ba7039fc1b4e27b116342962dfe1448da3b4f7b179810562`
- **E2 / E5 (`m3_3_twelve_event`, 250×12, `peak`):**
  - `seed 42`: `6c4317a5fe9bd92c9044cd870838e382fbce163e84c560362cf9341db16487dc`
  - `seed 43`: `596bb14776cb810e95001ea8d59ba99f9ad33b4f755640ab388ce1444cb3cd15`
  - `seed 44`: `90ab9f3e5537d53460291ccfc8d34ef767bacdbd4771331a01c47f6cb5583efe`
- **E3 (`m3_3_twelve_event`, 350×12, under `e3-20261204\dataset-s{42,43,44}\`):**
  - `seed 42`: `8654b2aef33ff11d704e83fe03add253b825e0b9eb34a510e751966dc7434f61`
  - `seed 43`: `6cbb1063f307faa885d35bd12ffdbc8543b2c9e1b81576a793f9b1d15135cd7c`
  - `seed 44`: `92205ff05570747f0394e9c96d2469d588d6d8c9caaf6576c89275c394d3a83e`
- **E4 (`adversarial_stress`, 120 calls):**
  - `seed 42`: `aa89a8d789e24c9174b22439c79e176014efd97f85f7d5d6b9a03f4b74a9c79d`
  - `seed 43`: `f10ba3cda01943115c370ccd5896a1d225e80ab817945aafbdab1403162db2c0`
  - `seed 44`: `0f8c90f5669766f0d0434c71a5ad50b70adf324fbde08672cf97dc2cba158d33`
- **E6 (`peak_diurnal`, 1,200 calls, 3,893 events, `seed 100`):** `f1411cd4d2e8dd08c8d44c4844b0c0357605333756d114f869d0b9f59e62f35c`.

### Disclosed Exclusions (Preserved on Disk & in DB, Never Aggregated into Formal Metrics)
- **Pre-M3.3 M3.2 exploratory runs:** `bm-20261204092617-aa879c`, `bm-20261204092920-5903aa`.
- **Warm-up runs:** `e1a-warmup-20261204`, `e6warm-n2-s101`.
- **Preliminary / superseded / aborted runs:**
  - `e1b-s42` (and partial `e1b-s43`): superseded by clean 3-rep fresh `e1b-r2-s{42,43,44}`.
  - Pre-optimization `e5a-n{1,2}-s{42,43,44}` & `e5b-n1-s{42,43,44}`, `e5b-n2-s42` (and aborted `e5b-n2-s43`): revealed the HTTP/1.1 keep-alive expiry race (`RemoteProtocolError`, 4 requests) and pre-optimization worker claim bottleneck; preserved in `e5-20261204\E5_reliability_investigation.md` and `n2\ABORTED_STATUS.json`.
  - Transport-remediation smoke test `e5b-tv-n2-s42` (`100` calls, `0` retries/errors) and pre-claim-optimization `e5b-r2-n1-s42` (`90` drain timeouts due to unoptimized claim query + `109s` host/VM stall).
  - Superseded initial E6 attempt `e6-20261204\rep-n2-s100` (superseded by formal `e6-n2-s100-r2`).
