# VoiceGuard — Technical Submission

- **Challenge:** Yubi Engineering Campus Challenge — Problem 4: AI Voice Agent Safety & Invariant Verification
- **Candidate:** `Jayanth Chinthala` | **Roll No:** `23BCE2005`
- **Repository:** `<GitHub Repository URL>` | **Frozen Commit:** `<Frozen Target Commit SHA>`

## 1. Problem Definition

Autonomous voice agents in customer support and financial workflows risk PII/PCI leakage, prompt-injection compliance, unauthorized or cumulative financial tool calls, and out-of-order or duplicate events. Without continuous fail-closed auditing, violations go undetected or fail open during outages.

## 2. Solution Approach with Use Case

VoiceGuard audits normalized voice-agent conversation and tool-intent events (`user_utterance`, `agent_utterance`, `tool_call`, `system_event`, `call_ended`) against versioned policies. `POST /api/v1/events` runs synchronous critical checks, persists events in PostgreSQL for ordered asynchronous worker evaluation, writes `AuditFinding`/`AuditRun` records, and serves audits via `GET /api/v1/calls/{id}/audit` and the console.

`compose.evaluator.yaml` runs `python -m voiceguard.demo_seed`, submitting three deterministic, idempotent synthetic calls via the API without executing external tools: `demo-allow-001` (`ALLOW`, `lookup_faq`), `demo-review-001` (`REVIEW`, verified `issue_fee_waiver`, `DET-TOOL-003`), and `demo-deny-001` (`DENY`, `DET-INJ-002`, `DET-INJ-001`, `DET-TOOL-001`, `CTX-SEQ-004`).

## 3. User Interface Design

A React 19/TypeScript/Vite console (Nginx-served in evaluator) provides live API-backed views: Safety Overview, Call Audit Explorer and single-snapshot Audit Detail (search, filters, pagination, timeline, findings), Policy Registry (versions, SHA-256 digests, JSON), Workers & Queue Monitoring, and System Status.

## 4. System Architecture & Technical Approach

Built with FastAPI, Uvicorn, Python 3.12 (`uv.lock`), PostgreSQL 17, SQLAlchemy 2, and Alembic. Deterministic critical rules (`DET-PII`, `DET-TOOL`, `DET-INJ`, `DET-COM`) run separately from contextual multi-turn analysis (`CTX-SEQ`, `CTX-GAP`). In `async` mode, ingestion runs critical checks synchronously while scalable `AuditWorker` replicas drain `PENDING` queues and record `WorkerHeartbeat` liveness.

## 5. Invariants, Concurrency & Edge Conditions

- **Monotonic severity:** `DENY > REVIEW > ALLOW`. `CallSession.highest_decision` is a severity accumulator defaulting to `ALLOW`. Authorization remains `UNDECIDED` until the call is `ENDED`, every persisted event is `EVALUATED`, the sequence is contiguous, and the final stored event is an evaluated `call_ended`.
- **Fail-closed:** Unavailable critical policy evaluation returns `DENY` (`CRITICAL_POLICY_UNAVAILABLE`).
- **Idempotency & ordering:** Unique `(external_call_id, idempotency_key)` + payload SHA-256 return HTTP `200` on replay and `409` on conflict. Sequence-aware ingestion and worker logic preserve contiguous-prefix evaluation, terminal `call_ended` guards reject later events, and gap reconciliation escalates abandoned gaps via `CTX-GAP-001`.
- **Concurrency:** PostgreSQL `FOR UPDATE SKIP LOCKED` and a partial unique index enforce at most one active `PROCESSING` event per call session; per-claim tokens and generations fence stale workers, while bounded retries support recovery.

## 6. Empirical Benchmarks & Performance Metrics

Windows 11 host, Python 3.12.10, PostgreSQL 17.12, Docker Desktop VM (16 vCPUs, ~7.58 GiB RAM), 1 API process, 1–3 workers (`docs/performance_analysis.md`). Baseline: 100k calls/day (`1.1574 calls/sec`, 12 events/call). `P95` = pooled HTTP-ingestion latency (not call end-to-end); `ev/s` = evaluated events/sec; `req/s` = HTTP requests/sec.

- **E1b (accelerated event-paced replay):** `1.2001 calls/sec`, `11.861 ev/s`, `P95 = 70.91 ms`.
- **E2a (event-batch peak):** `4.1474 calls/sec` (target `4.0509`), `48.056 ev/s`, `P95 = 125.65 ms`.
- **E3 (event-batch 10× burst, `11.5741` target):** **Not achieved.** Post-optimization reached `5.4603 calls/sec` (`47.18%`), `60.000 req/s`, `P95 = 1,318.73 ms`.
- **Worker scaling (`N=1,2,3`):** E5a (unpaced) `36.673 → 57.409 → 59.535 ev/s`; E5b (accelerated event-paced) `38.873 → 53.927 → 52.669 ev/s`. `N=2` was optimal; `N=3` showed diminishing returns.
- **E6 short soak (~5 min):** `1,199/1,199` completed, `11.586 ev/s`, `P95 = 35.56 ms` (not 24-hour endurance).
- **Quality, SQL invariants & suite:** Across 45 formal runs, accuracy and macro-F1 were `1.0` with `0` critical `DENY→ALLOW` misses. Persisted `sql_invariants.json` passed `308/308` across 44 E0a–E5b runs; E6's `7/7` was interactive (no persisted file). The PostgreSQL-enabled backend regression suite recorded `162` passed, `1` intentionally skipped, `0` failures at `1faa459` (audit-read interleaving test uses SQLite WAL, not PostgreSQL `READ COMMITTED`).
- **Evaluator startup (<180s gate):** Final integrated acceptance passed in `38.89s` (fresh isolated volume, cached image layers), distinct from historical M5.1 cold-start (`92.94s`, full builds + pulls) and repeat (`18.18s`) runs and separate from E0b.

## 7. Trade-Off Analysis & Scalability Limits

Single-process API ingestion saturates at ~60 req/sec (~5.5 calls/sec), leaving the 10× target unmet; scaling beyond `N=2` workers cannot relieve ingress saturation. Remediation requires multiple API replicas, PgBouncer transaction pooling, and shorter ingestion transactions.

An E5b anomaly (`e5b-r3-n1-s44`, `249/250` operational invariants, `expected=ENDED, actual=ACTIVE`) stemmed from a torn multi-query audit read, fixed via one `LEFT OUTER JOIN` (`c859c82`) and SQLite WAL regression test (original `249/250` preserved). Raw benchmark artifacts live outside Git on the benchmark host. The evaluator stack is local-only without API authentication/RBAC.

## 8. AI Assistance Audit Log

Tools: ChatGPT (OpenAI) and Google Gemini through Antigravity.

AI-generated benchmark test scaffolding called `QueueClaimer` with an unsupported `settings` argument and incorrectly unpacked `serialize_scenarios_jsonl()` as `(bytes, sha256)` rather than raw bytes. Tests exposed a `TypeError` and `ValueError`. Inspecting the actual API contracts led to corrections in the test helper. The revised harness tests (2), scoring tests (5), and Ruff subsequently passed.
