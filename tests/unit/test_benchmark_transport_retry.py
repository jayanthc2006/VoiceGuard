"""Bounded idempotent transport retry and sequence-integrity tests for the benchmark runner."""

import asyncio
import json
import uuid
from pathlib import Path

import httpx
import pytest

from voiceguard.benchmark.models import BenchmarkConfig, RequestSample
from voiceguard.benchmark.runner import (
    CLIENT_KEEPALIVE_EXPIRY_SECONDS,
    BenchmarkRunner,
    _ScenarioRunState,
    build_httpx_limits,
)
from voiceguard.benchmark.workloads import build_twelve_event_dataset, write_twelve_event_dataset
from voiceguard.domain import Decision, ProcessingStatus
from voiceguard.schemas.events import EventIngestResponse


def _ingest_response(body: dict, *, replay: bool = False) -> dict:
    return EventIngestResponse(
        event_id=uuid.uuid4(),
        call_session_id=uuid.uuid4(),
        external_call_id=body["external_call_id"],
        sequence_number=body["sequence_number"],
        processing_status=ProcessingStatus.PENDING,
        event_decision=None,
        call_decision=Decision.ALLOW,
        idempotent_replay=replay,
        findings=[],
    ).model_dump(mode="json")


def _single_request_fixture() -> tuple[BenchmarkRunner, _ScenarioRunState, dict]:
    _, scenarios = build_twelve_event_dataset(1, seed=7)
    runner = BenchmarkRunner(BenchmarkConfig(run_id="bm-retry"))
    state = _ScenarioRunState(
        scenario=scenarios[0], external_call_id=f"bm-retry-{scenarios[0].scenario_id}"
    )
    body = {
        "external_call_id": state.external_call_id,
        "agent_id": "voice-agent-retail-01",
        "idempotency_key": "k-3",
        "sequence_number": 3,
        "event_type": "user_utterance",
        "actor": "user",
        "occurred_at": "2026-12-04T10:00:00Z",
        "payload": {"text": "hello"},
    }
    return runner, state, body


async def _send(runner, state, body, handler, *, attempt_kind="primary", expected_conflict=False):
    samples: list[RequestSample] = []
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        ok = await runner._send_event_request(
            client=client,
            state=state,
            seq=body["sequence_number"],
            body=body,
            attempt_kind=attempt_kind,
            expected_conflict=expected_conflict,
            run_start_perf=0.0,
            request_samples=samples,
        )
    return ok, samples


def test_keepalive_expiry_is_two_seconds_below_uvicorn_timeout() -> None:
    limits = build_httpx_limits(128)
    assert CLIENT_KEEPALIVE_EXPIRY_SECONDS == 2.0
    assert limits.keepalive_expiry == 2.0


@pytest.mark.parametrize("exc_type", [httpx.RemoteProtocolError, httpx.ReadError])
def test_first_attempt_transport_error_then_201_succeeds_with_identical_request(exc_type) -> None:
    runner, state, body = _single_request_fixture()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            raise exc_type("Server disconnected without sending a response.", request=request)
        # Server had persisted the first attempt: the retry is answered as an idempotent replay.
        return httpx.Response(200, json=_ingest_response(body, replay=True))

    ok, samples = asyncio.run(_send(runner, state, body, handler))

    assert ok is True
    assert len(seen) == 2
    assert len(samples) == 1  # one logical request, never a second logical sample
    s = samples[0]
    assert s.http_status == 200
    assert s.attempts == 2
    assert s.transport_retries == 1
    assert s.successful_transport_retries == 1
    assert s.transport_outcome == "RECOVERED_AFTER_RETRY"
    assert s.original_transport_error is not None
    assert exc_type.__name__ in s.original_transport_error
    assert s.error is None
    assert state.ingestion_error is None
    assert state.transport_incomplete_seq is None
    # A retry-induced replay is a transport artifact, not a scenario-defined duplicate replay.
    assert state.actual_replay_count == 0

    # Exactly the same idempotency key and byte-identical serialized payload on both attempts.
    assert seen[0].content == seen[1].content
    sent = json.loads(seen[0].content)
    assert sent["idempotency_key"] == body["idempotency_key"] == "k-3"
    assert sent["payload"] == body["payload"]
    assert sent == json.loads(seen[1].content)


def test_second_transport_failure_is_explicitly_transport_incomplete() -> None:
    runner, state, body = _single_request_fixture()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    ok, samples = asyncio.run(_send(runner, state, body, handler))

    assert ok is False
    assert calls == 2  # max 2 total attempts
    s = samples[0]
    assert s.http_status is None
    assert s.attempts == 2
    assert s.transport_retries == 1
    assert s.successful_transport_retries == 0
    assert s.transport_outcome == "TRANSPORT_INCOMPLETE"
    assert "TRANSPORT_INCOMPLETE" in (s.error or "")
    assert "RemoteProtocolError" in (s.original_transport_error or "")
    assert state.transport_incomplete_seq == 3
    assert state.ingestion_error is not None


@pytest.mark.parametrize("status", [409, 422, 500, 503])
def test_permanent_http_responses_are_never_retried(status: int) -> None:
    runner, state, body = _single_request_fixture()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"detail": "nope"})

    ok, samples = asyncio.run(_send(runner, state, body, handler))

    assert ok is True  # not a transport failure
    assert calls == 1
    assert samples[0].attempts == 1
    assert samples[0].transport_retries == 0
    assert samples[0].transport_outcome == "NO_TRANSPORT_FAILURE"
    assert samples[0].http_status == status


