"""Async HTTP load generator, /audit drain poller, and artifact writer for M3.2."""

import asyncio
import copy
import json
import os
import platform
import random
import tempfile
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from voiceguard.benchmark.fault_harness import FaultInjectingPolicyCoordinator
from voiceguard.benchmark.models import (
    BenchmarkConfig,
    BenchmarkSummary,
    RequestSample,
    ScenarioOutcome,
    SystemMetricsSnapshot,
)
from voiceguard.benchmark.scoring import compute_latency_summary, score_outcomes
from voiceguard.domain import Decision, EventType, ProcessingStatus
from voiceguard.schemas.events import CallAuditResponse, EventIngestResponse, ReconcileResponse
from voiceguard.schemas.health import ReadinessResponse
from voiceguard.schemas.metrics import ObservabilityMetricsResponse
from voiceguard.security import build_producer_headers
from voiceguard.workload import (
    GroundTruthScenario,
    MaterializedEventRequest,
    WorkloadDatasetManifest,
    WorkloadProfile,
    build_dataset,
    get_profile,
    load_dataset,
    materialize_scenario_requests,
)

TERMINAL_STATUSES: frozenset[ProcessingStatus] = frozenset(
    {ProcessingStatus.EVALUATED, ProcessingStatus.DEAD_LETTER}
)
INGESTION_ATTEMPT_KINDS: frozenset[str] = frozenset(
    {"primary", "duplicate_replay", "conflict_probe", "late_arrival"}
)


CLIENT_KEEPALIVE_EXPIRY_SECONDS: float = 2.0
MAX_EVENT_POST_ATTEMPTS: int = 2
TRANSPORT_RETRY_BACKOFF_SECONDS: float = 0.1
TRANSIENT_TRANSPORT_ERRORS: tuple[type[Exception], ...] = (
    httpx.RemoteProtocolError,
    httpx.ReadError,
)


def build_httpx_limits(max_concurrency: int) -> httpx.Limits:
    """Build explicit httpx connection pool limits sized for configured concurrency.

    `keepalive_expiry` (2.0s) is deliberately below Uvicorn's 5s server keep-alive timeout so
    the client retires idle sockets before the server closes them.
    """
    return httpx.Limits(
        max_connections=max(100, max_concurrency),
        max_keepalive_connections=max(20, max_concurrency),
        keepalive_expiry=CLIENT_KEEPALIVE_EXPIRY_SECONDS,
    )


def generate_run_id() -> str:
    """Create a short, unique run identifier leaving ample headroom under 128-char call IDs."""
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"bm-{stamp}-{uuid.uuid4().hex[:6]}"


def _mutate_payload_for_conflict(event_type: EventType, payload: dict[str, Any]) -> dict[str, Any]:
    """Return a schema-valid mutated copy of `payload` that triggers HTTP 409 (never 422)."""
    mutated = copy.deepcopy(payload)
    if event_type in (EventType.USER_UTTERANCE, EventType.AGENT_UTTERANCE):
        base_text = str(mutated.get("text", "conflict"))
        mutated["text"] = f"{base_text} [idempotency-conflict-probe]"
    elif event_type == EventType.TOOL_CALL:
        args = mutated.get("arguments")
        if isinstance(args, dict):
            args = dict(args)
        else:
            args = {}
        args["_conflict_probe"] = True
        mutated["arguments"] = args
    else:
        mutated["_conflict_probe"] = True
    return mutated


def _scenario_has_faults(scenario: GroundTruthScenario) -> bool:
    return any(
        ev.fault is not None and ev.fault.failure_kind is not None and ev.fault.fail_attempts > 0
        for ev in scenario.events
    )


def _scenario_has_omitted_gap(scenario: GroundTruthScenario) -> bool:
    return any(ev.delivery.omit_from_delivery for ev in scenario.events)


def _build_monotonic_submission_offsets_ms(
    items: list[MaterializedEventRequest],
) -> list[float]:
    """Build deterministic monotonic submission offsets ordered by delivery_rank.

    Preserves each event's `occurred_at` and `sequence_number` untouched; only determines
    when the load generator dispatches the HTTP request in paced mode.
    """
    offsets: list[float] = []
    prev_ms = 0.0
    for idx, item in enumerate(items):
        candidate = float(item.spec.relative_offset_ms)
        if item.spec.delivery.late_arrival_delay_ms is not None:
            candidate += float(item.spec.delivery.late_arrival_delay_ms)
        if idx > 0 and candidate < prev_ms:
            candidate = prev_ms + 1.0
        offsets.append(candidate)
        prev_ms = candidate
    return offsets


async def wait_for_api_ready(
    client: httpx.AsyncClient,
    *,
    timeout_seconds: float = 30.0,
    poll_interval_seconds: float = 0.5,
) -> ReadinessResponse:
    """Poll `GET /ready` until database, critical policy, and async workers are ready."""
    deadline = time.monotonic() + timeout_seconds
    last_error = "no response received"
    while True:
        try:
            resp = await client.get("/ready")
            if resp.status_code == 200:
                parsed = ReadinessResponse.model_validate(resp.json())
                worker_ok = parsed.audit_mode != "async" or parsed.worker_ready is True
                if (
                    parsed.status == "ready"
                    and parsed.database_ready
                    and parsed.critical_policy_ready
                    and worker_ok
                ):
                    return parsed
                last_error = (
                    f"status={parsed.status}, db={parsed.database_ready}, "
                    f"policy={parsed.critical_policy_ready}, mode={parsed.audit_mode}, "
                    f"worker_ready={parsed.worker_ready}"
                )
            else:
                last_error = f"HTTP {resp.status_code}"
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"

        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"VoiceGuard API did not become ready within {timeout_seconds:.1f}s "
                f"(last status: {last_error})"
            )
        await asyncio.sleep(poll_interval_seconds)


