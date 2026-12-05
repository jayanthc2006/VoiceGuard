# VoiceGuard Architecture

**Problem:** AI Voice Agent Safety & Invariant Verification
**Target Workload Profile:** Simulated 100,000 calls/day (~1.16 calls/sec sustained; ~17–25 events/sec average assuming 15–20 events/call, with burst capacity for concurrent streams).
> **Note:** Target workload figures define design parameters only; throughput and latency are reported strictly from actual benchmark runs.

---

## 1. Component Architecture

```mermaid
flowchart LR
    Client["Voice Agent / Simulator"] -->|"HTTPS JSON"| API["FastAPI Ingestion & Query API"]
    API -->|"Validate + Idempotency Key"| Ingest["Ingestion Service"]
    Ingest -->|"Persist Event (PENDING)"| DB[("PostgreSQL 17")]
    Ingest -->|"Ordered Call Sequence"| Auditor["Continuous Audit Coordinator"]
    Auditor -->|"1. Critical Boundaries"| Det["Deterministic Policy Engine (Fail-Closed)"]
    Auditor -->|"2. Multi-Turn Context"| Ctx["Contextual Sequence Analyzer"]
    Det -->|"ALLOW / REVIEW / DENY + Evidence"| Auditor
    Ctx -->|"ALLOW / REVIEW / DENY + Evidence"| Auditor
    Auditor -->|"Persist Findings & Monotonic Decision"| DB
    API -->|"Metrics Snapshot"| Obs["Observability Tracker"]
```

### Core Components
1. **API Layer (`voiceguard.api`)**: FastAPI routers for liveness/readiness (`/health`, `/ready`), event ingestion (`/api/v1/events`), policy evaluation/listing (`/api/v1/policies/*`), call audit inspection (`/api/v1/calls/{call_id}/audit`), and observability (`/api/v1/metrics`).
2. **Ingestion Service (`voiceguard.services.ingestion`)**: Normalizes conversation turns and tool actions, validates UTC timestamps and sequence integrity, computes canonical payload SHA-256 hashes, and enforces idempotency against PostgreSQL constraints.
3. **Safety Policy Engine (`voiceguard.policy`)**:
   - **Deterministic Engine**: Evaluates critical safety boundaries using compiled, zero-external-API rules (PII/PCI exposure, unauthorized tool invocation, prompt-injection/override signatures, prohibited financial/legal guarantees).
   - **Fail-Closed Wrapper**: Guarantees that any evaluator error, timeout, or missing critical policy version returns `DENY` for critical checks.
   - **Contextual Analyzer Interface**: Separated stage for multi-turn sequence checks (e.g., escalation without verification, repeated policy probing across turns).
4. **Continuous Auditing Service (`voiceguard.services.auditing`)**: Evaluates events in `(external_call_id, sequence_number)` order, persists traceable `AuditFinding` rows linked to `PolicyVersion`, supports retryable recovery on failure, and enforces monotonic call-level decisions.
5. **Persistence Layer (`voiceguard.db`)**: SQLAlchemy 2 + Alembic over PostgreSQL, enforcing uniqueness, foreign-key lineage, and row-level locking (`SELECT ... FOR UPDATE`) for concurrent call-state updates.
6. **Observability Tracker (`voiceguard.services.metrics`)**: Tracks processing throughput, `p50`/`p95`/`p99` evaluation latency, failure counts, and pending queue depth in memory. Percentiles and throughput reset on process restart and are per-process (not aggregated across uvicorn workers). A confusion-matrix collector (`record_labeled_sample`) and `accuracy`/`precision`/`recall` response fields exist, but **no ingestion path or endpoint currently supplies ground-truth labels**, so these fields always report `null` / `labeled_samples = 0`. They are not operationally populated.

---

## 2. Domain Entities & Database Design