def test_non_transient_transport_exceptions_are_not_retried() -> None:
    runner, state, body = _single_request_fixture()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    ok, samples = asyncio.run(_send(runner, state, body, handler))

    assert ok is True  # reported as an error, but not retried / not transport-incomplete
    assert calls == 1
    assert samples[0].attempts == 1
    assert samples[0].transport_outcome == "NO_TRANSPORT_FAILURE"
    assert samples[0].http_status is None
    assert state.ingestion_error is not None


def test_scheduled_duplicate_replay_after_retry_still_counts_as_replay() -> None:
    runner, state, body = _single_request_fixture()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.RemoteProtocolError("EOF", request=request)
        return httpx.Response(200, json=_ingest_response(body, replay=True))

    ok, _ = asyncio.run(
        _send(runner, state, body, handler, attempt_kind="duplicate_replay")
    )
    assert ok is True
    assert state.actual_replay_count == 1


def _run_full(tmp_path: Path, handler, *, calls: int = 3, pacing: str = "unpaced"):
    dataset_dir = tmp_path / "ds"
    write_twelve_event_dataset(dataset_dir, calls, seed=11)
    cfg = BenchmarkConfig(
        dataset_dir=str(dataset_dir),
        run_id="bm-run",
        output_dir=str(tmp_path / "out"),
        pacing_mode=pacing,  # type: ignore[arg-type]
        max_concurrency=8,
        wait_ready_seconds=0.0,
        drain_timeout_seconds=0.2,
        poll_interval_ms=10,
    )

    async def _go():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            return await BenchmarkRunner(cfg, client=c).run()

    return asyncio.run(_go())


def test_no_later_sequences_submitted_after_transport_incomplete_and_other_calls_continue(
    tmp_path: Path,
) -> None:
    submitted: list[tuple[str, int]] = []
    bad_suffix = "-m33-12ev-11-00001"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/events":
            body = json.loads(request.content)
            submitted.append((body["external_call_id"], body["sequence_number"]))
            if body["external_call_id"].endswith(bad_suffix) and body["sequence_number"] == 4:
                raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
            return httpx.Response(201, json=_ingest_response(body))
        return httpx.Response(404)

    summary, out_dir = _run_full(tmp_path, handler)

    bad_seqs = sorted(s for cid, s in submitted if cid.endswith(bad_suffix))
    # seq 0..3 once each, seq 4 attempted twice (original + one retry), nothing after seq 4.
    assert bad_seqs == [0, 1, 2, 3, 4, 4]
    assert max(bad_seqs) == 4

    other_calls = {cid for cid, _ in submitted if not cid.endswith(bad_suffix)}
    assert len(other_calls) == 2
    for cid in other_calls:
        assert sorted(s for c, s in submitted if c == cid) == list(range(12))

    outcomes = [
        json.loads(line)
        for line in (out_dir / "raw_samples.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line).get("kind") == "scenario"
    ]
    bad = [o for o in outcomes if o["external_call_id"].endswith(bad_suffix)]
    assert len(bad) == 1
    assert bad[0]["status"] == "ERROR"
    assert bad[0]["transport_incomplete"] is True
    assert bad[0]["transport_failed_sequence"] == 4
    assert bad[0]["unsubmitted_event_count"] == 7
    assert "TRANSPORT_INCOMPLETE" in bad[0]["error"]
    # Independent calls are never marked as transport-incomplete.
    assert all(
        not o["transport_incomplete"]
        for o in outcomes
        if not o["external_call_id"].endswith(bad_suffix)
    )

    assert summary.transport_incomplete_event_count == 1
    assert summary.transport_incomplete_call_count == 1
    assert summary.unsubmitted_event_count == 7
    assert summary.transport_retry_count == 1
    assert summary.successful_transport_retries == 0
    assert summary.network_error_count == 1
    assert summary.unexpected_error_count >= 1
    assert summary.scoring.completed_scenarios == 0  # nothing was marked successful


def test_recovered_retry_is_visible_and_logical_counts_stay_separate(tmp_path: Path) -> None:
    attempts_by_key: dict[tuple[str, int], int] = {}
    flaky = "-m33-12ev-11-00000"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/events":
            body = json.loads(request.content)
            key = (body["external_call_id"], body["sequence_number"])
            attempts_by_key[key] = attempts_by_key.get(key, 0) + 1
            if body["external_call_id"].endswith(flaky) and body["sequence_number"] == 2:
                if attempts_by_key[key] == 1:
                    raise httpx.ReadError("connection reset")
                return httpx.Response(200, json=_ingest_response(body, replay=True))
            return httpx.Response(201, json=_ingest_response(body))
        return httpx.Response(404)

    summary, out_dir = _run_full(tmp_path, handler)

    # Every event of every call (3 x 12) was delivered; one needed a second HTTP attempt.
    assert sum(1 for k in attempts_by_key) == 36
    assert sum(attempts_by_key.values()) == 37
    assert summary.logical_events_accepted == 36
    assert summary.total_http_attempts == 37
    assert summary.transport_retry_count == 1
    assert summary.successful_transport_retries == 1
    assert summary.transport_incomplete_event_count == 0
    assert summary.transport_incomplete_call_count == 0
    assert summary.unsubmitted_event_count == 0
    # Recovered retries are not network errors and not silently dropped from the record.
    assert summary.network_error_count == 0
    assert summary.http_attempt_throughput_rps > summary.request_throughput_rps

    recovered = [
        json.loads(line)
        for line in (out_dir / "raw_samples.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line).get("transport_outcome") == "RECOVERED_AFTER_RETRY"
    ]
    assert len(recovered) == 1
    assert recovered[0]["attempts"] == 2
    assert "ReadError" in recovered[0]["original_transport_error"]
    assert recovered[0]["sequence_number"] == 2
