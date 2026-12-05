"""Relational models for VoiceGuard audit persistence."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from voiceguard.db.base import Base, TimestampMixin, utc_now
from voiceguard.domain import Decision, ProcessingStatus


class CallSession(TimestampMixin, Base):
    """Represents a single voice agent call session and its monotonic decision."""

    __tablename__ = "call_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    external_call_id: Mapped[str] = mapped_column(
        String(128), nullable=False, unique=True, index=True
    )
    agent_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    highest_decision: Mapped[str] = mapped_column(
        String(16), nullable=False, default=Decision.ALLOW.value
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ACTIVE")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    events: Mapped[list["CallEvent"]] = relationship(
        back_populates="call_session",
        order_by="CallEvent.sequence_number",
    )
    findings: Mapped[list["AuditFinding"]] = relationship(back_populates="call_session")
    audit_runs: Mapped[list["AuditRun"]] = relationship(back_populates="call_session")


class CallEvent(TimestampMixin, Base):
    """Normalized conversation or tool-action event with idempotency constraints."""

    __tablename__ = "call_events"
    __table_args__ = (
        UniqueConstraint(
            "external_call_id",
            "idempotency_key",
            name="uq_call_events_call_idempotency",
        ),
        UniqueConstraint(
            "external_call_id",
            "sequence_number",
            name="uq_call_events_call_sequence",
        ),
        Index("ix_call_events_status_created", "processing_status", "created_at"),
        Index("ix_call_events_status_lease", "processing_status", "lease_expires_at"),
        Index("ix_call_events_status_next_retry", "processing_status", "next_retry_at"),
        Index(
            "ix_call_events_session_status_seq",
            "call_session_id",
            "processing_status",
            "sequence_number",
        ),
        Index(
            "uq_call_events_one_processing_per_session",
            "call_session_id",
            unique=True,
            postgresql_where=text("processing_status = 'PROCESSING'"),
            sqlite_where=text("processing_status = 'PROCESSING'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    call_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("call_sessions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    external_call_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    processing_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ProcessingStatus.PENDING.value, index=True
    )
    event_decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    claim_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    claim_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    failure_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    dead_lettered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    dead_letter_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    producer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    producer_authenticated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    call_session: Mapped[CallSession] = relationship(back_populates="events")
    findings: Mapped[list["AuditFinding"]] = relationship(back_populates="call_event")
    audit_runs: Mapped[list["AuditRun"]] = relationship(back_populates="call_event")


class PolicyVersion(TimestampMixin, Base):
    """Versioned safety policy definition with SHA-256 configuration digest."""

    __tablename__ = "policy_versions"
    __table_args__ = (
        UniqueConstraint("policy_name", "version", name="uq_policy_versions_name_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    policy_name: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    is_critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)

    findings: Mapped[list["AuditFinding"]] = relationship(back_populates="policy_version")
    audit_runs: Mapped[list["AuditRun"]] = relationship(back_populates="policy_version")


class AuditFinding(TimestampMixin, Base):
    """Durable policy violation or review finding linked to its call, event, and policy."""

    __tablename__ = "audit_findings"
    __table_args__ = (
        UniqueConstraint(
            "call_event_id",
            "policy_version_id",
            "rule_id",
            name="uq_audit_findings_event_policy_rule",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    call_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("call_sessions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    call_event_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("call_events.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    policy_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("policy_versions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    is_critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    call_session: Mapped[CallSession] = relationship(back_populates="findings")
    call_event: Mapped[CallEvent] = relationship(back_populates="findings")
    policy_version: Mapped[PolicyVersion] = relationship(back_populates="findings")


class AuditRun(TimestampMixin, Base):
    """Execution ledger for every policy evaluation attempt."""

    __tablename__ = "audit_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    call_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("call_sessions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    call_event_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("call_events.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    policy_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("policy_versions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    final_decision: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    call_session: Mapped[CallSession] = relationship(back_populates="audit_runs")
    call_event: Mapped[CallEvent] = relationship(back_populates="audit_runs")
    policy_version: Mapped[PolicyVersion | None] = relationship(back_populates="audit_runs")


class WorkerHeartbeat(TimestampMixin, Base):
    """Durable liveness and progress heartbeat for background auditing workers."""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    processed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    failed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
