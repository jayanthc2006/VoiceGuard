"""Health and readiness API schemas."""

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Liveness response payload."""

    status: str
    service: str
    version: str


class ReadinessResponse(BaseModel):
    """Readiness response detailing database, critical policy, and worker availability."""

    status: str
    database_ready: bool
    critical_policy_ready: bool
    active_policy_version: str | None = None
    audit_mode: str = "sync"
    worker_ready: bool | None = None
    active_workers: int = 0