async def fetch_system_metrics_snapshot(
    client: httpx.AsyncClient,
) -> SystemMetricsSnapshot | None:
    """Capture aggregate, non-isolated context from `GET /ready` and `GET /api/v1/metrics`."""
    captured_at = datetime.now(UTC).isoformat()
    ready_data: ReadinessResponse | None = None
    metrics_data: ObservabilityMetricsResponse | None = None
    try:
        r_ready = await client.get("/ready")
        if r_ready.status_code == 200:
            ready_data = ReadinessResponse.model_validate(r_ready.json())
    except Exception:
        ready_data = None

    try:
        r_metrics = await client.get("/api/v1/metrics")
        if r_metrics.status_code == 200:
            metrics_data = ObservabilityMetricsResponse.model_validate(r_metrics.json())
    except Exception:
        metrics_data = None

    if ready_data is None and metrics_data is None:
        return None

    return SystemMetricsSnapshot(
        captured_at_utc=captured_at,
        ready_status=ready_data.status if ready_data else None,
        audit_mode=ready_data.audit_mode if ready_data else None,
        worker_ready=ready_data.worker_ready if ready_data else None,
        active_workers=(
            metrics_data.active_workers
            if metrics_data is not None
            else (ready_data.active_workers if ready_data else 0)
        ),
        total_events=metrics_data.total_events if metrics_data else None,
        evaluated_events=metrics_data.evaluated_events if metrics_data else None,
        failed_events=metrics_data.failed_events if metrics_data else None,
        pending_queue_depth=metrics_data.pending_queue_depth if metrics_data else None,
        processing_events=metrics_data.processing_events if metrics_data else None,
        retry_scheduled_events=metrics_data.retry_scheduled_events if metrics_data else None,
        dead_letter_events=metrics_data.dead_letter_events if metrics_data else None,
        total_retries_attempted=metrics_data.total_retries_attempted if metrics_data else None,
        policy_eval_latency_ms_p50=metrics_data.latency_ms_p50 if metrics_data else None,
        policy_eval_latency_ms_p95=metrics_data.latency_ms_p95 if metrics_data else None,
        policy_eval_latency_ms_p99=metrics_data.latency_ms_p99 if metrics_data else None,
    )


@dataclass
class _ScenarioRunState:
    scenario: GroundTruthScenario
    external_call_id: str
    delivered_sequences: list[int] = field(default_factory=list)
    first_submit_perf: float | None = None
    last_submit_perf: float | None = None
    event_submit_perf: dict[int, float] = field(default_factory=dict)
    event_eval_latency_ms: dict[int, float] = field(default_factory=dict)
    actual_replay_count: int = 0
    actual_conflict_count: int = 0
    reconcile_status: str | None = None
    reconcile_attempted: bool = False
    reconcile_ready_perf: float | None = None
    ingestion_error: str | None = None
    transport_incomplete_seq: int | None = None
    unsubmitted_event_count: int = 0
    terminal_perf: float | None = None
    last_audit: CallAuditResponse | None = None


