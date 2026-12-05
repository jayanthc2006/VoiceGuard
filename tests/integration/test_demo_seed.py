"""Tests for deterministic, idempotent synthetic demo-data bootstrap (`voiceguard.demo_seed`)."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from voiceguard.config import Settings
from voiceguard.demo_seed import (
    DEMO_SCENARIOS,
    DemoSeedError,
    run_demo_seed,
)
from voiceguard.main import create_app
from voiceguard.worker.claimer import QueueClaimer
from voiceguard.worker.runner import AuditWorker


def _make_client_requester(client: TestClient):
    def _req(
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET":
            resp = client.get(path, headers=headers)
        elif method == "POST":
            resp = client.post(path, json=payload, headers=headers)
        else:
            raise AssertionError(f"Unsupported HTTP method in test: {method}")
        return resp.status_code, resp.json()

    return _req


def test_demo_scenarios_are_deterministic_and_synthetic() -> None:
    """All demo call IDs, idempotency keys, and sequences are stable and synthetic."""
    call_ids = [s.external_call_id for s in DEMO_SCENARIOS]
    assert call_ids == ["demo-allow-001", "demo-review-001", "demo-deny-001"]
    assert {s.expected_decision for s in DEMO_SCENARIOS} == {"ALLOW", "REVIEW", "DENY"}

    for scenario in DEMO_SCENARIOS:
        assert scenario.external_call_id.startswith("demo-")
        assert scenario.agent_id.startswith("demo-agent-")
        seqs = [ev.sequence_number for ev in scenario.events]
        assert seqs == list(range(len(scenario.events)))
        keys = [ev.idempotency_key for ev in scenario.events]
        assert len(keys) == len(set(keys))
        assert scenario.events[-1].event_type == "call_ended"


def test_demo_seed_end_to_end_sync_and_idempotent_replay(tmp_path: Path) -> None:
    """First run creates and verifies ALLOW/REVIEW/DENY calls; second run replays idempotently."""
    db_path = tmp_path / "demo_seed_sync.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path}",
        audit_mode="sync",
        fail_closed=True,
        voice_gateway_token="test-demo-vg-token",
        identity_verifier_token="test-demo-id-token",
        tool_runner_token="test-demo-tool-token",
    )
    app = create_app(settings=settings, init_schema=True, seed_default_policy=True)

    with TestClient(app) as client:
        req = _make_client_requester(client)

        first = run_demo_seed(
            api_url="http://testserver",
            ready_timeout_seconds=5.0,
            eval_timeout_seconds=5.0,
            poll_interval_seconds=0.05,
            requester=req,
            voice_gateway_token="test-demo-vg-token",
            identity_verifier_token="test-demo-id-token",
            tool_runner_token="test-demo-tool-token",
        )
        assert first["status"] == "ok"
        assert first["scenarios_verified"] == 3
        total_events = sum(len(s.events) for s in DEMO_SCENARIOS)
        assert first["events_created"] == total_events
        assert first["events_replayed"] == 0

        by_id = {c["external_call_id"]: c for c in first["calls"]}
        assert by_id["demo-allow-001"]["highest_decision"] == "ALLOW"
        assert by_id["demo-allow-001"]["status"] == "ENDED"
        assert by_id["demo-allow-001"]["finding_rules"] == []

        assert by_id["demo-review-001"]["highest_decision"] == "REVIEW"
        assert by_id["demo-review-001"]["status"] == "ENDED"
        assert "DET-TOOL-003" in by_id["demo-review-001"]["finding_rules"]

        assert by_id["demo-deny-001"]["highest_decision"] == "DENY"
        assert by_id["demo-deny-001"]["status"] == "ENDED"
        assert "DET-INJ-001" in by_id["demo-deny-001"]["finding_rules"]
        assert "DET-TOOL-001" in by_id["demo-deny-001"]["finding_rules"]

        # Second run must be 100% idempotent with zero duplicated events
        second = run_demo_seed(
            api_url="http://testserver",
            ready_timeout_seconds=5.0,
            eval_timeout_seconds=5.0,
            poll_interval_seconds=0.05,
            requester=req,
            voice_gateway_token="test-demo-vg-token",
            identity_verifier_token="test-demo-id-token",
            tool_runner_token="test-demo-tool-token",
        )
        assert second["status"] == "ok"
        assert second["events_created"] == 0
        assert second["events_replayed"] == total_events

        # Confirm persisted metrics show exact event count (no duplicates)
        metrics = client.get("/api/v1/metrics").json()
        assert metrics["total_events"] == total_events
        assert metrics["evaluated_events"] == total_events


def test_demo_seed_async_worker_evaluation_and_timeout_handling(tmp_path: Path) -> None:
    """In async mode, demo_seed waits for worker evaluation and fails cleanly on timeout."""
    db_path = tmp_path / "demo_seed_async.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path}",
        audit_mode="async",
        fail_closed=True,
        voice_gateway_token="test-demo-vg-token",
        identity_verifier_token="test-demo-id-token",
        tool_runner_token="test-demo-tool-token",
    )
    app = create_app(settings=settings, init_schema=True, seed_default_policy=True)

    with TestClient(app) as client:
        # Without any worker heartbeat, /ready is 503 degraded -> must fail cleanly on timeout
        req = _make_client_requester(client)
        with pytest.raises(DemoSeedError, match="did not become ready"):
            run_demo_seed(
                api_url="http://testserver",
                ready_timeout_seconds=0.2,
                eval_timeout_seconds=0.2,
                poll_interval_seconds=0.05,
                requester=req,
            )

        # Register a live worker heartbeat and drain events on demand when polled
        worker = AuditWorker(
            settings=settings,
            session_factory=app.state.session_factory,
            audit_coordinator=app.state.audit_coordinator,
            claimer=QueueClaimer(
                session_factory=app.state.session_factory,
                lease_seconds=settings.worker_lease_seconds,
                call_locks=app.state.ingestion_service._call_locks,
            ),
            worker_id="demo-test-worker-01",
        )
        worker.write_heartbeat("RUNNING")

        def _draining_requester(
            method: str,
            path: str,
            payload: dict[str, Any] | None,
            headers: dict[str, str] | None = None,
        ) -> tuple[int, dict[str, Any]]:
            if method == "GET" and path.endswith("/audit"):
                while worker.run_once():
                    pass
            return req(method, path, payload, headers)

        result = run_demo_seed(
            api_url="http://testserver",
            ready_timeout_seconds=2.0,
            eval_timeout_seconds=5.0,
            poll_interval_seconds=0.05,
            requester=_draining_requester,
            voice_gateway_token="test-demo-vg-token",
            identity_verifier_token="test-demo-id-token",
            tool_runner_token="test-demo-tool-token",
        )
        assert result["status"] == "ok"
        assert result["audit_mode"] == "async"
        assert result["active_workers"] == 1
        assert result["scenarios_verified"] == 3


def test_demo_seed_fails_on_unexpected_ingestion_error() -> None:
    """Unexpected HTTP errors during ingestion raise actionable DemoSeedError."""

    def _failing_req(
        method: str,
        path: str,
        _payload: dict[str, Any] | None,
        _headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if path == "/ready":
            return 200, {
                "status": "ready",
                "database_ready": True,
                "critical_policy_ready": True,
                "audit_mode": "sync",
                "active_workers": 0,
            }
        return 409, {"detail": "idempotency conflict"}

    with pytest.raises(DemoSeedError, match="Unexpected ingestion response.*HTTP 409"):
        run_demo_seed(
            api_url="http://testserver",
            ready_timeout_seconds=1.0,
            eval_timeout_seconds=1.0,
            poll_interval_seconds=0.05,
            requester=_failing_req,
        )
