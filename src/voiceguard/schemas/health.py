"""Health and readiness API schemas."""

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Liveness response payload."""

    status: str
    service: str
    version: str


class ReadinessResponse(BaseModel):
    """Readiness response detailing database and critical policy availability."""

    status: str
    database_ready: bool
    critical_policy_ready: bool
    active_policy_version: str | None = None
