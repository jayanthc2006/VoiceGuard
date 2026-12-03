"""FastAPI dependency providers bound to application state."""

from collections.abc import Generator

from fastapi import Request
from sqlalchemy.orm import Session

from voiceguard.config import Settings
from voiceguard.policy import FailClosedPolicyCoordinator
from voiceguard.services import AuditCoordinator, EventIngestionService, MetricsCollector


def get_app_settings(request: Request) -> Settings:
    """Return runtime Settings stored on FastAPI app state."""
    return request.app.state.settings


def get_db(request: Request) -> Generator[Session, None, None]:
    """Yield a database session from the app's sessionmaker."""
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_ingestion_service(request: Request) -> EventIngestionService:
    """Return EventIngestionService singleton from app state."""
    return request.app.state.ingestion_service


def get_audit_coordinator(request: Request) -> AuditCoordinator:
    """Return AuditCoordinator singleton from app state."""
    return request.app.state.audit_coordinator


def get_policy_coordinator(request: Request) -> FailClosedPolicyCoordinator:
    """Return FailClosedPolicyCoordinator singleton from app state."""
    return request.app.state.policy_coordinator


def get_metrics_collector(request: Request) -> MetricsCollector:
    """Return MetricsCollector singleton from app state."""
    return request.app.state.metrics
