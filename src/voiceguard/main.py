"""FastAPI application factory and lifespan management."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError

from voiceguard.api.routes import (
    events_router,
    health_router,
    metrics_router,
    policies_router,
)
from voiceguard.config import Settings, get_settings
from voiceguard.db import Base
from voiceguard.db.session import build_engine, build_session_factory
from voiceguard.policy import FailClosedPolicyCoordinator, ensure_default_policy_version
from voiceguard.services import AuditCoordinator, EventIngestionService, MetricsCollector

# ---------------------------------------------------------------------------
# Logging: `VOICEGUARD_LOG_LEVEL` is applied once, when the app object is created.
#
# This intentionally configures the root logger rather than uvicorn's loggers, so
# the setting takes effect for application modules without depending on how the
# process was launched (uvicorn CLI, `python -m`, or a test harness). Uvicorn's own
# loggers remain under its control (uvicorn installs its own handlers); their level
# can additionally be steered with `--log-level` if different filtering is needed.
# `force` is left at its default so any handlers a host (e.g. pytest) has already
# installed are preserved.
# ---------------------------------------------------------------------------
_logging_configured = False


def _configure_logging(level_name: str) -> None:
    """Apply the configured log level to the root logger exactly once per process."""
    global _logging_configured
    if _logging_configured:
        return
    numeric_level = getattr(logging, level_name.upper(), None)
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    logging.getLogger().setLevel(numeric_level)
    _logging_configured = True


def create_app(
    settings: Settings | None = None,
    *,
    init_schema: bool = False,
    seed_default_policy: bool = True,
) -> FastAPI:
    """Create and configure a VoiceGuard FastAPI application instance."""
    cfg = settings or get_settings()
    _configure_logging(cfg.log_level)
    engine = build_engine(cfg)
    session_factory = build_session_factory(engine)
    metrics = MetricsCollector()
    policy_coordinator = FailClosedPolicyCoordinator(fail_closed=cfg.fail_closed)
    audit_coordinator = AuditCoordinator(
        settings=cfg,
        policy_coordinator=policy_coordinator,
        metrics=metrics,
    )
    ingestion_service = EventIngestionService(audit_coordinator=audit_coordinator)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if init_schema:
            Base.metadata.create_all(bind=engine)
        if seed_default_policy:
            with session_factory() as session:
                try:
                    ensure_default_policy_version(session, cfg)
                except SQLAlchemyError:
                    # Allow app startup even if migrations have not run yet; /ready reports 503.
                    session.rollback()
        yield
        engine.dispose()

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description="Continuous AI Voice Agent Safety & Invariant Verification Framework",
        lifespan=lifespan,
    )
    if cfg.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_allowed_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type", "Accept"],
        )
    app.state.settings = cfg
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.metrics = metrics
    app.state.policy_coordinator = policy_coordinator
    app.state.audit_coordinator = audit_coordinator
    app.state.ingestion_service = ingestion_service

    app.include_router(health_router)
    app.include_router(events_router)
    app.include_router(policies_router)
    app.include_router(metrics_router)

    return app


app = create_app()
