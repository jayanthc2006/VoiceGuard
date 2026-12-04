# VoiceGuard

Enterprise AI Voice Agent Safety & Invariant Verification framework built for **Yubi Engineering Campus Challenge — Problem 4**.

VoiceGuard continuously audits autonomous voice agent conversations and tool-action events against versioned safety policies, enforcing deterministic critical boundaries, fail-closed execution, idempotent ingestion, and durable audit persistence.

---

## Repository Structure

```text
VoiceGuard/
├── README.md
├── SUBMISSION.md
├── Dockerfile
├── compose.yaml
├── pyproject.toml
├── alembic.ini
├── alembic/
│   ├── env.py
│   ├── script.py.mako
│   └── versions/
│       └── 0001_initial_schema.py
├── docs/
│   └── architecture.md
├── src/
│   └── voiceguard/
│       ├── config.py
│       ├── domain.py
│       ├── main.py
│       ├── api/
│       ├── db/
│       ├── policy/
│       ├── schemas/
│       └── services/
└── tests/
    ├── unit/
    ├── integration/
    ├── adversarial/
    └── concurrency/
```

---

## Core Architecture & Invariants

See [docs/architecture.md](docs/architecture.md) for the complete architecture design, domain ER model, event lifecycle, and concurrency strategy.

Key invariants enforced in code and database schema:
- **Idempotency**: Unique `(external_call_id, idempotency_key)` + canonical payload SHA-256 verification (`200` replay vs `409` conflict).
- **Monotonic Decisions**: `DENY > REVIEW > ALLOW`; a call's `highest_decision` never downgrades from `DENY` to `ALLOW`. It is a severity **accumulator** (defaults to `ALLOW`), not an authorization verdict: a call with nothing evaluated reports `ALLOW`. `POST /api/v1/calls/{id}/reconcile` exposes `events_evaluated` and a derived `authorization` that remains `UNDECIDED` until the call is `ENDED`, every persisted event is `EVALUATED`, the sequence is contiguous, and the highest-sequence event is an evaluated `call_ended`.
- **Terminal `call_ended`**: once a `call_ended` is stored (evaluated *or* still `PENDING`), any event with a greater sequence number is rejected with `409`, as is a second `call_ended`. Earlier missing sequence numbers are still accepted so the contiguous drain can complete. Idempotent replay of already-persisted events remains valid after termination.
- **Fail-Closed Critical Checks**: Missing/inactive critical policies or evaluator failures return `DENY` (`CRITICAL_POLICY_UNAVAILABLE`).
- **Traceable Findings**: Every `AuditFinding` links via `RESTRICT` foreign keys to `call_sessions`, `call_events`, and `policy_versions`, with `(call_event_id, policy_version_id, rule_id)` uniqueness.
- **Recoverable Failures**: Failed evaluations record `processing_status = FAILED`, `retry_count`, and `last_error`, recoverable via `/api/v1/events/retry-failed`. Retry is a manual trigger and skips events at/after a stored `call_ended`; automatic retry scheduling and background workers are M2 scope.
- **Abandoned Gaps**: Reconciliation requires a contiguous `EVALUATED` prefix; an earlier `PENDING`/`FAILED` sequence yields `PREFIX_NOT_READY` with no finding and no decision change.

---

## Quickstart (Local Python 3.12)

### 1. Create Virtual Environment & Install Pinned Dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### 2. Configure Environment

Copy `.env.example` to `.env` and set `VOICEGUARD_DATABASE_URL` (PostgreSQL 17 or local SQLite for quick verification):

```powershell
copy .env.example .env
```

### 3. Run Database Migrations

```powershell
.\.venv\Scripts\alembic.exe upgrade head
```

### 4. Start the API Server

```powershell
.\.venv\Scripts\uvicorn.exe voiceguard.main:app --host 0.0.0.0 --port 8000
```

Interactive OpenAPI docs are available at `http://localhost:8000/docs`.

### 5. Start the Background Auditing Worker (M2.1 Async Mode)

By default, `VOICEGUARD_AUDIT_MODE=sync` preserves synchronous M1 evaluation. Set `VOICEGUARD_AUDIT_MODE=async` on the API and run one background auditing worker instance:

```powershell
.\.venv\Scripts\python.exe -m voiceguard.worker
```

> **M2.3 Multi-Worker Scaling:** PostgreSQL `FOR UPDATE SKIP LOCKED` and the partial unique index `uq_call_events_one_processing_per_session` allow running multiple worker replicas safely (`docker compose up -d --scale worker=3`). Default connection budget: API max `40` (`20 + 20`) + `5` per worker (`3 + 2`).

---

## Docker Development Environment

> **Note:** Docker Desktop must be running on the host machine to execute container builds and PostgreSQL services.

```bash
docker compose up --build
# Or scale workers:
docker compose up -d --build --scale worker=3
```

Services defined in `compose.yaml`:
- `postgres`: `postgres:17-alpine` with `pg_isready` healthcheck
- `api`: VoiceGuard FastAPI service running `alembic upgrade head` then `uvicorn` on port `8000` (`VOICEGUARD_AUDIT_MODE=async` in Compose; `Settings` default remains `sync`)
- `worker`: Scalable background auditing worker running `python -m voiceguard.worker`

---

## API Endpoints

- `GET /health` — Process liveness check
- `GET /ready` — Database connectivity and active critical policy readiness (`503` if unavailable)
- `POST /api/v1/events` — Idempotent, sequence-aware event ingestion and auditing
- `GET /api/v1/calls/{external_call_id}/audit` — Ordered call timeline and traceable findings
- `POST /api/v1/events/retry-failed` — Retry recoverable `FAILED` events
- `POST /api/v1/calls/{external_call_id}/reconcile` — Escalate an expired gap behind an evaluated prefix to `REVIEW` (`CTX-GAP-001`); `PREFIX_NOT_READY` otherwise
- `POST /api/v1/policies/evaluate` — Stateless evaluation against an active policy version
- `GET /api/v1/policies/versions` — List registered policy versions and config digests
- `GET /api/v1/metrics` — Throughput, `p50`/`p95`/`p99` latency, failure count, and queue depth. `accuracy`/`precision`/`recall`/`labeled_samples` are currently always `null`/`0` because no ingestion path supplies ground-truth labels; they are **not** operationally populated.

---

## Running Automated Verification (< 3 Minutes)

```powershell
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe -m ruff check src tests
```