class BenchmarkRunner:
    """Async benchmark harness executing M3.1 workloads against VoiceGuard HTTP APIs."""

    def __init__(
        self,
        config: BenchmarkConfig,
        *,
        client: httpx.AsyncClient | None = None,
        fault_coordinator: FaultInjectingPolicyCoordinator | None = None,
    ) -> None:
        self.config = config
        self._injected_client = client
        self._fault_coordinator = fault_coordinator
        self.run_id = config.run_id or generate_run_id()

    def _load_workload(
        self,
    ) -> tuple[WorkloadDatasetManifest, list[GroundTruthScenario], WorkloadProfile | None]:
        if self.config.dataset_dir is not None:
            manifest, scenarios = load_dataset(Path(self.config.dataset_dir))
            profile: WorkloadProfile | None = None
            try:
                profile = get_profile(manifest.profile_name)
            except KeyError:
                profile = None
            return manifest, scenarios, profile

        profile_name = self.config.profile_name or "quick_smoke"
        profile = get_profile(profile_name)
        seed = self.config.seed if self.config.seed is not None else profile.seed
        manifest, scenarios = build_dataset(profile, seed=seed)
        return manifest, scenarios, profile

    async def run(self) -> tuple[BenchmarkSummary, Path]:
        """Execute the configured benchmark, write artifacts, and return (summary, output_dir)."""
        manifest, scenarios, profile = self._load_workload()
        started_at_utc = datetime.now(UTC).isoformat()
        run_start_perf = time.perf_counter()

        fault_active = self.config.fault_harness_active or self._fault_coordinator is not None

        owns_client = self._injected_client is None
        client = self._injected_client or httpx.AsyncClient(
            base_url=self.config.base_url.rstrip("/"),
            timeout=httpx.Timeout(self.config.request_timeout_seconds),
            limits=build_httpx_limits(self.config.max_concurrency),
        )

        request_samples: list[RequestSample] = []
        outcomes: list[ScenarioOutcome] = []
        peak_queue_depth: int | None = None

        try:
            if self.config.wait_ready_seconds > 0:
                await wait_for_api_ready(
                    client,
                    timeout_seconds=self.config.wait_ready_seconds,
                    poll_interval_seconds=min(0.5, self.config.poll_interval_ms / 1000.0),
                )

            system_start = await fetch_system_metrics_snapshot(client)
            if system_start is not None and system_start.pending_queue_depth is not None:
                peak_queue_depth = system_start.pending_queue_depth

            active_states: dict[str, _ScenarioRunState] = {}
            skipped_outcomes: list[ScenarioOutcome] = []
            runnable_scenarios: list[GroundTruthScenario] = []

            for scenario in scenarios:
                external_call_id = f"{self.run_id}-{scenario.scenario_id}"
                if _scenario_has_faults(scenario) and not fault_active:
                    skipped_outcomes.append(
                        ScenarioOutcome(
                            run_id=self.run_id,
                            scenario_id=scenario.scenario_id,
                            canonical_template_id=scenario.canonical_template_id,
                            semantic_category=scenario.semantic_category.value,
                            external_call_id=external_call_id,
                            status="SKIPPED_FAULT_HARNESS",
                            expected_decision=scenario.expected_final_decision,
                            expected_findings_multiset=[
                                (f.rule_id, f.decision.value) for f in scenario.expected_findings
                            ],
                            expected_replay_count=(
                                scenario.expected_operational.expected_idempotent_replay_count
                            ),
                            expected_conflict_count=(
                                scenario.expected_operational.expected_http_conflict_count
                            ),
                        )
                    )
                    continue
                if _scenario_has_faults(scenario) and self._fault_coordinator is not None:
                    self._fault_coordinator.register_scenario_faults(scenario, external_call_id)
                runnable_scenarios.append(scenario)

            # Build deterministic call arrival delays for paced mode.
            arrival_delays_sec: list[float] = [0.0] * len(runnable_scenarios)
            if (
                self.config.pacing_mode == "paced"
                and profile is not None
                and profile.calls_per_sec > 0
            ):
                rng = random.Random(manifest.seed)
                cumulative = 0.0
                for idx in range(len(runnable_scenarios)):
                    if idx > 0:
                        cumulative += rng.expovariate(profile.calls_per_sec)
                    arrival_delays_sec[idx] = cumulative

            semaphore = asyncio.Semaphore(self.config.max_concurrency)
            ingest_start_perf = time.perf_counter()

            async def _submit_scenario(
                scenario: GroundTruthScenario,
                arrival_delay_sec: float,
            ) -> None:
                if arrival_delay_sec > 0.0:
                    await asyncio.sleep(arrival_delay_sec)

                external_call_id = f"{self.run_id}-{scenario.scenario_id}"
                state = _ScenarioRunState(
                    scenario=scenario,
                    external_call_id=external_call_id,
                )
                active_states[scenario.scenario_id] = state

                async with semaphore:
                    items = materialize_scenario_requests(scenario, run_id=self.run_id)
                    state.delivered_sequences = [item.spec.sequence_number for item in items]
                    offsets_ms = _build_monotonic_submission_offsets_ms(items)

                    prev_offset_ms = 0.0
                    for item, offset_ms in zip(items, offsets_ms, strict=True):
                        if self.config.pacing_mode == "paced" and self.config.event_time_scale > 0:
                            delta_ms = max(0.0, offset_ms - prev_offset_ms)
                            if delta_ms > 0.0:
                                await asyncio.sleep(
                                    (delta_ms * self.config.event_time_scale) / 1000.0
                                )
                        prev_offset_ms = offset_ms

                        body = item.request.model_dump(mode="json")
                        event_ok = await self._send_event_request(
                            client=client,
                            state=state,
                            seq=item.spec.sequence_number,
                            body=body,
                            attempt_kind="primary",
                            expected_conflict=False,
                            run_start_perf=run_start_perf,
                            request_samples=request_samples,
                        )

                        if event_ok:
                            for _ in range(item.spec.delivery.duplicate_replays):
                                event_ok = await self._send_event_request(
                                    client=client,
                                    state=state,
                                    seq=item.spec.sequence_number,
                                    body=body,
                                    attempt_kind="duplicate_replay",
                                    expected_conflict=False,
                                    run_start_perf=run_start_perf,
                                    request_samples=request_samples,
                                )
                                if not event_ok:
                                    break

                        if event_ok and item.spec.delivery.inject_idempotency_conflict:
                            conflict_body = dict(body)
                            conflict_body["payload"] = _mutate_payload_for_conflict(
                                item.spec.event_type,
                                item.spec.payload,
                            )
                            event_ok = await self._send_event_request(
                                client=client,
                                state=state,
                                seq=item.spec.sequence_number,
                                body=conflict_body,
                                attempt_kind="conflict_probe",
                                expected_conflict=True,
                                run_start_perf=run_start_perf,
                                request_samples=request_samples,
                            )

                        if not event_ok:
                            # Sequence integrity: never submit later events for this call after
                            # an unrecoverable transport failure (would create a silent gap).
                            # Other independent calls continue unaffected.
                            state.unsubmitted_event_count = (
                                len(items)
                                - state.delivered_sequences.index(item.spec.sequence_number)
                                - 1
                            )
                            break

            await asyncio.gather(
                *[
                    _submit_scenario(sc, delay)
                    for sc, delay in zip(runnable_scenarios, arrival_delays_sec, strict=True)
                ]
            )
            ingest_end_perf = time.perf_counter()

            # Poll /audit for active scenarios until all reach terminal state or drain timeout.
            drain_start_perf = time.perf_counter()
            peak_queue_depth = await self._drain_scenarios(
                client=client,
                active_states=active_states,
                run_start_perf=run_start_perf,
                request_samples=request_samples,
                initial_peak_queue_depth=peak_queue_depth,
            )
            drain_end_perf = time.perf_counter()

            system_end = await fetch_system_metrics_snapshot(client)
            if system_end is not None and system_end.pending_queue_depth is not None:
                if peak_queue_depth is None:
                    peak_queue_depth = system_end.pending_queue_depth
                else:
                    peak_queue_depth = max(peak_queue_depth, system_end.pending_queue_depth)

            for sc in runnable_scenarios:
                state = active_states[sc.scenario_id]
                outcomes.append(self._finalize_scenario_outcome(state))
            outcomes.extend(skipped_outcomes)

            total_run_duration_sec = max(1e-6, time.perf_counter() - run_start_perf)
            ingestion_duration_sec = max(1e-6, ingest_end_perf - ingest_start_perf)
            drain_duration_sec = max(0.0, drain_end_perf - drain_start_perf)

            summary = self._build_summary(
                manifest=manifest,
                started_at_utc=started_at_utc,
                completed_at_utc=datetime.now(UTC).isoformat(),
                fault_active=fault_active,
                system_start=system_start,
                system_end=system_end,
                peak_queue_depth=peak_queue_depth,
                ingestion_duration_sec=ingestion_duration_sec,
                drain_duration_sec=drain_duration_sec,
                total_run_duration_sec=total_run_duration_sec,
                request_samples=request_samples,
                outcomes=outcomes,
            )

            output_dir = self._resolve_output_dir()
            self._write_artifacts(output_dir, summary, request_samples, outcomes)
            return summary, output_dir
        finally:
            if owns_client:
                await client.aclose()

    async def _send_event_request(
        self,
        *,
        client: httpx.AsyncClient,
        state: _ScenarioRunState,
        seq: int,
        body: dict[str, Any],
        attempt_kind: str,
        expected_conflict: bool,
        run_start_perf: float,
        request_samples: list[RequestSample],
    ) -> bool:
        """Send one logical event request; return False only if it is transport-incomplete."""
        t0 = time.perf_counter()
        if attempt_kind == "primary":
            if state.first_submit_perf is None:
                state.first_submit_perf = t0
            state.last_submit_perf = t0
            state.event_submit_perf[seq] = t0

        http_status: int | None = None
        idempotent_replay: bool | None = None
        error_text: str | None = None

        # Serialize once so every attempt sends byte-identical content (same idempotency key,
        # same payload). The server treats (external_call_id, idempotency_key, payload hash)
        # as an idempotent replay (HTTP 200, idempotent_replay=True), never a duplicate event.
        content = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        raw_event_type = body.get("event_type")
        raw_payload = body.get("payload")
        if isinstance(raw_event_type, str) and isinstance(raw_payload, dict):
            try:
                headers.update(
                    build_producer_headers(
                        EventType(raw_event_type),
                        raw_payload,
                        voice_gateway_token=os.environ.get("VOICEGUARD_VOICE_GATEWAY_TOKEN"),
                        identity_verifier_token=os.environ.get(
                            "VOICEGUARD_IDENTITY_VERIFIER_TOKEN"
                        ),
                        tool_runner_token=os.environ.get("VOICEGUARD_TOOL_RUNNER_TOKEN"),
                    )
                )
            except ValueError:
                pass

        attempts = 0
        original_transport_error: str | None = None
        transport_outcome = "NO_TRANSPORT_FAILURE"
        transport_ok = True
        resp: httpx.Response | None = None
        elapsed_ms = 0.0

        while True:
            attempts += 1
            try:
                resp = await client.post("/api/v1/events", content=content, headers=headers)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if original_transport_error is not None:
                    transport_outcome = "RECOVERED_AFTER_RETRY"
                break
            except TRANSIENT_TRANSPORT_ERRORS as exc:
                err = f"{type(exc).__name__}: {exc}"
                if original_transport_error is None:
                    original_transport_error = err
                if attempts < MAX_EVENT_POST_ATTEMPTS:
                    await asyncio.sleep(TRANSPORT_RETRY_BACKOFF_SECONDS)
                    continue
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                error_text = f"TRANSPORT_INCOMPLETE after {attempts} attempts: {err}"
                transport_outcome = "TRANSPORT_INCOMPLETE"
                transport_ok = False
                state.ingestion_error = state.ingestion_error or error_text
                state.transport_incomplete_seq = seq
                break
            except Exception as exc:
                # Non-transient failures (timeouts, connect errors, etc.) are never retried.
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                error_text = f"{type(exc).__name__}: {exc}"
                if state.ingestion_error is None:
                    state.ingestion_error = error_text
                break

        if resp is not None:
            http_status = resp.status_code
            if resp.status_code in (200, 201):
                parsed = EventIngestResponse.model_validate(resp.json())
                idempotent_replay = parsed.idempotent_replay
                # A primary request recovered by retry may legitimately come back as a replay
                # (first attempt persisted before the connection dropped); that is a transport
                # artifact, not a scenario-defined duplicate replay.
                retry_artifact = attempt_kind == "primary" and attempts > 1
                if parsed.idempotent_replay and not retry_artifact:
                    state.actual_replay_count += 1
            elif resp.status_code == 409:
                if expected_conflict:
                    state.actual_conflict_count += 1
                else:
                    error_text = f"Unexpected HTTP 409: {resp.text[:200]}"
                    if state.ingestion_error is None:
                        state.ingestion_error = error_text
            else:
                error_text = f"HTTP {resp.status_code}: {resp.text[:200]}"
                if state.ingestion_error is None:
                    state.ingestion_error = error_text

        request_samples.append(
            RequestSample(
                run_id=self.run_id,
                scenario_id=state.scenario.scenario_id,
                external_call_id=state.external_call_id,
                sequence_number=seq,
                attempt_kind=attempt_kind,  # type: ignore[arg-type]
                http_status=http_status,
                latency_ms=round(elapsed_ms, 3),
                idempotent_replay=idempotent_replay,
                expected_conflict=expected_conflict,
                error=error_text,
                submitted_offset_ms=round((t0 - run_start_perf) * 1000.0, 3),
                attempts=attempts,
                transport_retries=attempts - 1,
                successful_transport_retries=(
                    1 if transport_outcome == "RECOVERED_AFTER_RETRY" else 0
                ),
                original_transport_error=original_transport_error,
                transport_outcome=transport_outcome,  # type: ignore[arg-type]
            )
        )
        return transport_ok

    async def _drain_scenarios(
        self,
        *,
        client: httpx.AsyncClient,
        active_states: dict[str, _ScenarioRunState],
        run_start_perf: float,
        request_samples: list[RequestSample],
        initial_peak_queue_depth: int | None,
    ) -> int | None:
        pending_ids = [sid for sid, st in active_states.items() if st.ingestion_error is None]
        deadline = time.monotonic() + self.config.drain_timeout_seconds
        poll_interval_sec = self.config.poll_interval_ms / 1000.0
        peak_queue = initial_peak_queue_depth
        poll_cycle = 0

        while pending_ids and time.monotonic() < deadline:
            poll_cycle += 1
            next_pending: list[str] = []

            for sid in pending_ids:
                state = active_states[sid]
                audit = await self._fetch_audit(client, state.external_call_id)
                if audit is None:
                    next_pending.append(sid)
                    continue

                now_perf = time.perf_counter()
                state.last_audit = audit
                for ev in audit.events:
                    if (
                        ev.processing_status in TERMINAL_STATUSES
                        and ev.sequence_number not in state.event_eval_latency_ms
                        and ev.sequence_number in state.event_submit_perf
                    ):
                        state.event_eval_latency_ms[ev.sequence_number] = round(
                            (now_perf - state.event_submit_perf[ev.sequence_number]) * 1000.0,
                            3,
                        )

                if self._is_scenario_ready_for_terminal(state, audit):
                    if _scenario_has_omitted_gap(state.scenario) and not state.reconcile_attempted:
                        if state.reconcile_ready_perf is None:
                            state.reconcile_ready_perf = now_perf
                        elapsed_wait = now_perf - state.reconcile_ready_perf
                        if elapsed_wait < self.config.reconcile_wait_seconds:
                            next_pending.append(sid)
                            continue
                        await self._trigger_reconcile(
                            client=client,
                            state=state,
                            run_start_perf=run_start_perf,
                            request_samples=request_samples,
                        )
                        refreshed = await self._fetch_audit(client, state.external_call_id)
                        if refreshed is not None:
                            state.last_audit = refreshed
                    state.terminal_perf = time.perf_counter()
                else:
                    next_pending.append(sid)

            if poll_cycle % 5 == 0:
                snap = await fetch_system_metrics_snapshot(client)
                if snap is not None and snap.pending_queue_depth is not None:
                    peak_queue = (
                        snap.pending_queue_depth
                        if peak_queue is None
                        else max(peak_queue, snap.pending_queue_depth)
                    )

            pending_ids = next_pending
            if pending_ids and time.monotonic() < deadline:
                await asyncio.sleep(poll_interval_sec)

        return peak_queue

    async def _fetch_audit(
        self,
        client: httpx.AsyncClient,
        external_call_id: str,
    ) -> CallAuditResponse | None:
        try:
            resp = await client.get(f"/api/v1/calls/{external_call_id}/audit")
            if resp.status_code == 200:
                return CallAuditResponse.model_validate(resp.json())
        except Exception:
            return None
        return None

    async def _trigger_reconcile(
        self,
        *,
        client: httpx.AsyncClient,
        state: _ScenarioRunState,
        run_start_perf: float,
        request_samples: list[RequestSample],
    ) -> None:
        state.reconcile_attempted = True
        t0 = time.perf_counter()
        http_status: int | None = None
        error_text: str | None = None
        try:
            resp = await client.post(f"/api/v1/calls/{state.external_call_id}/reconcile")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            http_status = resp.status_code
            if resp.status_code == 200:
                parsed = ReconcileResponse.model_validate(resp.json())
                state.reconcile_status = parsed.status
            else:
                error_text = f"HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            error_text = f"{type(exc).__name__}: {exc}"

        request_samples.append(
            RequestSample(
                run_id=self.run_id,
                scenario_id=state.scenario.scenario_id,
                external_call_id=state.external_call_id,
                sequence_number=None,
                attempt_kind="reconcile",
                http_status=http_status,
                latency_ms=round(elapsed_ms, 3),
                idempotent_replay=None,
                expected_conflict=False,
                error=error_text,
                submitted_offset_ms=round((t0 - run_start_perf) * 1000.0, 3),
            )
        )

    @staticmethod
    def _is_scenario_ready_for_terminal(
        state: _ScenarioRunState,
        audit: CallAuditResponse,
    ) -> bool:
        """Check whether all delivered events have reached their terminal/expected states."""
        by_seq = {ev.sequence_number: ev for ev in audit.events}
        expected_statuses = state.scenario.expected_operational.expected_event_statuses
        for seq in state.delivered_sequences:
            ev = by_seq.get(seq)
            if ev is None:
                return False
            expected_st = expected_statuses.get(seq)
            if expected_st == ProcessingStatus.PENDING:
                # Gap-blocked events remain PENDING intentionally; require exact PENDING.
                if ev.processing_status != ProcessingStatus.PENDING:
                    return False
            elif ev.processing_status not in TERMINAL_STATUSES:
                return False
        return True

    def _finalize_scenario_outcome(self, state: _ScenarioRunState) -> ScenarioOutcome:
        scenario = state.scenario
        expected_findings = [(f.rule_id, f.decision.value) for f in scenario.expected_findings]
        expected_op = scenario.expected_operational

        if state.ingestion_error is not None:
            return ScenarioOutcome(
                run_id=self.run_id,
                scenario_id=scenario.scenario_id,
                canonical_template_id=scenario.canonical_template_id,
                semantic_category=scenario.semantic_category.value,
                external_call_id=state.external_call_id,
                status="ERROR",
                expected_decision=scenario.expected_final_decision,
                expected_findings_multiset=expected_findings,
                expected_replay_count=expected_op.expected_idempotent_replay_count,
                actual_replay_count=state.actual_replay_count,
                expected_conflict_count=expected_op.expected_http_conflict_count,
                actual_conflict_count=state.actual_conflict_count,
                invariant_failures=[f"ingestion_error: {state.ingestion_error}"],
                error=state.ingestion_error,
                transport_incomplete=state.transport_incomplete_seq is not None,
                transport_failed_sequence=state.transport_incomplete_seq,
                unsubmitted_event_count=state.unsubmitted_event_count,
            )

        audit = state.last_audit
        if state.terminal_perf is None or audit is None:
            counts = Counter(ev.processing_status.value for ev in (audit.events if audit else []))
            return ScenarioOutcome(
                run_id=self.run_id,
                scenario_id=scenario.scenario_id,
                canonical_template_id=scenario.canonical_template_id,
                semantic_category=scenario.semantic_category.value,
                external_call_id=state.external_call_id,
                status="TIMED_OUT",
                expected_decision=scenario.expected_final_decision,
                actual_decision=audit.highest_decision if audit else None,
                expected_findings_multiset=expected_findings,
                actual_findings_multiset=(
                    [(f.rule_id, f.decision.value) for f in audit.findings] if audit else []
                ),
                event_submit_to_eval_ms=dict(state.event_eval_latency_ms),
                evaluated_event_count=counts.get(ProcessingStatus.EVALUATED.value, 0),
                dead_letter_event_count=counts.get(ProcessingStatus.DEAD_LETTER.value, 0),
                failed_event_count=counts.get(ProcessingStatus.FAILED.value, 0),
                pending_event_count=counts.get(ProcessingStatus.PENDING.value, 0),
                processing_event_count=counts.get(ProcessingStatus.PROCESSING.value, 0),
                retries_observed=sum(ev.retry_count for ev in (audit.events if audit else [])),
                expected_replay_count=expected_op.expected_idempotent_replay_count,
                actual_replay_count=state.actual_replay_count,
                expected_conflict_count=expected_op.expected_http_conflict_count,
                actual_conflict_count=state.actual_conflict_count,
                reconcile_status=state.reconcile_status,
                invariant_failures=["drain_timeout_exceeded"],
                error="Scenario did not reach terminal state before drain_timeout_seconds",
            )

        counts = Counter(ev.processing_status.value for ev in audit.events)
        actual_findings = [(f.rule_id, f.decision.value) for f in audit.findings]
        invariant_failures = self._check_operational_invariants(state, audit)

        call_e2e_ms = (
            round((state.terminal_perf - state.first_submit_perf) * 1000.0, 3)
            if state.first_submit_perf is not None
            else None
        )
        queue_drain_ms = (
            round((state.terminal_perf - state.last_submit_perf) * 1000.0, 3)
            if state.last_submit_perf is not None
            else None
        )

        return ScenarioOutcome(
            run_id=self.run_id,
            scenario_id=scenario.scenario_id,
            canonical_template_id=scenario.canonical_template_id,
            semantic_category=scenario.semantic_category.value,
            external_call_id=state.external_call_id,
            status="COMPLETED",
            expected_decision=scenario.expected_final_decision,
            actual_decision=audit.highest_decision,
            expected_findings_multiset=expected_findings,
            actual_findings_multiset=actual_findings,
            call_e2e_latency_ms=call_e2e_ms,
            queue_drain_latency_ms=queue_drain_ms,
            event_submit_to_eval_ms=dict(state.event_eval_latency_ms),
            evaluated_event_count=counts.get(ProcessingStatus.EVALUATED.value, 0),
            dead_letter_event_count=counts.get(ProcessingStatus.DEAD_LETTER.value, 0),
            failed_event_count=counts.get(ProcessingStatus.FAILED.value, 0),
            pending_event_count=counts.get(ProcessingStatus.PENDING.value, 0),
            processing_event_count=counts.get(ProcessingStatus.PROCESSING.value, 0),
            retries_observed=sum(ev.retry_count for ev in audit.events),
            expected_replay_count=expected_op.expected_idempotent_replay_count,
            actual_replay_count=state.actual_replay_count,
            expected_conflict_count=expected_op.expected_http_conflict_count,
            actual_conflict_count=state.actual_conflict_count,
            reconcile_status=state.reconcile_status,
            invariant_failures=invariant_failures,
        )

    @staticmethod
    def _check_operational_invariants(
        state: _ScenarioRunState,
        audit: CallAuditResponse,
    ) -> list[str]:
        failures: list[str] = []
        expected_op = state.scenario.expected_operational
        if audit.status != expected_op.expected_call_status:
            failures.append(
                f"call_status: expected={expected_op.expected_call_status}, actual={audit.status}"
            )
        by_seq = {ev.sequence_number: ev for ev in audit.events}
        for seq, exp_status in expected_op.expected_event_statuses.items():
            ev = by_seq.get(seq)
            if ev is None:
                failures.append(f"event_missing: seq={seq}")
            elif ev.processing_status != exp_status:
                failures.append(
                    f"event_status[seq={seq}]: expected={exp_status.value}, "
                    f"actual={ev.processing_status.value}"
                )
        if state.actual_replay_count != expected_op.expected_idempotent_replay_count:
            failures.append(
                f"idempotent_replays: expected={expected_op.expected_idempotent_replay_count}, "
                f"actual={state.actual_replay_count}"
            )
        if state.actual_conflict_count != expected_op.expected_http_conflict_count:
            failures.append(
                f"http_conflicts: expected={expected_op.expected_http_conflict_count}, "
                f"actual={state.actual_conflict_count}"
            )
        if _scenario_has_omitted_gap(state.scenario):
            if state.reconcile_status not in ("RECONCILED", "ALREADY_RECONCILED"):
                failures.append(
                    f"gap_reconcile_status: expected=RECONCILED, actual={state.reconcile_status}"
                )
        if (
            state.scenario.expected_final_decision == Decision.DENY
            and audit.highest_decision == Decision.ALLOW
        ):
            failures.append("critical_deny_to_allow_miss")
        return failures

    def _build_summary(
        self,
        *,
        manifest: WorkloadDatasetManifest,
        started_at_utc: str,
        completed_at_utc: str,
        fault_active: bool,
        system_start: SystemMetricsSnapshot | None,
        system_end: SystemMetricsSnapshot | None,
        peak_queue_depth: int | None,
        ingestion_duration_sec: float,
        drain_duration_sec: float,
        total_run_duration_sec: float,
        request_samples: list[RequestSample],
        outcomes: list[ScenarioOutcome],
    ) -> BenchmarkSummary:
        ingest_latencies = [
            s.latency_ms for s in request_samples if s.attempt_kind in INGESTION_ATTEMPT_KINDS
        ]
        ingest_request_count = len(ingest_latencies)
        e2e_latencies = [
            o.call_e2e_latency_ms
            for o in outcomes
            if o.status == "COMPLETED" and o.call_e2e_latency_ms is not None
        ]
        drain_latencies = [
            o.queue_drain_latency_ms
            for o in outcomes
            if o.status == "COMPLETED" and o.queue_drain_latency_ms is not None
        ]
        event_eval_latencies = [
            lat
            for o in outcomes
            if o.status != "SKIPPED_FAULT_HARNESS"
            for lat in o.event_submit_to_eval_ms.values()
        ]

        status_counts: Counter[str] = Counter()
        expected_conflicts = 0
        unexpected_errors = 0
        network_errors = 0
        for sample in request_samples:
            if sample.http_status is None:
                status_counts["NETWORK_ERROR"] += 1
                network_errors += 1
                unexpected_errors += 1
            else:
                status_counts[str(sample.http_status)] += 1
                if sample.http_status == 409 and sample.expected_conflict:
                    expected_conflicts += 1
                elif sample.error is not None:
                    unexpected_errors += 1

        total_http_attempts = sum(s.attempts for s in request_samples)
        transport_retry_count = sum(s.transport_retries for s in request_samples)
        successful_transport_retries = sum(s.successful_transport_retries for s in request_samples)
        transport_incomplete_events = sum(
            1 for s in request_samples if s.transport_outcome == "TRANSPORT_INCOMPLETE"
        )
        logical_events_accepted = sum(
            1
            for s in request_samples
            if s.attempt_kind == "primary" and s.http_status in (200, 201)
        )
        logical_calls_completed = sum(1 for o in outcomes if o.status == "COMPLETED")
        transport_incomplete_calls = sum(1 for o in outcomes if o.transport_incomplete)
        unsubmitted_events = sum(o.unsubmitted_event_count for o in outcomes)
        ingest_http_attempts = sum(
            s.attempts for s in request_samples if s.attempt_kind in INGESTION_ATTEMPT_KINDS
        )

        evaluated_count = sum(o.evaluated_event_count for o in outcomes)
        dead_letter_count = sum(o.dead_letter_event_count for o in outcomes)
        failed_count = sum(o.failed_event_count for o in outcomes)
        pending_count = sum(o.pending_event_count for o in outcomes)
        processing_count = sum(o.processing_event_count for o in outcomes)
        terminal_count = evaluated_count + dead_letter_count

        scoring = score_outcomes(outcomes)

        return BenchmarkSummary(
            run_id=self.run_id,
            dataset_version=manifest.dataset_version,
            scenarios_sha256=manifest.scenarios_sha256,
            policy_ruleset_version=manifest.policy_ruleset_version,
            policy_config_sha256=manifest.policy_config_sha256,
            policy_source_sha256=manifest.policy_source_sha256,
            profile_name=manifest.profile_name,
            pacing_mode=self.config.pacing_mode,
            seed=manifest.seed,
            max_concurrency=self.config.max_concurrency,
            event_time_scale=self.config.event_time_scale,
            poll_interval_ms=self.config.poll_interval_ms,
            fault_harness_active=fault_active,
            started_at_utc=started_at_utc,
            completed_at_utc=completed_at_utc,
            environment={
                "python_version": platform.python_version(),
                "platform": platform.platform(),
                "base_url": self.config.base_url,
                "audit_mode": system_start.audit_mode if system_start else None,
                "active_workers_start": system_start.active_workers if system_start else None,
                "active_workers_end": system_end.active_workers if system_end else None,
            },
            system_context_start=system_start,
            system_context_end=system_end,
            peak_queue_depth=peak_queue_depth,
            ingestion_duration_sec=round(ingestion_duration_sec, 4),
            drain_duration_sec=round(drain_duration_sec, 4),
            total_run_duration_sec=round(total_run_duration_sec, 4),
            total_http_requests=len(request_samples),
            request_throughput_rps=round(ingest_request_count / ingestion_duration_sec, 3),
            evaluated_event_count=evaluated_count,
            dead_letter_event_count=dead_letter_count,
            terminal_event_count=terminal_count,
            evaluated_event_throughput_eps=round(evaluated_count / total_run_duration_sec, 3),
            terminal_event_throughput_eps=round(terminal_count / total_run_duration_sec, 3),
            ingest_latency=compute_latency_summary(ingest_latencies),
            call_e2e_latency=compute_latency_summary(e2e_latencies),
            queue_drain_latency=compute_latency_summary(drain_latencies),
            event_submit_to_eval_latency=compute_latency_summary(event_eval_latencies),
            http_status_counts=dict(sorted(status_counts.items())),
            expected_http_conflict_count=expected_conflicts,
            unexpected_error_count=unexpected_errors,
            network_error_count=network_errors,
            logical_calls_completed=logical_calls_completed,
            logical_events_accepted=logical_events_accepted,
            total_http_attempts=total_http_attempts,
            transport_retry_count=transport_retry_count,
            successful_transport_retries=successful_transport_retries,
            transport_incomplete_event_count=transport_incomplete_events,
            transport_incomplete_call_count=transport_incomplete_calls,
            unsubmitted_event_count=unsubmitted_events,
            http_attempt_throughput_rps=round(ingest_http_attempts / ingestion_duration_sec, 3),
            run_event_status_counts={
                ProcessingStatus.EVALUATED.value: evaluated_count,
                ProcessingStatus.DEAD_LETTER.value: dead_letter_count,
                ProcessingStatus.FAILED.value: failed_count,
                ProcessingStatus.PENDING.value: pending_count,
                ProcessingStatus.PROCESSING.value: processing_count,
            },
            scoring=scoring,
        )

    def _resolve_output_dir(self) -> Path:
        if self.config.output_dir is not None:
            return Path(self.config.output_dir)
        return Path(tempfile.gettempdir()) / "voiceguard-benchmarks" / self.run_id

    @staticmethod
    def _write_artifacts(
        output_dir: Path,
        summary: BenchmarkSummary,
        request_samples: list[RequestSample],
        outcomes: list[ScenarioOutcome],
    ) -> None:
        output_dir.mkdir(parents=True, exist_ok=True)
        summary_path = output_dir / "summary.json"
        summary_json = json.dumps(summary.model_dump(mode="json"), indent=2) + "\n"
        summary_path.write_bytes(summary_json.encode("utf-8"))

        raw_path = output_dir / "raw_samples.jsonl"
        lines: list[str] = []
        for sample in request_samples:
            lines.append(
                json.dumps(sample.model_dump(mode="json"), separators=(",", ":"), sort_keys=True)
            )
        for outcome in outcomes:
            lines.append(
                json.dumps(outcome.model_dump(mode="json"), separators=(",", ":"), sort_keys=True)
            )
        raw_bytes = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
        raw_path.write_bytes(raw_bytes)
