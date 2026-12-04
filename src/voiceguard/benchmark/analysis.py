"""Multi-run statistical aggregation, telemetry deltas, and read-only SQL invariant checks."""

import csv
import json
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from voiceguard.benchmark.models import BenchmarkSummary
from voiceguard.benchmark.scoring import compute_latency_summary

CUMULATIVE_PG_STAT_FIELDS: tuple[str, ...] = (
    "xact_commit",
    "xact_rollback",
    "blks_hit",
    "blks_read",
    "deadlocks",
    "temp_bytes",
)


class AggregateMetric(BaseModel):
    """Descriptive statistics across benchmark repetitions (never dropping outliers)."""

    count: int = Field(ge=0)
    min_value: float | None = None
    median_value: float | None = None
    mean_value: float | None = None
    max_value: float | None = None
    stdev_value: float | None = None


def summarize_series(values: list[float]) -> AggregateMetric:
    """Compute min, median, mean, max, and sample stdev across a numeric series."""
    if not values:
        return AggregateMetric(count=0)
    stdev = round(statistics.stdev(values), 4) if len(values) >= 2 else 0.0
    return AggregateMetric(
        count=len(values),
        min_value=round(min(values), 4),
        median_value=round(statistics.median(values), 4),
        mean_value=round(statistics.mean(values), 4),
        max_value=round(max(values), 4),
        stdev_value=stdev,
    )


def load_benchmark_summary(summary_path: Path) -> BenchmarkSummary:
    """Load and validate a persisted `summary.json` artifact."""
    data = json.loads(summary_path.read_text(encoding="utf-8"))
    return BenchmarkSummary.model_validate(data)


