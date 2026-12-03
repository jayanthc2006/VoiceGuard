# VoiceGuard — Submission Summary

**Challenge:** Yubi Engineering Campus Challenge — Problem 4: AI Voice Agent Safety & Invariant Verification

---

## Implemented Foundation

1. **Architecture & Design**: [docs/architecture.md](docs/architecture.md)
2. **Backend API & Configuration**:
   - FastAPI application (`src/voiceguard/main.py`) with lifespan schema/policy seeding and `/health`, `/ready`, `/api/v1/events`, `/api/v1/events/retry-failed`, `/api/v1/calls/{external_call_id}/audit`, `/api/v1/policies/evaluate`, `/api/v1/policies/versions`, and `/api/v1/metrics`.
   - Pydantic v2 settings (`src/voiceguard/config.py`) and strict UTC/payload validation (`src/voiceguard/schemas/`).
3. **Persistence & Migrations**:
   - SQLAlchemy 2 models (`CallSession`, `CallEvent`, `PolicyVersion`, `AuditFinding`, `AuditRun`) with uniqueness constraints for idempotency (`uq_call_events_call_idempotency`), sequence ordering (`uq_call_events_call_sequence`), and finding deduplication (`uq_audit_findings_event_policy_rule`).
   - Alembic migration (`alembic/versions/0001_initial_schema.py`) with a SQLite upgrade/downgrade/upgrade roundtrip test. **No schema change was introduced in Milestone 2**; reconciliation reuses existing tables and the existing finding deduplication key.
4. **Safety Policy Engine**:
   - Deterministic critical-boundary rules (`DET-PII-001..003`, `DET-TOOL-001..005`, `DET-INJ-001..003`, `DET-COM-001..002`).
   - Contextual multi-turn sequence analyzer (`CTX-SEQ-001..002`) plus abandoned-gap escalation (`CTX-GAP-001`).
   - Fail-closed coordinator (`FailClosedPolicyCoordinator`) returning `DENY` (`CRITICAL_POLICY_UNAVAILABLE`) whenever critical policy evaluation is unavailable.
   - **Note:** contextual analysis is evaluated synchronously inside the ingest request. Background/async auditing workers are **M2 scope and not implemented**.
5. **Buffer-Orphan Safety Invariant (Milestone 2)**:
   - An out-of-order event that is still `PENDING` can no longer **raise** `CallSession.highest_decision` on a deterministic `ALLOW`; only `DENY`/`REVIEW` escalate immediately. This narrows the premature-`ALLOW` window.
   - **Scope caveat:** `highest_decision` is a severity accumulator whose default is `ALLOW`. This fix does **not** prevent an unresolved call from *reporting* `ALLOW`; a call whose events have not been evaluated still reports the accumulator default. See "Decision semantics" in `docs/architecture.md`.
   - `POST /api/v1/calls/{external_call_id}/reconcile` escalates an expired sequence gap to `REVIEW` with a `CTX-GAP-001` finding, anchored to the earliest blocked event. A gap is only abandoned behind a contiguous **`EVALUATED`** prefix; an earlier `PENDING`/`FAILED` sequence yields `PREFIX_NOT_READY` (no finding, no promotion). Idle time is measured from server-generated `created_at` (`gap_timeout_seconds`, default 30s), never from client `occurred_at`. Blocked events are not marked `EVALUATED` and no events are fabricated. The endpoint is operator-triggered (no scheduler/worker) and idempotent. Responses include `events_evaluated` and a derived `authorization` that stays `UNDECIDED` until the call is `ENDED`, every stored event is `EVALUATED`, none is `PENDING`/`FAILED`, the sequence is contiguous, and the highest-sequence event is an evaluated `call_ended` — a partially evaluated call never reports final `ALLOW`.
   - `call_ended` is terminal: new events after an evaluated `call_ended` — or after a stored-but-still-`PENDING` `call_ended` reserves a lower sequence — return `409`. Earlier missing sequences remain insertable so the contiguous drain completes, and idempotent replay keeps working after termination.
   - Retry never reopens a finished call: `POST /api/v1/events/retry-failed` skips `FAILED` events at or beyond a stored `call_ended` sequence. Automatic retry scheduling and background recovery workers are **M2 scope**.
6. **Configuration**: `VOICEGUARD_LOG_LEVEL` is applied at app creation; `VOICEGUARD_MAX_CLOCK_SKEW_SECONDS` (default 300) bounds accepted future `occurred_at`; `VOICEGUARD_GAP_TIMEOUT_SECONDS` (default 30) controls reconciliation. No configuration key is a silent no-op.
7. **Docker & Reproducible Execution**:
   - `Dockerfile` and `compose.yaml` running `postgres:17-alpine` + `voiceguard-api` with automatic Alembic migrations and health/readiness probes.