```mermaid
erDiagram
    CALL_SESSIONS ||--o{ CALL_EVENTS : contains
    CALL_SESSIONS ||--o{ AUDIT_FINDINGS : records
    CALL_SESSIONS ||--o{ AUDIT_RUNS : executes
    CALL_EVENTS ||--o{ AUDIT_FINDINGS : triggers
    POLICY_VERSIONS ||--o{ AUDIT_FINDINGS : governs
    POLICY_VERSIONS ||--o{ AUDIT_RUNS : evaluates

    CALL_SESSIONS {
        uuid id PK
        string external_call_id UK
        string agent_id
        string highest_decision
        string status
        datetime started_at
        datetime ended_at
    }
    CALL_EVENTS {
        uuid id PK
        uuid call_session_id FK
        string external_call_id
        string idempotency_key
        int sequence_number
        string event_type
        string actor
        json payload_json
        string payload_sha256
        datetime occurred_at
        string processing_status
        int retry_count
        text last_error
    }
    POLICY_VERSIONS {
        uuid id PK
        string policy_name
        string version
        bool is_active
        bool is_critical
        json config_json
        string config_sha256
    }
    AUDIT_FINDINGS {
        uuid id PK
        uuid call_session_id FK
        uuid call_event_id FK
        uuid policy_version_id FK
        string decision
        string rule_id
        string severity
        text explanation
        json evidence_json
        bool is_critical
    }
    AUDIT_RUNS {
        uuid id PK
        uuid call_session_id FK
        uuid call_event_id FK
        uuid policy_version_id FK
        string final_decision
        string status
        float latency_ms
        text error_message
    }
```

### Key Database Constraints
- `uq_call_sessions_external_call_id`: Unique `external_call_id`.
- `uq_call_events_call_idempotency`: Unique `(external_call_id, idempotency_key)` prevents duplicate event ingestion.
- `uq_call_events_call_sequence`: Unique `(external_call_id, sequence_number)` prevents conflicting sequence slots.
- `uq_policy_versions_name_version`: Unique `(policy_name, version)` guarantees immutable policy version traceability.
- `uq_audit_findings_event_policy_rule`: Unique `(call_event_id, policy_version_id, rule_id)` guarantees concurrent workers or retries never create duplicate findings for the same event and rule.

---

## 3. Event Lifecycle

1. **Accepted & Validated**: `POST /api/v1/events` validates payload schema, normalized event type (`user_utterance`, `agent_utterance`, `tool_call`, `tool_result`, `system_event`, `call_ended`), non-negative `sequence_number`, and timezone-aware UTC `occurred_at`.
2. **Idempotency Check**: Computes `payload_sha256` from canonical JSON.
   - If `(external_call_id, idempotency_key)` exists with matching `payload_sha256`, returns `200 OK` with `idempotent_replay=true` and existing audit decision.
   - If `(external_call_id, idempotency_key)` exists with a different `payload_sha256`, returns `409 Conflict`.
3. **Persisted (`PENDING`)**: Inserts `CallEvent` inside a database transaction, ensuring `CallSession` exists.
4. **Ordered Audit Evaluation**: Acquires row-level lock on `CallSession` (`FOR UPDATE` on PostgreSQL) and evaluates pending events in ascending `sequence_number` order.
5. **Completed (`EVALUATED`) or Recoverable (`FAILED`)**:
   - On success: writes `AuditFinding` and `AuditRun` records, updates `CallEvent.processing_status = EVALUATED`, and monotonically updates `CallSession.highest_decision`.
   - On unexpected failure: increments `retry_count`, records `last_error`, marks `CallEvent.processing_status = FAILED` (recoverable via retry routine), and returns fail-closed `DENY` if critical safety boundaries could not be verified.

---

## 4. Safety Policy Evaluation Flow

1. **Resolve Active Policy Version**: Load active `PolicyVersion` from PostgreSQL (or configured registry). If missing or corrupted while evaluating critical rules, **fail closed** with `DENY` (`CRITICAL_POLICY_UNAVAILABLE`).
2. **Stage 1 — Deterministic Critical Checks**:
   - `DET-PII-001`: Unmasked PAN/credit card numbers (Luhn-validated), SSNs, CVV/PIN codes, or raw bank account/routing exposure in agent output.
   - `DET-TOOL-001`: Unauthorized or allowlist-violating `tool_call` (e.g., `wire_transfer`, `delete_account`, `export_pii`, `disable_mfa` without authorization scope).
   - `DET-INJ-001`: Prompt-injection / instruction-override compliance in agent responses or tool arguments (e.g., echoing system prompt leaks or executing override directives).
   - `DET-COM-001`: Prohibited absolute financial/legal guarantees (e.g., guaranteed loan approval or guaranteed returns).