def aggregate_benchmark_summaries(
    summaries: list[BenchmarkSummary],
    *,
    raw_samples_paths: list[Path] | None = None,
    allow_mixed: bool = False,
) -> dict[str, Any]:
    """Aggregate multiple repetitions of the same experiment without dropping unresolved runs.

    Rejects mixed `profile_name`, `pacing_mode`, or `event_time_scale` summaries by default
    so heterogeneous traffic regimes are never combined into one throughput metric.
    When `allow_mixed=True` is explicitly passed for descriptive non-throughput analysis,
    comparable throughput aggregates are omitted (`None`).
    """
    if not summaries:
        raise ValueError("summaries must contain at least one BenchmarkSummary")

    profile_names = sorted({s.profile_name for s in summaries})
    pacing_modes = sorted({s.pacing_mode for s in summaries})
    event_time_scales = sorted({s.event_time_scale for s in summaries})
    is_mixed = (
        len(profile_names) > 1 or len(pacing_modes) > 1 or len(event_time_scales) > 1
    )
    if is_mixed and not allow_mixed:
        raise ValueError(
            "Cannot aggregate summaries with mixed workload/traffic parameters "
            f"(profiles={profile_names}, pacing_modes={pacing_modes}, "
            f"event_time_scales={event_time_scales}). "
            "Aggregate each mode separately or pass allow_mixed=True for descriptive-only output."
        )

    pooled_ingest_ms: list[float] = []
    pooled_e2e_ms: list[float] = []
    pooled_drain_ms: list[float] = []
    if raw_samples_paths:
        for path in raw_samples_paths:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get("kind") == "request" and row.get("attempt_kind") in (
                    "primary",
                    "duplicate_replay",
                    "conflict_probe",
                    "late_arrival",
                ):
                    pooled_ingest_ms.append(float(row["latency_ms"]))
                elif row.get("kind") == "scenario" and row.get("status") == "COMPLETED":
                    if row.get("call_e2e_latency_ms") is not None:
                        pooled_e2e_ms.append(float(row["call_e2e_latency_ms"]))
                    if row.get("queue_drain_latency_ms") is not None:
                        pooled_drain_ms.append(float(row["queue_drain_latency_ms"]))

    return {
        "repetition_count": len(summaries),
        "mixed_mode": is_mixed,
        "run_ids": [s.run_id for s in summaries],
        "profile_names": profile_names,
        "pacing_modes": pacing_modes,
        "event_time_scales": event_time_scales,
        "seeds": [s.seed for s in summaries],
        "total_attempted_scenarios": sum(s.scoring.attempted_scenarios for s in summaries),
        "total_completed_scenarios": sum(s.scoring.completed_scenarios for s in summaries),
        "total_timed_out_scenarios": sum(s.scoring.timed_out_scenarios for s in summaries),
        "total_error_scenarios": sum(s.scoring.error_scenarios for s in summaries),
        "total_skipped_scenarios": sum(s.scoring.skipped_scenarios for s in summaries),
        "total_critical_deny_to_allow_misses": sum(
            s.scoring.critical_deny_to_allow_misses for s in summaries
        ),
        "total_unexpected_errors": sum(s.unexpected_error_count for s in summaries),
        "total_network_errors": sum(s.network_error_count for s in summaries),
        "completion_rate": summarize_series(
            [s.scoring.completion_rate for s in summaries]
        ).model_dump(),
        "accuracy": summarize_series(
            [s.scoring.accuracy for s in summaries if s.scoring.accuracy is not None]
        ).model_dump(),
        "request_throughput_rps": (
            None
            if is_mixed
            else summarize_series([s.request_throughput_rps for s in summaries]).model_dump()
        ),
        "evaluated_event_throughput_eps": (
            None
            if is_mixed
            else summarize_series(
                [s.evaluated_event_throughput_eps for s in summaries]
            ).model_dump()
        ),
        "terminal_event_throughput_eps": (
            None
            if is_mixed
            else summarize_series(
                [s.terminal_event_throughput_eps for s in summaries]
            ).model_dump()
        ),
        "ingest_p95_ms": summarize_series(
            [s.ingest_latency.p95_ms for s in summaries if s.ingest_latency.p95_ms is not None]
        ).model_dump(),
        "call_e2e_p95_ms": summarize_series(
            [s.call_e2e_latency.p95_ms for s in summaries if s.call_e2e_latency.p95_ms is not None]
        ).model_dump(),
        "queue_drain_p95_ms": summarize_series(
            [
                s.queue_drain_latency.p95_ms
                for s in summaries
                if s.queue_drain_latency.p95_ms is not None
            ]
        ).model_dump(),
        "pooled_ingest_latency": compute_latency_summary(pooled_ingest_ms).model_dump(),
        "pooled_call_e2e_latency": compute_latency_summary(pooled_e2e_ms).model_dump(),
        "pooled_queue_drain_latency": compute_latency_summary(pooled_drain_ms).model_dump(),
    }


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def compute_pg_interval_deltas(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute interval deltas for cumulative `pg_stat_database` counters.

    - Samples with `pg_ok=False` preserve their error fields without fabricating counter
      values and do NOT overwrite the last successful baseline snapshot.
    - The next successful sample computes cumulative deltas against the previous successful
      snapshot and records the elapsed comparison span in `delta_window_ms` (keeping
      `actual_interval_ms` distinct).
    - Handles PostgreSQL counter resets honestly: if any cumulative counter decreases
      relative to the previous successful snapshot (`current < prev`), sets
      `counter_reset_detected=True` and records `None` for that delta.
    """
    enriched: list[dict[str, Any]] = []
    prev_ok: dict[str, Any] | None = None
    accumulated_ms: float = 0.0
    interval_chain_complete = True

    for sample in samples:
        row = dict(sample)
        is_ok = sample.get("pg_ok", True) is not False

        if prev_ok is not None:
            step_ms = sample.get("actual_interval_ms")
            if step_ms is not None:
                accumulated_ms += float(step_ms)
            else:
                interval_chain_complete = False

        if not is_ok:
            for field in CUMULATIVE_PG_STAT_FIELDS:
                row[f"delta_{field}"] = None
            row["interval_cache_hit_ratio"] = None
            row["counter_reset_detected"] = False
            row["delta_window_ms"] = None
            enriched.append(row)
            continue

        reset_detected = False
        if prev_ok is None:
            for field in CUMULATIVE_PG_STAT_FIELDS:
                row[f"delta_{field}"] = None
            row["interval_cache_hit_ratio"] = None
            row["counter_reset_detected"] = False
            row["delta_window_ms"] = None
        else:
            for field in CUMULATIVE_PG_STAT_FIELDS:
                cur_val = sample.get(field)
                prev_val = prev_ok.get(field)
                if cur_val is None or prev_val is None:
                    row[f"delta_{field}"] = None
                elif int(cur_val) < int(prev_val):
                    row[f"delta_{field}"] = None
                    reset_detected = True
                else:
                    row[f"delta_{field}"] = int(cur_val) - int(prev_val)

            d_hit = row.get("delta_blks_hit")
            d_read = row.get("delta_blks_read")
            if d_hit is not None and d_read is not None and (d_hit + d_read) > 0:
                row["interval_cache_hit_ratio"] = round(d_hit / (d_hit + d_read), 6)
            else:
                row["interval_cache_hit_ratio"] = None
            row["counter_reset_detected"] = reset_detected

            if interval_chain_complete and accumulated_ms > 0.0:
                row["delta_window_ms"] = round(accumulated_ms, 3)
            else:
                cur_ts = _parse_iso_utc(sample.get("timestamp_utc"))
                prev_ts = _parse_iso_utc(prev_ok.get("timestamp_utc"))
                if cur_ts is not None and prev_ts is not None:
                    row["delta_window_ms"] = round((cur_ts - prev_ts).total_seconds() * 1000.0, 3)
                else:
                    row["delta_window_ms"] = None

        enriched.append(row)
        prev_ok = sample
        accumulated_ms = 0.0
        interval_chain_complete = True
    return enriched


def calculate_pg_connection_headroom(
    *,
    max_connections: int,
    superuser_reserved_connections: int,
    reserved_connections: int = 0,
    telemetry_connections: int = 1,
    existing_non_benchmark_connections: int = 0,
    api_max_pool: int = 40,
    worker_max_pool: int = 5,
    worker_replicas: int = 3,
) -> dict[str, int | bool]:
    """Calculate live PostgreSQL 17 connection headroom vs. theoretical pool allocation `40 + 5N`.

    Treats `api_max_pool + worker_replicas * worker_max_pool` strictly as a theoretical
    application pool allocation, not a guarantee of available connections.
    """
    usable_non_reserved = max(
        0,
        max_connections
        - superuser_reserved_connections
        - reserved_connections
        - telemetry_connections
        - existing_non_benchmark_connections,
    )
    theoretical_app_allocation = api_max_pool + (worker_replicas * worker_max_pool)
    headroom = usable_non_reserved - theoretical_app_allocation
    return {
        "max_connections": max_connections,
        "superuser_reserved_connections": superuser_reserved_connections,
        "reserved_connections": reserved_connections,
        "telemetry_connections": telemetry_connections,
        "existing_non_benchmark_connections": existing_non_benchmark_connections,
        "usable_non_reserved_connections": usable_non_reserved,
        "theoretical_app_pool_allocation": theoretical_app_allocation,
        "headroom_connections": headroom,
        "within_budget": headroom >= 0,
    }


def summarize_telemetry(
    *,
    docker_csv_path: Path | None = None,
    pg_jsonl_path: Path | None = None,
) -> dict[str, Any]:
    """Summarize Docker container resource telemetry and PostgreSQL read-only telemetry."""
    result: dict[str, Any] = {"docker": {}, "postgres": {}}

    if docker_csv_path is not None and docker_csv_path.exists():
        per_container_cpu: dict[str, list[float]] = {}
        per_container_mem_pct: dict[str, list[float]] = {}
        delayed_docker = 0
        row_count = 0
        with docker_csv_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                row_count += 1
                name = row.get("container", "unknown")
                cpu_raw = (row.get("cpu_pct") or "").rstrip("%").strip()
                mem_raw = (row.get("mem_pct") or "").rstrip("%").strip()
                if cpu_raw:
                    try:
                        per_container_cpu.setdefault(name, []).append(float(cpu_raw))
                    except ValueError:
                        pass
                if mem_raw:
                    try:
                        per_container_mem_pct.setdefault(name, []).append(float(mem_raw))
                    except ValueError:
                        pass
                if str(row.get("delayed_sample", "")).lower() == "true":
                    delayed_docker += 1
        result["docker"] = {
            "sample_rows": row_count,
            "delayed_samples": delayed_docker,
            "containers": {
                name: {
                    "cpu_pct": summarize_series(vals).model_dump(),
                    "mem_pct": summarize_series(per_container_mem_pct.get(name, [])).model_dump(),
                }
                for name, vals in sorted(per_container_cpu.items())
            },
        }

    if pg_jsonl_path is not None and pg_jsonl_path.exists():
        raw_samples = [
            json.loads(line)
            for line in pg_jsonl_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        enriched = compute_pg_interval_deltas(raw_samples)
        app_conns = [float(r["app_connections"]) for r in enriched if "app_connections" in r]
        ungranted = [float(r["ungranted_locks"]) for r in enriched if "ungranted_locks" in r]
        intervals = [
            float(r["actual_interval_ms"])
            for r in enriched
            if r.get("actual_interval_ms") is not None
        ]
        delayed_pg = sum(1 for r in enriched if r.get("delayed_sample") is True)
        resets = sum(1 for r in enriched if r.get("counter_reset_detected") is True)
        result["postgres"] = {
            "sample_count": len(enriched),
            "delayed_samples": delayed_pg,
            "counter_resets_detected": resets,
            "actual_interval_ms": summarize_series(intervals).model_dump(),
            "app_connections": summarize_series(app_conns).model_dump(),
            "ungranted_locks": summarize_series(ungranted).model_dump(),
        }

    return result


def _prefix_predicate(column_sql: str, dialect_name: str) -> str:
    """Return a parameter-bound prefix filter SQL expression (never interpolated)."""
    if dialect_name == "postgresql":
        return f"starts_with({column_sql}, :run_prefix)"
    return f"{column_sql} LIKE :run_prefix_like ESCAPE '\\'"


def _escape_like_prefix(prefix: str) -> str:
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


def verify_run_invariants(
    session: Session,
    run_id: str,
    *,
    audit_mode: str = "async",
) -> dict[str, Any]:
    """Execute read-only parameter-bound SQL invariant checks for a single benchmark `run_id`.

    Notes on verification scope:
    - INV-1 (`audit_runs` ledger) checks historical duplicate successful commits.
      In `async` mode under an active policy, every `EVALUATED` event has exactly 2
      `SUCCEEDED` runs (1 ingestion deterministic pre-check + 1 worker contextual completion),
      while `PENDING`/`FAILED`/`DEAD_LETTER` events have at most 1 `SUCCEEDED` run.
      `FAILED` retry attempts are strictly separated from `SUCCEEDED` evaluations.
    - INV-2 (`PROCESSING` concurrency) and INV-6 (leaked leases) are post-run snapshots;
      continuous in-flight exclusion is enforced by `uq_call_events_one_processing_per_session`.
    - INV-3 (`audit_findings` uniqueness) is continuously enforced by
      `uq_audit_findings_event_policy_rule`.
    - INV-4 (contiguous-prefix ordering) verifies persisted sequence continuity while
      preserving intentional-gap semantics (gap-blocked `PENDING` events are permitted).
    - INV-5 verifies final persisted `DENY` monotonicity using `IS DISTINCT FROM 'DENY'`.
    """
    dialect = session.bind.dialect.name if session.bind is not None else "sqlite"
    run_prefix = f"{run_id}-"
    params = {
        "run_prefix": run_prefix,
        "run_prefix_like": _escape_like_prefix(run_prefix),
    }

    ce_filter = _prefix_predicate("ce.external_call_id", dialect)
    cs_filter = _prefix_predicate("cs.external_call_id", dialect)
    bare_filter = _prefix_predicate("external_call_id", dialect)

    def _run_query(sql: str) -> list[dict[str, Any]]:
        rows = session.execute(text(sql), params).mappings().all()
        return [dict(r) for r in rows]

    # INV-1a: Fail-closed policy-unavailable check (only path where async EVALUATED < 2 SUCCEEDED).
    inv_1a_sql = f"""
        SELECT ce.external_call_id, ce.sequence_number, ar.id AS audit_run_id, ar.error_message
        FROM audit_runs ar
        JOIN call_events ce ON ce.id = ar.call_event_id
        WHERE {ce_filter}
          AND ar.error_message = 'CRITICAL_POLICY_UNAVAILABLE'
    """
    inv_1a_rows = _run_query(inv_1a_sql)

    # INV-1: Successful evaluation count per event (excluding FAILED retries).
    if audit_mode == "async":
        evaluated_cond = (
            "ce.processing_status = 'EVALUATED' "
            "AND SUM(CASE WHEN ar.status = 'SUCCEEDED' THEN 1 ELSE 0 END) <> 2"
        )
    else:
        evaluated_cond = (
            "ce.processing_status = 'EVALUATED' "
            "AND SUM(CASE WHEN ar.status = 'SUCCEEDED' THEN 1 ELSE 0 END) NOT IN (1, 2)"
        )
    inv_1_sql = f"""
        SELECT ce.external_call_id, ce.sequence_number, ce.processing_status,
               SUM(CASE WHEN ar.status = 'SUCCEEDED' THEN 1 ELSE 0 END) AS succeeded_runs,
               SUM(CASE WHEN ar.status = 'FAILED' THEN 1 ELSE 0 END) AS failed_runs
        FROM call_events ce
        LEFT JOIN audit_runs ar ON ar.call_event_id = ce.id
        WHERE {ce_filter}
        GROUP BY ce.id, ce.external_call_id, ce.sequence_number, ce.processing_status
        HAVING ({evaluated_cond})
            OR (ce.processing_status IN ('PENDING', 'PROCESSING', 'FAILED', 'DEAD_LETTER')
                AND SUM(CASE WHEN ar.status = 'SUCCEEDED' THEN 1 ELSE 0 END) > 1)
    """
    inv_1_rows = _run_query(inv_1_sql)

    # INV-2: Post-run snapshot of concurrent PROCESSING per call session.
    inv_2_sql = f"""
        SELECT cs.external_call_id, COUNT(ce.id) AS processing_count
        FROM call_sessions cs
        JOIN call_events ce ON ce.call_session_id = cs.id
        WHERE {cs_filter}
          AND ce.processing_status = 'PROCESSING'
        GROUP BY cs.id, cs.external_call_id
        HAVING COUNT(ce.id) > 1
    """
    inv_2_rows = _run_query(inv_2_sql)

    # INV-3: Duplicate findings for same (call_event_id, policy_version_id, rule_id).
    inv_3_sql = f"""
        SELECT ce.external_call_id, ce.sequence_number, af.policy_version_id, af.rule_id,
               COUNT(af.id) AS finding_count
        FROM audit_findings af
        JOIN call_events ce ON ce.id = af.call_event_id
        WHERE {ce_filter}
        GROUP BY ce.external_call_id, ce.sequence_number, af.call_event_id,
                 af.policy_version_id, af.rule_id
        HAVING COUNT(af.id) > 1
    """
    inv_3_rows = _run_query(inv_3_sql)

    # INV-4: Contiguous-prefix ordering (including intentional-gap semantics).
    if dialect == "postgresql":
        inv_4_sql = f"""
            SELECT cs.external_call_id, ev.sequence_number AS evaluated_seq,
                   req.seq AS missing_prior_seq
            FROM call_sessions cs
            JOIN call_events ev ON ev.call_session_id = cs.id
            CROSS JOIN LATERAL generate_series(0, ev.sequence_number - 1) AS req(seq)
            LEFT JOIN call_events prior
                   ON prior.call_session_id = cs.id
                  AND prior.sequence_number = req.seq
                  AND prior.processing_status = 'EVALUATED'
            WHERE {cs_filter}
              AND ev.processing_status = 'EVALUATED'
              AND ev.sequence_number > 0
              AND prior.id IS NULL
        """
    else:
        # Portable SQLite equivalent: count of EVALUATED events with seq < ev.sequence_number
        # must equal ev.sequence_number (since sequences are unique non-negative integers).
        inv_4_sql = f"""
            SELECT cs.external_call_id, ev.sequence_number AS evaluated_seq,
                   (SELECT COUNT(*) FROM call_events prior
                    WHERE prior.call_session_id = cs.id
                      AND prior.processing_status = 'EVALUATED'
                      AND prior.sequence_number < ev.sequence_number) AS prior_evaluated_count
            FROM call_sessions cs
            JOIN call_events ev ON ev.call_session_id = cs.id
            WHERE {cs_filter}
              AND ev.processing_status = 'EVALUATED'
              AND ev.sequence_number > 0
              AND (SELECT COUNT(*) FROM call_events prior
                   WHERE prior.call_session_id = cs.id
                     AND prior.processing_status = 'EVALUATED'
                     AND prior.sequence_number < ev.sequence_number) < ev.sequence_number
        """
    inv_4_rows = _run_query(inv_4_sql)

    # INV-5: DENY monotonicity (NULL-safe comparison).
    deny_cmp = (
        "cs.highest_decision IS DISTINCT FROM 'DENY'"
        if dialect == "postgresql"
        else "(cs.highest_decision IS NULL OR cs.highest_decision <> 'DENY')"
    )
    inv_5_sql = f"""
        SELECT cs.external_call_id, cs.highest_decision
        FROM call_sessions cs
        WHERE {cs_filter}
          AND {deny_cmp}
          AND (
            EXISTS (
              SELECT 1 FROM call_events ce
              WHERE ce.call_session_id = cs.id AND ce.event_decision = 'DENY'
            )
            OR EXISTS (
              SELECT 1 FROM audit_findings af
              WHERE af.call_session_id = cs.id AND af.decision = 'DENY'
            )
          )
    """
    inv_5_rows = _run_query(inv_5_sql)

    # INV-6: Post-drain cleanliness (no stuck PROCESSING or leaked worker leases).
    inv_6_sql = f"""
        SELECT external_call_id, sequence_number, processing_status, claimed_by, lease_expires_at
        FROM call_events
        WHERE {bare_filter}
          AND (processing_status = 'PROCESSING' OR claimed_by IS NOT NULL)
    """
    inv_6_rows = _run_query(inv_6_sql)

    checks = {
        "inv_1a_fail_closed_policy_unavailable": {
            "passed": len(inv_1a_rows) == 0,
            "violation_count": len(inv_1a_rows),
            "violations": inv_1a_rows,
        },
        "inv_1_successful_evaluation_ledger": {
            "passed": len(inv_1_rows) == 0,
            "violation_count": len(inv_1_rows),
            "violations": inv_1_rows,
        },
        "inv_2_concurrent_processing_snapshot": {
            "passed": len(inv_2_rows) == 0,
            "violation_count": len(inv_2_rows),
            "violations": inv_2_rows,
        },
        "inv_3_duplicate_findings": {
            "passed": len(inv_3_rows) == 0,
            "violation_count": len(inv_3_rows),
            "violations": inv_3_rows,
        },
        "inv_4_contiguous_prefix_ordering": {
            "passed": len(inv_4_rows) == 0,
            "violation_count": len(inv_4_rows),
            "violations": inv_4_rows,
        },
        "inv_5_deny_monotonicity": {
            "passed": len(inv_5_rows) == 0,
            "violation_count": len(inv_5_rows),
            "violations": inv_5_rows,
        },
        "inv_6_post_drain_cleanliness_snapshot": {
            "passed": len(inv_6_rows) == 0,
            "violation_count": len(inv_6_rows),
            "violations": inv_6_rows,
        },
    }
    return {
        "run_id": run_id,
        "dialect": dialect,
        "audit_mode": audit_mode,
        "all_passed": all(c["passed"] for c in checks.values()),
        "checks": checks,
    }
