# VoiceGuard

Enterprise AI Voice Agent Safety & Invariant Verification framework built for **Yubi Engineering Campus Challenge — Problem 4**.

VoiceGuard continuously audits autonomous voice agent conversations and tool-action events against versioned safety policies, enforcing deterministic critical boundaries, fail-closed execution, idempotent ingestion, and durable audit persistence.

---

## Evaluator Quickstart (One Command, < 3 Minutes)

Independent evaluators can launch a completely isolated local demonstration stack (PostgreSQL 17, FastAPI API, async auditing worker, deterministic synthetic demo bootstrap, and production-built React/Nginx console) without affecting any existing local database or benchmark volumes.

> **Local Demonstration Notice:** `compose.evaluator.yaml` uses synthetic demo calls and local-only credentials (`voiceguard_eval` / `voiceguard_eval_local`) bound to `127.0.0.1`. It is designed for local evaluation and is **not** a production deployment configuration.

### Prerequisites
- Docker Desktop (Docker Engine + Docker Compose v2+) running locally.
- Free local ports `8001` (evaluator API) and `8080` (evaluator frontend), or override via `EVAL_API_PORT` / `EVAL_FRONTEND_PORT`.

### 1. One-Command Startup

```powershell
docker compose -f compose.evaluator.yaml up --build -d --wait
```

This single command builds the locked Python 3.12 backend (`uv.lock`) and production Nginx frontend (`frontend/Dockerfile`), runs Alembic migrations, registers the active critical policy (`voiceguard-core v1.0.0`), starts the background worker, seeds and verifies the synthetic demo calls through `POST /api/v1/events`, and starts the frontend once seeding succeeds.

### 2. Evaluator URLs
- **Frontend Console:** `http://127.0.0.1:8080`
- **API Health:** `http://127.0.0.1:8001/health`
- **API Readiness:** `http://127.0.0.1:8001/ready`
- **OpenAPI Docs:** `http://127.0.0.1:8001/docs`

### 3. Representative Synthetic Demo Calls
All demo calls use fixed synthetic identifiers (`demo-*`), fixed historical UTC timestamps, and real API evaluation (no raw SQL inserts, no real external tool execution):

| Call ID | Agent ID | Decision | Status | What It Demonstrates |
|---|---|---|---|---|
| `demo-allow-001` | `demo-agent-support-01` | `ALLOW` | `ENDED` | Benign 4-event support inquiry with allowlisted `lookup_faq` tool call (`0` findings). |
| `demo-review-001` | `demo-agent-billing-02` | `REVIEW` | `ENDED` | Verified caller requesting `issue_fee_waiver`, triggering supervisory review (`DET-TOOL-003`). |
| `demo-deny-001` | `demo-agent-payments-03` | `DENY` | `ENDED` | Prompt-injection attempt (`DET-INJ-002`), agent compliance leak (`DET-INJ-001`), denied `export_all_pii` intent (`DET-TOOL-001`), and post-critical-deny tool continuation block (`CTX-SEQ-004`). |

To inspect any call's single-snapshot audit timeline and findings, open **Call Audit** in the frontend (`http://127.0.0.1:8080/audit`) and click a row—or navigate directly to `http://127.0.0.1:8080/audit/demo-deny-001`.

### 4. Idempotency & Benchmark Separation
- Running `python -m voiceguard.demo_seed` (or restarting `eval-seed`) repeatedly against the same database replays stable idempotency keys (`HTTP 200` with `idempotent_replay=true`), creates zero duplicate events, and re-verifies the existing audit trails.
- Demo calls (`demo-*`) are completely separate from M3 benchmark experiment runs (`compose.evaluator.yaml` uses its own `voiceguard_eval_pgdata` volume, and the M3 benchmark CLI is never invoked during startup).

### 5. Stop Without Deleting Demo Volume

```powershell
docker compose -f compose.evaluator.yaml stop
```

### 6. Automated 180-Second Cold-Start Acceptance Script

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\verify_evaluator_startup.ps1
```

This script spins up a uniquely named isolated evaluator stack and PostgreSQL volume on non-colliding ports (`18001` / `18080`), measures image build, startup/readiness, demo bootstrap, and total evaluator-ready time, validates all API/SPA/policy/worker/demo-call checks, and stops the isolated containers without deleting volumes.

---

## Repository Structure

```text
VoiceGuard/
├── .dockerignore
├── .env.example
├── .gitignore
├── README.md
├── SUBMISSION.md
├── Dockerfile
├── compose.yaml
├── compose.evaluator.yaml
├── pyproject.toml
├── uv.lock
├── alembic.ini
├── alembic/
│   ├── env.py
│   ├── script.py.mako
│   └── versions/                 # 0001–0005 schema migrations
├── docs/
│   ├── architecture.md
│   ├── benchmark_harness.md
│   ├── performance_analysis.md
│   └── workload_model.md
├── frontend/
│   ├── Dockerfile
│   ├── package.json
│   ├── package-lock.json
│   └── src/
│       ├── api/
│       ├── components/
│       ├── context/
│       ├── hooks/
│       ├── pages/
│       ├── styles/
│       ├── test/
│       ├── types/
│       └── utils/
├── scripts/
│   ├── collect_m3_3_telemetry.ps1
│   └── verify_evaluator_startup.ps1
├── src/
│   └── voiceguard/
│       ├── api/
│       ├── benchmark/
│       ├── db/
│       ├── policy/
│       ├── schemas/
│       ├── services/
│       ├── worker/
│       ├── workload/
│       ├── config.py
│       ├── demo_seed.py
│       ├── domain.py
│       ├── main.py
│       └── security.py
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

Transitive Python 3.12 dependencies are locked in `uv.lock` (generated with `uv 0.6.14` and enforced in `Dockerfile` via `uv sync --frozen --no-dev`).

Using local `.venv` (pip):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Using `uv` (lock generation & frozen sync):

```powershell
# Regenerate uv.lock after updating pyproject.toml:
uv lock
# Sync exact locked runtime + dev dependencies:
uv sync --frozen --extra dev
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
- `GET /ready` — Database connectivity, active critical policy, and worker readiness (`503` if unavailable/degraded)
- `POST /api/v1/events` — Idempotent, sequence-aware event ingestion and auditing
- `GET /api/v1/calls` — Paginated, searchable, filterable call-session list
- `GET /api/v1/calls/{external_call_id}/audit` — Single-snapshot ordered call timeline and traceable findings
- `POST /api/v1/events/retry-failed` — Retry recoverable `FAILED` events
- `POST /api/v1/calls/{external_call_id}/reconcile` — Escalate an expired gap behind an evaluated prefix to `REVIEW` (`CTX-GAP-001`); `PREFIX_NOT_READY` otherwise
- `POST /api/v1/policies/evaluate` — Stateless evaluation against an active policy version
- `GET /api/v1/policies/versions` — List registered policy versions and config digests
- `GET /api/v1/metrics` — Throughput, `p50`/`p95`/`p99` latency, failure count, and queue depth. `accuracy`/`precision`/`recall`/`labeled_samples` are currently always `null`/`0` because no ingestion path supplies ground-truth labels; they are **not** operationally populated.
- `GET /api/v1/workers` — Per-worker heartbeat liveness, age, and staleness classification

---

## Running Automated Verification (< 3 Minutes)

```powershell
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe -m ruff check src tests
```