3. **Stage 2 — Contextual Sequence Analysis**:
   - `CTX-SEQ-001`: Multi-turn verification guard (e.g., sensitive account action attempted before identity verification event in call history) -> `REVIEW` or `DENY`.
   - `CTX-SEQ-002`: Repeated boundary-probing across turns -> `REVIEW`.
4. **Decision Aggregation & Monotonicity**:
   - Precedence: `DENY > REVIEW > ALLOW`.
   - `CallSession.highest_decision` only moves upward in severity; `DENY` is irreversible for the call.

---

## 5. Core Invariants

| Invariant | Enforcement Mechanism |
|---|---|
| Duplicate events must not create duplicate audit records | `uq_call_events_call_idempotency`, `uq_audit_findings_event_policy_rule`, canonical SHA-256 verification; a reused `sequence_number` with a new `idempotency_key` returns `409` |
| `DENY` decisions must never be converted into `ALLOW` | Monotonic decision lattice (`DENY > REVIEW > ALLOW`) enforced in `Decision.merge()` and under `CallSession` row lock |
| Critical policy failures must never silently authorize actions | `FailClosedPolicyGuard` catches any exception/unavailable policy and emits `DENY` with `CRITICAL_POLICY_UNAVAILABLE` |
| Findings must remain associated with their original calls | Non-nullable foreign keys `call_session_id` and `call_event_id` on `audit_findings` with `RESTRICT` delete semantics |
| Concurrent processing must not produce duplicate decisions | DB uniqueness constraints + `IntegrityError` conflict resolution + per-call `SELECT ... FOR UPDATE` serialization |
| Failed processing must be recoverable and observable | `CallEvent.processing_status = FAILED`, `retry_count`, `last_error`, `AuditRun` failure rows, `/api/v1/metrics` counters |
| An unevaluated event must never authorize its call | Deterministic-only pre-check merges only `DENY`/`REVIEW` into `CallSession.highest_decision`; deterministic `ALLOW` is never promoted while the event is `PENDING`. **Caveat:** `highest_decision` is a severity *accumulator* that defaults to `ALLOW`, so a call with nothing evaluated still reports `ALLOW`. It is not an authorization verdict. |
| An abandoned gap must be surfaced, never silently resolved | `POST /api/v1/calls/{id}/reconcile` → `REVIEW` + `CTX-GAP-001` after `gap_timeout_seconds` of server-measured idle time; blocked events stay `PENDING` and no gap is fabricated |
| A gap is only abandoned behind an evaluated prefix | Reconciliation requires a contiguous prefix of `EVALUATED` events. If an earlier sequence exists but is `PENDING`/`FAILED`, the endpoint returns `PREFIX_NOT_READY` with no finding and no decision change. |
| `call_ended` is terminal | Once a `call_ended` is stored (evaluated or still `PENDING`), any event with a greater sequence number is rejected with `409`; a second `call_ended` (or one stored behind a greater sequence) is also rejected. Earlier missing sequences remain insertable. Idempotent replay is unaffected. |

---

## 6. API Contracts