---

## Verified Execution Metrics

> All figures below are **measured on this machine** unless labelled otherwise. The workload targets in `docs/architecture.md` are design parameters, not measurements.

### Executed (latest manual verification)

- **Automated Test Suite (`pytest`)**: **60 passed, 0 skipped** — the complete suite at the time of the last full run. **This figure predates the M1 close-out additions** (PostgreSQL migration lifecycle test, retry-vs-terminal regression tests, logging/skew wiring). Those additions are marked NOT RUN below.
- **PostgreSQL Concurrency Suite**: **3 passed** against **PostgreSQL 17** (`tests/concurrency/test_postgres_locking.py`, run with `VOICEGUARD_TEST_PG_URL` configured against a dedicated disposable database). These are the only tests that exercise `SELECT ... FOR UPDATE` semantics; the SQLite suite does not.
- **Live runtime acceptance (Docker)**: API and PostgreSQL containers healthy; `/health` and `/ready` returned HTTP 200; Alembic revision `0001_initial_schema` (head) confirmed on PostgreSQL; seven live checks passed (deterministic PII DENY, idempotent replay, persistent audit retrieval, terminal `call_ended` enforcement, out-of-order buffering, expired gap reconciliation, `CTX-GAP-001` persistence).
- **Lint (`ruff check src tests`)**: Ruff **0.8.4**, all checks passed (before the M1 close-out additions).
- **Known warning**: one Starlette/AnyIO deprecation warning is emitted during the test run. It is non-fatal and originates from the framework, not from project code.

### NOT RUN (added during M1 close-out; to be executed manually)

- `tests/integration/test_postgres_migration.py` — PostgreSQL migration lifecycle (upgrade to head, revision/schema assertions, replay idempotence). Requires `VOICEGUARD_TEST_PG_URL` pointing at a database named `*_test`.
- `tests/integration/test_terminal_event.py::test_retry_does_not_reopen_call_after_terminal_event`
- `tests/integration/test_terminal_event.py::test_retry_still_recovers_failed_event_before_terminal`
- Re-run of the full suite and `ruff` after these additions.

### Not measured / not claimed

- **Docker Image Build / Cold Startup**: not re-measured in Milestone 2. The Milestone 1 figures (build 48.42s, cold start 73.42s) remain as previously reported and were not re-verified.
- **Three-Minute Requirement**: the executed suite above completes well under 180 seconds. Container build/startup timings were not re-measured in this milestone.
- **Deployment / production verification**: none has been performed. All results are local execution only.

### Planned but unexecuted

- The three items listed under **NOT RUN** above. Everything else in `tests/` was included in the last 60-passed run.

### PostgreSQL test database setup (prerequisites and order)

The PostgreSQL suites share one dedicated database and are **skipped** unless
`VOICEGUARD_TEST_PG_URL` is set to a `postgresql://` URL whose database name ends in
`_test` (`VOICEGUARD_TEST_PG_ALLOW_ANY_DB=1` overrides that refusal — only for a
throwaway database).

Schema ownership is explicit and self-healing: a session-scoped autouse fixture
(`tests/conftest.py::_ensure_pg_schema`) runs `alembic upgrade head` once per session
whenever a PostgreSQL URL is configured, and pytest collection places
`tests/integration/test_postgres_migration.py` before
`tests/concurrency/test_postgres_locking.py`. The concurrency fixture keeps
`init_schema=False` and additionally fails with an actionable message naming the
missing tables if the schema is absent, so a misconfigured database produces a clear
diagnostic instead of `UndefinedTable`.

```powershell
docker exec voiceguard-postgres psql -U voiceguard -c "CREATE DATABASE voiceguard_m1_test;"
$env:VOICEGUARD_TEST_PG_URL = "postgresql+psycopg://voiceguard:voiceguard@localhost:5432/voiceguard_m1_test"

# Order does not matter: the session fixture migrates to head before any PG test.
.\\.venv\\Scripts\\python.exe -m pytest tests/integration/test_postgres_migration.py tests/concurrency/test_postgres_locking.py -v

Remove-Item Env:\\VOICEGUARD_TEST_PG_URL
```

The migration test still verifies a genuine upgrade from an **empty** test database;
the session fixture only guarantees the end state, never pre-seeds data.

### Metrics caveat

`/api/v1/metrics` reports throughput, latency percentiles, failure counts, and queue depth from live data. Its `accuracy`/`precision`/`recall` fields and the `labeled_samples` counter are **inert**: `MetricsCollector.record_labeled_sample()` has no callers, so those values are always `null` / `0`. They are not claimed as operational.
