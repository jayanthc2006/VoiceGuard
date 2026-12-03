"""Integration tests for health, readiness, policy endpoints, metrics, and Alembic."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from voiceguard.config import Settings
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