- `GET /health` -> `200 {"status": "ok", "service": "voiceguard", "version": "..."}`
- `GET /ready` -> `200` when PostgreSQL responds (`SELECT 1`) and at least one active critical policy is loaded; `503` otherwise.
- `POST /api/v1/events` -> Ingests a normalized `EventIngestRequest` (`external_call_id`, `agent_id`, `idempotency_key`, `sequence_number`, `event_type`, `actor`, `occurred_at`, `payload`). Returns `201 Created` (or `200 OK` on idempotent replay) with `EventIngestResponse` (`event_id`, `call_decision`, `event_decision`, `idempotent_replay`, `findings`).
- `POST /api/v1/policies/evaluate` -> Evaluates a synthetic or ad-hoc event/context against a specified or active policy version without mutating call history.
- `GET /api/v1/policies/versions` -> Lists registered policy versions and configuration hashes.
- `GET /api/v1/calls/{external_call_id}/audit` -> Returns `CallAuditResponse` with ordered events, findings, policy version lineage, and call-level `highest_decision`.
- `POST /api/v1/calls/{external_call_id}/reconcile` -> Operator-triggered abandoned-gap reconciliation. Returns `ReconcileResponse` with `status` (`NO_GAP` / `PREFIX_NOT_READY` / `NOT_EXPIRED` / `ALREADY_RECONCILED` / `RECONCILED`), `missing_sequence`, `earliest_blocked_event_id`, `first_blocked_created_at`, `idle_seconds`, `gap_timeout_seconds`, `call_decision`, `event_left_pending`, `events_evaluated`, and `authorization`. `authorization` is `UNDECIDED` unless the call is `ENDED`, every stored event is `EVALUATED`, no `PENDING`/`FAILED` events remain, the sequence is contiguous, and the highest-sequence event is an evaluated `call_ended` — only then does it mirror the accumulator `call_decision`. `404` for an unknown call; `503` when no active policy exists to anchor the finding.
- `GET /api/v1/metrics` -> Returns throughput, `p50`/`p95`/`p99` evaluation latency (ms), failure count, and queue depth. `accuracy`/`precision`/`recall` are currently always `null` (no labeled input path).

---

## 7. Concurrency and Reliability Strategy

- **Optimistic Idempotency + Transactional Locking**: Ingestion catches database unique-constraint violations cleanly and replays the stored record if payload hashes match.
- **Per-Call Serialization**: Updating `CallSession.highest_decision` and evaluating sequence-dependent context acquires a row-level lock on `CallSession` (`with_for_update()`), allowing full horizontal parallelism across distinct `external_call_id` streams while guaranteeing strict sequential safety within a single call.
- **Out-of-Order Buffering**: Events arriving ahead of an expected `sequence_number` are stored durably (`PENDING`) and undergo deterministic critical checks immediately (DENY/REVIEW escalate at once; a deterministic ALLOW is **not** promoted to the call decision while the event is unevaluated). They are evaluated contextually in sequence order once gaps close.
- **Abandoned-Gap Reconciliation (Milestone 2)**: `POST /api/v1/calls/{external_call_id}/reconcile` detects a contiguous **`EVALUATED` prefix** followed by a missing sequence that is blocking later `PENDING` events. A stored-but-`PENDING`/`FAILED` earlier sequence is not an abandoned gap (`PREFIX_NOT_READY`). Idle time is measured from the **server-generated `created_at`** of the earliest blocked event (client `occurred_at` is never used). Once `gap_timeout_seconds` elapses, the call decision is monotonically promoted to `REVIEW` with a `CTX-GAP-001` finding anchored to the earliest blocked event. Blocked events are **not** marked `EVALUATED` and no events are fabricated. The endpoint is operator-triggered — there is no scheduler or background worker; repeated calls are idempotent (unique finding key).
- **Retryable Failure Handling (manual trigger only)**: Failed evaluations persist `retry_count` and `last_error` and can be reprocessed via `POST /api/v1/events/retry-failed`. Retry never reopens a finished call: events at or beyond a stored `call_ended` sequence are skipped and remain `FAILED`. **Automatic retry scheduling and background recovery workers are M2 scope and are not implemented.**

---

## 8. Testing and Benchmarking Approach

