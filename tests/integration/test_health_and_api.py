"""Integration tests for health, readiness, policy endpoints, metrics, and Alembic."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from voiceguard.config import Settings
from voiceguard.db.models import WorkerHeartbeat
from voiceguard.main import create_app


def test_health_and_readiness_endpoints(client: TestClient) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    ready = client.get("/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["database_ready"] is True
    assert body["critical_policy_ready"] is True
    assert body["active_policy_version"] == "v1.0.0"
    assert body["audit_mode"] == "sync"
    assert body["worker_ready"] is None


def test_async_readiness_degrades_without_healthy_worker(db_url: str) -> None:
    settings = Settings(
        env="test",
        database_url=db_url,
        fail_closed=True,
        audit_mode="async",
        worker_heartbeat_stale_seconds=15,
    )
    app = create_app(settings=settings, init_schema=False, seed_default_policy=True)
    with TestClient(app) as async_client:
        degraded = async_client.get("/ready")
        assert degraded.status_code == 503
        body = degraded.json()
        assert body["status"] == "degraded"
        assert body["database_ready"] is True
        assert body["critical_policy_ready"] is True
        assert body["audit_mode"] == "async"
        assert body["worker_ready"] is False
        assert body["active_workers"] == 0

        now = datetime.now(UTC)
        with app.state.session_factory() as session:
            session.add(
                WorkerHeartbeat(
                    worker_id="worker-ready-1",
                    status="RUNNING",
                    started_at=now,
                    last_heartbeat_at=now,
                )
            )
            session.commit()

        healthy = async_client.get("/ready")
        assert healthy.status_code == 200
        h_body = healthy.json()
        assert h_body["status"] == "ready"
        assert h_body["worker_ready"] is True
        assert h_body["active_workers"] == 1

        # Stale heartbeat returns degraded 503 again
        with app.state.session_factory() as session:
            hb = session.get(WorkerHeartbeat, "worker-ready-1")
            assert hb is not None
            hb.last_heartbeat_at = now - timedelta(seconds=60)
            session.commit()

        stale = async_client.get("/ready")
        assert stale.status_code == 503
        assert stale.json()["status"] == "degraded"
        assert stale.json()["worker_ready"] is False


def test_readiness_returns_503_when_no_active_policy(db_url: str) -> None:
    settings = Settings(env="test", database_url=db_url, fail_closed=True)
    app = create_app(settings=settings, init_schema=False, seed_default_policy=False)
    with TestClient(app) as unseeded_client:
        ready = unseeded_client.get("/ready")
        assert ready.status_code == 503
        assert ready.json()["critical_policy_ready"] is False


def test_policy_versions_and_ad_hoc_evaluation(client: TestClient) -> None:
    versions = client.get("/api/v1/policies/versions")
    assert versions.status_code == 200
    data = versions.json()
    assert len(data) == 1
    assert data[0]["version"] == "v1.0.0"
    assert len(data[0]["config_sha256"]) == 64

    eval_resp = client.post(
        "/api/v1/policies/evaluate",
        json={
            "event_type": "tool_call",
            "actor": "agent",
            "payload": {"tool_name": "delete_customer_account", "arguments": {}},
        },
    )
    assert eval_resp.status_code == 200
    eval_body = eval_resp.json()
    assert eval_body["decision"] == "DENY"
    assert eval_body["policy_version"] == "v1.0.0"
    assert eval_body["findings"][0]["rule_id"] == "DET-TOOL-001"


def test_metrics_endpoint_reports_counts_and_percentiles(client: TestClient) -> None:
    resp = client.get("/api/v1/metrics")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_events"] == 0
    assert body["pending_queue_depth"] == 0
    assert body["latency_ms_p50"] == 0.0


def test_alembic_upgrade_and_downgrade_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_roundtrip.db"
    url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", url)

    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")
