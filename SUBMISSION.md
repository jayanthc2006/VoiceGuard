# Problem 4 – AI Voice Agent Safety & Invariant Verification

- **Candidate:** Jayanth Chinthala
- **Institution & Roll Identifier:** Vellore Institute of Technology, Vellore | 23BCE2005
- **GitHub Repository:** https://github.com/jayanthc2006/VoiceGuard
- **Target Commit Hash:** a0023bd508a4a7c334c4acc867dc354fd717b3e5

## 1. Problem Definition

Autonomous voice agents in customer-support and financial workflows risk PII/PCI leakage, prompt-injection compliance failures, unauthorized or cumulative financial tool calls, and out-of-order or duplicate events. Without continuous fail-closed auditing, violations may go undetected or be allowed during outages.

## 2. Solution Approach with Use Case

**User flow:** Authenticated producers send normalized events to `POST /api/v1/events`. Ingestion validates provenance, schema, timestamps, ordering and idempotency, persists events in PostgreSQL and performs synchronous fail-closed critical checks. Lease-based workers apply deterministic and contextual policies in per-call order and persist findings; operators inspect timelines, results and worker health in the React console.

**Trade-offs:** Synchronous critical checks provide immediate safety boundaries; asynchronous contextual analysis keeps ingestion responsive. PostgreSQL locks, leases and idempotency favor durable ordering and recovery over minimum latency. Synthetic `ALLOW`, `REVIEW` and `DENY` examples demonstrate outcomes without executing external tools.

## 3. User Interface Design

A React 19/TypeScript/Vite console provides API-backed Safety Overview, Call Audit Explorer and Audit Detail, Policy Registry, Workers & Queue Monitoring, and System Status views. It supports search, filters, pagination, timelines, findings, policy versions, and JSON inspection.

## 4. System Architecture & Technical Approach

Built with FastAPI, Uvicorn, Python 3.12 (`uv.lock`), PostgreSQL 17, SQLAlchemy 2, and Alembic. Deterministic critical rules (`DET-PII`, `DET-TOOL`, `DET-INJ`, `DET-COM`) are separated from contextual multi-turn analysis (`CTX-SEQ`, `CTX-GAP`). In asynchronous mode, ingestion performs critical checks while scalable `AuditWorker` replicas drain pending queues and record heartbeat liveness.

## 5. Invariants, Concurrency & Edge Conditions

- **Decision and lifecycle:** Severity is monotonic (`DENY > REVIEW > ALLOW`). Authorization remains `UNDECIDED` until the call is `ENDED`, all persisted events are evaluated, sequence continuity holds, and the final event is an evaluated `call_ended`.
- **Fail-closed policy integrity:** Unavailable critical evaluation or malformed policy configuration returns `DENY` with `CRITICAL_POLICY_UNAVAILABLE` or `CRITICAL_POLICY_CONFIG_INVALID`. Tool-list fields must be lists of non-empty strings; `enforce_tool_allowlist` must be a boolean. Autonomous `initiate_transfer` requires a finite positive transfer cap and inclusion in `sensitive_tools_requiring_verification`.
- **Idempotency and ordering:** Unique `(external_call_id, idempotency_key)` plus payload SHA-256 makes exact replays idempotent (`200`) and conflicting replays reject (`409`). Sequence-aware ingestion, terminal-call guards, contiguous-prefix evaluation, and gap reconciliation (`CTX-GAP-001`) protect ordering.
- **Concurrency:** PostgreSQL `FOR UPDATE SKIP LOCKED`, a partial unique index, and per-claim tokens/generations prevent concurrent or stale workers from owning the same active event; bounded retries support recovery.

## 6. Empirical Benchmarks & Performance Metrics

Environment: Windows 11, Python 3.12.10, PostgreSQL 17.12, Docker Desktop VM (16 vCPUs, ~7.58 GiB RAM), one API process, and 1–3 workers. Baseline: 100k calls/day (1.1574 calls/sec; 12 events/call). P95 is pooled HTTP-ingestion latency, not end-to-end call latency; ev/s is evaluated events/sec; req/s is HTTP requests/sec.

- **E1b:** 1.2001 calls/sec, 11.861 ev/s, P95 70.91 ms.
- **E2a:** 4.1474 calls/sec (4.0509 target), 48.056 ev/s, P95 125.65 ms.
- **E3 (10× burst):** target 11.5741 calls/sec not achieved; reached 5.4603 calls/sec (47.18%), 60 req/s, P95 1,318.73 ms.
- **Worker scaling:** N=2 was optimal; N=3 showed diminishing returns. E5a: 36.673 → 57.409 → 59.535 ev/s; E5b: 38.873 → 53.927 → 52.669 ev/s.
- **E6 short soak (~5 min):** 1,199/1,199 completed, 11.586 ev/s, P95 35.56 ms; not a 24-hour endurance test.
- **Quality and verification:** Across 45 formal benchmark runs, accuracy and macro-F1 were 1.0 with zero critical DENY→ALLOW misses. Persisted SQL invariants passed 308/308 across 44 E0a–E5b runs; E6's 7/7 checks were interactive, not persisted. Ruff passed; focused remediation tests: 123 passed; full SQLite suite: 275 passed, 18 PostgreSQL-gated skips; full PostgreSQL suite: 292 passed, 1 intentional destructive-downgrade skip. `git diff --check` passed.
- **Evaluator startup:** Integrated acceptance passed in 38.89 seconds (fresh isolated volume, cached image layers); distinct from historical cold-start and repeat runs.

## 7. Trade-Off Analysis & Scalability Limits

Single-process API ingestion saturates near 60 req/sec (~5.5 calls/sec), leaving the 10× target unmet; adding workers cannot resolve ingress saturation. Proposed remediation: multiple API replicas, PgBouncer transaction pooling, and shorter ingestion transactions.

An E5b anomaly (`249/250` operational invariants) resulted from a torn multi-query audit read and was fixed with one `LEFT OUTER JOIN` (`c859c82`) plus a SQLite WAL regression test. Raw benchmark artifacts remain outside Git. The evaluator stack is local-only and has no API authentication/RBAC.

## 8. AI Assistance Audit Log

Tools: ChatGPT (OpenAI) and Google Gemini through Antigravity. AI-generated benchmark scaffolding passed an unsupported `settings` argument to `QueueClaimer` and incorrectly unpacked `serialize_scenarios_jsonl()` as `(bytes, sha256)`. Tests exposed `TypeError` and `ValueError`; inspection of the actual API contracts led to corrections in the test helper. Revised harness tests (2), scoring tests (5), and Ruff passed.