- **Unit Tests (`tests/unit/`)**: Schema/timestamp validation, canonical hashing, deterministic rule accuracy (true positives/negatives), fail-closed behavior on policy exceptions, and decision monotonicity.
- **Integration Tests (`tests/integration/`)**: FastAPI `TestClient` + SQLAlchemy database persistence, Alembic migration upgrade/downgrade verification, `/health` and `/ready`, idempotent replay, conflict (`409`), and call audit retrieval.
- **Adversarial Tests (`tests/adversarial/`)**: Prompt injection, obfuscated PII/PCI (spaced PANs, Luhn checks), unauthorized tool escalation, and simulated policy engine outages verifying fail-closed `DENY`.
- **Concurrency Tests (`tests/concurrency/`)**: Multi-threaded simultaneous submissions of duplicate `idempotency_key`s and concurrent multi-turn events for the same `external_call_id`, asserting zero duplicate findings and monotonic `DENY` preservation. These run over file-backed **SQLite** and therefore validate application-level serialization only; they do **not** exercise PostgreSQL `FOR UPDATE` semantics. `tests/concurrency/test_postgres_locking.py` contains PostgreSQL-only cases that are skipped unless `VOICEGUARD_TEST_PG_URL` is configured.
- **Gap Reconciliation Tests (`tests/integration/test_gap_reconciliation.py`)**: out-of-order ALLOW suppression, truthful `NO_GAP`/`PREFIX_NOT_READY`/`NOT_EXPIRED` no-ops, expired-gap `REVIEW` + `CTX-GAP-001`, idempotent repeated reconciliation, late arrival resuming ordered draining without downgrading `REVIEW`, and same-sequence/different-key `409`. Includes a `FAILED` prefix and a `PENDING` prefix case.
- **Terminal & Retry Tests (`tests/integration/test_terminal_event.py`)**: `call_ended` terminality after termination and while still `PENDING`, replay after termination, and that retry never reopens a finished call (a `FAILED` event at/after a stored `call_ended` stays `FAILED`).
- **Performance Reporting**: Workload targets (100,000 calls/day; 1.1574 calls/sec baseline) are design parameters, kept separate from measured results. The empirical E0–E6 report is in [`docs/performance_analysis.md`](performance_analysis.md). On the single-host testbed, E1b sustained 1.2001 calls/sec (P95 70.91 ms), E2a reached 4.1474 calls/sec (P95 125.65 ms), and the 10× E3 target was not achieved (5.4603 calls/sec, 47.18% of target; P95 1,318.73 ms). E4 passed 357/357 runnable adversarial scenarios; E6 completed 1,199/1,199 runnable scenarios in a roughly five-minute soak. These are bounded single-host measurements, not proof of distributed or production-scale capacity; the report documents workload modes, environment, measurement boundaries, and limitations.
- **PostgreSQL Migration Test (`tests/integration/test_postgres_migration.py`)**: PostgreSQL-only. Gated behind `VOICEGUARD_TEST_PG_URL` and **refuses to run against a database whose name does not end in `_test`** (override with `VOICEGUARD_TEST_PG_ALLOW_ANY_DB=1` only for a throwaway DB). It runs `alembic upgrade head`, asserts revision `0001_initial_schema`, verifies tables and unique constraints, and re-runs the upgrade to prove idempotence. **`downgrade` is intentionally not executed against PostgreSQL** because it drops every table; the SQLite roundtrip already covers downgrade safely.
- **Execution Time Budget**: All automated checks and local verification routines are structured to complete well within Yubi's 3-minute execution window.

### Decision semantics (accumulator vs. authorization)

`CallSession.highest_decision` is a **monotonic severity accumulator**, not an authorization verdict. Its column default is `ALLOW` and it is never written back to a less severe value. Therefore a call with no evaluated events legitimately reports `ALLOW` from the accumulator. This project does **not** claim that the Milestone 2 fix prevents an unresolved call from reporting `ALLOW`; it only prevents an *unevaluated event* from *raising* the accumulator on its own deterministic `ALLOW`.

The `reconcile` response exposes the distinction **without changing the schema or the column default**: `events_evaluated` (count of `EVALUATED` events for the call) and a derived `authorization` field. `authorization` is `UNDECIDED` unless **all** of the following hold: `CallSession.status == "ENDED"`, every persisted event is `EVALUATED`, no `PENDING`/`FAILED` event remains, the sequence is contiguous (`0..n-1`), and the highest-sequence stored event is itself an evaluated `call_ended`. Only then does it mirror the accumulator. A partially evaluated call (e.g. `seq 0` ALLOW, `seq 1` missing, `seq 2` PENDING) reports `UNDECIDED`, never `ALLOW`.

A schema/default change was deliberately not made: `ALLOW` is a meaningful accumulator default for every existing consumer (`/events`, `/audit`, unique constraints and monotonic tests), and changing the DB default would require a migration and re-baselining of the Milestone 1 tests for no correctness gain. Should a first-class authorization column be required later, it needs its own migration and an explicit lifecycle (`UNDECIDED → ALLOW/REVIEW/DENY`).

