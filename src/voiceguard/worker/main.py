"""CLI entrypoint for the standalone VoiceGuard background auditing worker."""

import logging
import signal
from types import FrameType

from sqlalchemy import Engine

from voiceguard.config import Settings, get_settings
from voiceguard.db.session import build_engine, build_session_factory
from voiceguard.main import _configure_logging
from voiceguard.policy import FailClosedPolicyCoordinator
from voiceguard.services import AuditCoordinator, MetricsCollector
from voiceguard.worker.claimer import QueueClaimer
from voiceguard.worker.runner import AuditWorker

logger = logging.getLogger(__name__)


def build_worker(
    settings: Settings | None = None,
    *,
    worker_id: str | None = None,
) -> tuple[AuditWorker, Engine]:
    """Construct an AuditWorker and its dedicated SQLAlchemy Engine."""
    cfg = settings or get_settings()
    worker_cfg = cfg.model_copy(
        update={
            "db_pool_size": cfg.worker_db_pool_size,
            "db_max_overflow": cfg.worker_db_max_overflow,
        }
    )
    engine = build_engine(worker_cfg)
    session_factory = build_session_factory(engine)
    metrics = MetricsCollector()
    policy_coordinator = FailClosedPolicyCoordinator(fail_closed=cfg.fail_closed)
    audit_coordinator = AuditCoordinator(
        settings=cfg,
        policy_coordinator=policy_coordinator,
        metrics=metrics,
    )
    claimer = QueueClaimer(
        session_factory=session_factory,
        lease_seconds=cfg.worker_lease_seconds,
        max_event_retries=cfg.max_event_retries,
    )
    worker = AuditWorker(
        settings=cfg,
        session_factory=session_factory,
        audit_coordinator=audit_coordinator,
        claimer=claimer,
        worker_id=worker_id,
    )
    return worker, engine


def main() -> None:
    """Run the background auditing worker until SIGINT/SIGTERM."""
    cfg = get_settings()
    _configure_logging(cfg.log_level)
    worker, engine = build_worker(cfg)

    def _handle_signal(signum: int, _frame: FrameType | None) -> None:
        logger.info("Worker %s received signal %s; initiating shutdown", worker.worker_id, signum)
        worker.request_stop()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        worker.run_forever()
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
