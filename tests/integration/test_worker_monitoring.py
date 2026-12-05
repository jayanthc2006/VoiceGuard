"""Integration tests for read-only GET /api/v1/workers heartbeat monitoring endpoint."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import event

from voiceguard.config import Settings
from voiceguard.db.models import WorkerHeartbeat
from voiceguard.main import create_app


def _make_client(
    tmp_path: Path,
    *,
    audit_mode: str = "async",
    stale_seconds: int = 15,
) -> TestClient:
    db_path = tmp_path / "workers_monitoring.db"
    settings = Settings(
        database_url=f"sqlite:///{db_path}",
        audit_mode=audit_mode,  # type: ignore[arg-type]
        worker_heartbeat_stale_seconds=stale_seconds,
        fail_closed=True,
    )
    app = create_app(settings=settings, init_schema=True, seed_default_policy=True)
    return TestClient(app)


def test_list_workers_missing_heartbeats(tmp_path: Path) -> None:
    """Empty worker_heartbeats returns zero counts and degrades /ready in async mode."""
    with _make_client(tmp_path, audit_mode="async", stale_seconds=15) as client:
        resp = client.get("/api/v1/workers")
        assert resp.status_code == 200
        body = resp.json()
        assert body["workers"] == []
        assert body["total_workers"] == 0
        assert body["active_workers"] == 0
        assert body["stale_workers"] == 0
        assert body["stopped_workers"] == 0
        assert body["stale_threshold_seconds"] == 15
        assert body["audit_mode"] == "async"
        assert body["observed_at"] is not None

        # Consistent with /ready (503 degraded) and /api/v1/metrics (active_workers=0)
        ready = client.get("/ready")
        assert ready.status_code == 503
        assert ready.json()["status"] == "degraded"
        assert ready.json()["active_workers"] == 0

        metrics = client.get("/api/v1/metrics").json()
        assert metrics["active_workers"] == 0


def test_list_workers_healthy_stale_and_stopped_heartbeats(tmp_path: Path) -> None:
    """Healthy, stale, and stopped worker heartbeats are classified consistently in <=2 SELECTs."""
    with _make_client(tmp_path, audit_mode="async", stale_seconds=15) as client:
        now = datetime.now(UTC)
        session_factory = client.app.state.session_factory  # type: ignore[union-attr]
        with session_factory() as session:
            session.add_all(
                [
                    WorkerHeartbeat(
                        worker_id="worker-healthy-01",
                        status="RUNNING",
                        started_at=now - timedelta(minutes=10),
                        last_heartbeat_at=now - timedelta(seconds=2),
                        processed_count=42,
                        failed_count=1,
                        last_error=None,
                    ),
                    WorkerHeartbeat(
                        worker_id="worker-stale-02",
                        status="RUNNING",
                        started_at=now - timedelta(minutes=20),
                        last_heartbeat_at=now - timedelta(seconds=60),
                        processed_count=10,
                        failed_count=3,
                        last_error="Transient DB connection reset",
                    ),
                    WorkerHeartbeat(
                        worker_id="worker-stopped-03",
                        status="STOPPED",
                        started_at=now - timedelta(minutes=30),
                        last_heartbeat_at=now - timedelta(seconds=120),
                        processed_count=100,
                        failed_count=0,
                        last_error=None,
                    ),
                ]
            )
            session.commit()

        engine = client.app.state.engine  # type: ignore[union-attr]
        select_count = 0

        def _count_selects(_conn, _cursor, statement: str, *_args) -> None:
            nonlocal select_count
            if statement.lstrip().upper().startswith("SELECT"):
                select_count += 1

        event.listen(engine, "before_cursor_execute", _count_selects)
        try:
            resp = client.get("/api/v1/workers")
        finally:
            event.remove(engine, "before_cursor_execute", _count_selects)

        assert resp.status_code == 200
        # Efficient query check: at most 1 SELECT for db time + 1 SELECT for worker_heartbeats
        assert select_count <= 2

        body = resp.json()
        assert body["total_workers"] == 3
        assert body["active_workers"] == 1
        assert body["stale_workers"] == 1
        assert body["stopped_workers"] == 1

        # Ordered newest heartbeat first
        assert [w["worker_id"] for w in body["workers"]] == [
            "worker-healthy-01",
            "worker-stale-02",
            "worker-stopped-03",
        ]

        healthy, stale, stopped = body["workers"]
        assert healthy["health_status"] == "HEALTHY"
        assert healthy["is_stale"] is False
        assert healthy["heartbeat_age_seconds"] < 15.0
        assert healthy["processed_count"] == 42
        assert healthy["failed_count"] == 1
        assert healthy["last_error"] is None

        assert stale["health_status"] == "STALE"
        assert stale["is_stale"] is True
        assert stale["heartbeat_age_seconds"] >= 55.0
        assert stale["last_error"] == "Transient DB connection reset"

        assert stopped["health_status"] == "STOPPED"
        assert stopped["is_stale"] is False

        # Cross-endpoint consistency with /ready and /api/v1/metrics
        ready = client.get("/ready")
        assert ready.status_code == 200
        assert ready.json()["active_workers"] == 1

        metrics = client.get("/api/v1/metrics").json()
        assert metrics["active_workers"] == 1