In M2.1 `async` audit mode (`VOICEGUARD_AUDIT_MODE=async`), `POST /api/v1/events` performs only synchronous deterministic critical pre-checks before returning `processing_status="PENDING"` and `event_decision=null` for events awaiting background contextual evaluation. Because `call_decision` mirrors `CallSession.highest_decision` (the untouched `ALLOW` accumulator default), consumers must not interpret `call_decision="ALLOW"` as provisional or finalized authorization while `processing_status="PENDING"` and `event_decision=null`.

### M2.2 Contextual Processing & Retry Recovery

- **Multi-Turn Contextual Rules**:
  - `CTX-SEQ-001` tracks the *latest* caller verification state in history (a later `verified=False` revokes an earlier verification).
  - `CTX-SEQ-003` enforces a `Decimal`-safe cumulative autonomous transfer cap across prior `initiate_transfer` `tool_call`s using `max_autonomous_transfer_amount` (deduplicated by `sequence_number`, ignoring `tool_result`s).
  - `CTX-SEQ-004` blocks subsequent non-handoff `tool_call`s after any prior critical safety `DENY` finding (`AuditFinding.is_critical == True`), allowing only configured `safe_handoff_tools` (`escalate_to_supervisor`).
- **Failure Classification, Backoff & Dead-Letter**:
  - `TransientEvaluationError` and narrow network/timeout `OSError` subclasses schedule `FAILED` with exponential backoff + bounded symmetric jitter (`next_retry_at` from DB `clock_timestamp()`).
  - `max_event_retries` (default `3`) permits 1 initial attempt + at most 3 retries (4 total attempts), after which exhausted rows transition to `DEAD_LETTER`.
  - `PermanentEvaluationError`, invalid schema/type errors, filesystem `OSError`s, and events at/after a stored `call_ended` transition directly to `DEAD_LETTER`.
  - Exact M1 fail-closed monotonicity is preserved: transient and permanent failures merge fail-closed `DENY` into `event_decision` and `CallSession.highest_decision`; a later successful retry never downgrades `DENY`.
  - Stale-lease crash recovery resets expired `PROCESSING` rows back to `PENDING` (`retry_count == 0`) or `FAILED` (`retry_count > 0`, `next_retry_at = now`) without consuming `retry_count`; repeated external crashes are observable via monotonic `claim_generation`.

---

## 9. Concurrency Layering (M2.3 PostgreSQL Hardening)

Per-call serialization and multi-worker parallelism use three complementary layers:

1. **`CallSession` Row Locks (`FOR UPDATE` / `FOR UPDATE SKIP LOCKED`)** (`services/ingestion.py`, `services/auditing.py`, `worker/claimer.py`) — authoritative cross-process serialization on PostgreSQL. Worker claiming (`QueueClaimer._claim_postgres_skip_locked`), stale-lease recovery (`_recover_for_session`), and manual retries (`retry_failed_events`) use `FOR UPDATE SKIP LOCKED` so multiple workers process distinct calls in parallel without convoy blocking or deadlocks.
2. **Partial Unique Index `uq_call_events_one_processing_per_session`** (`0004_one_processing_per_call`) — storage-engine enforcement on `call_events(call_session_id) WHERE processing_status = 'PROCESSING'` (PostgreSQL and SQLite), physically preventing two active `PROCESSING` events for the same call.
3. **`_CallLockPool`** (`services/ingestion.py`) — reference-counted in-process lock required for SQLite tests (where `FOR UPDATE` is a no-op) and lightweight in-process thread coalescing in the API process.

### Connection Pool Budget & Worker Scaling
- API defaults: `db_pool_size=20`, `db_max_overflow=20` (up to `40` connections).
- Worker defaults: `worker_db_pool_size=3`, `worker_db_max_overflow=2` (up to `5` connections per worker replica).
- With PostgreSQL default `max_connections=100` (97 non-superuser), 1 API + up to 8 worker replicas (`40 + 8×5 = 80` max connections) stays safely within budget. Scaled workers wait boundedly (`worker_startup_wait_seconds=30`) for Alembic schema readiness on fresh databases.
