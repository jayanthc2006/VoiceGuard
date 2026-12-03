"""Initial VoiceGuard audit persistence schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "call_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("external_call_id", sa.String(length=128), nullable=False),
        sa.Column("agent_id", sa.String(length=128), nullable=False),
        sa.Column("highest_decision", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_call_sessions")),
        sa.UniqueConstraint("external_call_id", name=op.f("uq_call_sessions_external_call_id")),
    )
    op.create_index(op.f("ix_call_sessions_agent_id"), "call_sessions", ["agent_id"], unique=False)
    op.create_index(
        op.f("ix_call_sessions_external_call_id"),
        "call_sessions",
        ["external_call_id"],
        unique=True,
    )

    op.create_table(
        "policy_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("policy_name", sa.String(length=128), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_critical", sa.Boolean(), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("config_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_policy_versions")),
        sa.UniqueConstraint("policy_name", "version", name="uq_policy_versions_name_version"),
    )
    op.create_index(
        op.f("ix_policy_versions_is_active"), "policy_versions", ["is_active"], unique=False
    )

    op.create_table(
        "call_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("call_session_id", sa.Uuid(), nullable=False),
        sa.Column("external_call_id", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("actor", sa.String(length=32), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processing_status", sa.String(length=32), nullable=False),
        sa.Column("event_decision", sa.String(length=16), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["call_session_id"],
            ["call_sessions.id"],
            name=op.f("fk_call_events_call_session_id_call_sessions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_call_events")),
        sa.UniqueConstraint(
            "external_call_id", "idempotency_key", name="uq_call_events_call_idempotency"
        ),
        sa.UniqueConstraint(
            "external_call_id", "sequence_number", name="uq_call_events_call_sequence"
        ),
    )
    op.create_index(
        op.f("ix_call_events_call_session_id"), "call_events", ["call_session_id"], unique=False
    )
    op.create_index(
        op.f("ix_call_events_external_call_id"), "call_events", ["external_call_id"], unique=False
    )
    op.create_index(
        op.f("ix_call_events_processing_status"),
        "call_events",
        ["processing_status"],
        unique=False,
    )
    op.create_index(
        "ix_call_events_status_created",
        "call_events",
        ["processing_status", "created_at"],
        unique=False,
    )

    op.create_table(
        "audit_findings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("call_session_id", sa.Uuid(), nullable=False),
        sa.Column("call_event_id", sa.Uuid(), nullable=False),
        sa.Column("policy_version_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("rule_id", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("is_critical", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["call_event_id"],
            ["call_events.id"],
            name=op.f("fk_audit_findings_call_event_id_call_events"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["call_session_id"],
            ["call_sessions.id"],
            name=op.f("fk_audit_findings_call_session_id_call_sessions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["policy_version_id"],
            ["policy_versions.id"],
            name=op.f("fk_audit_findings_policy_version_id_policy_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_findings")),
        sa.UniqueConstraint(
            "call_event_id",
            "policy_version_id",
            "rule_id",
            name="uq_audit_findings_event_policy_rule",
        ),
    )
    op.create_index(
        op.f("ix_audit_findings_call_event_id"), "audit_findings", ["call_event_id"], unique=False
    )
    op.create_index(
        op.f("ix_audit_findings_call_session_id"),
        "audit_findings",
        ["call_session_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_audit_findings_policy_version_id"),
        "audit_findings",
        ["policy_version_id"],
        unique=False,
    )

    op.create_table(
        "audit_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("call_session_id", sa.Uuid(), nullable=False),
        sa.Column("call_event_id", sa.Uuid(), nullable=False),
        sa.Column("policy_version_id", sa.Uuid(), nullable=True),
        sa.Column("final_decision", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["call_event_id"],
            ["call_events.id"],
            name=op.f("fk_audit_runs_call_event_id_call_events"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["call_session_id"],
            ["call_sessions.id"],
            name=op.f("fk_audit_runs_call_session_id_call_sessions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["policy_version_id"],
            ["policy_versions.id"],
            name=op.f("fk_audit_runs_policy_version_id_policy_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_runs")),
    )
    op.create_index(
        op.f("ix_audit_runs_call_event_id"), "audit_runs", ["call_event_id"], unique=False
    )
    op.create_index(
        op.f("ix_audit_runs_call_session_id"), "audit_runs", ["call_session_id"], unique=False
    )
    op.create_index(
        op.f("ix_audit_runs_policy_version_id"),
        "audit_runs",
        ["policy_version_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_audit_runs_policy_version_id"), table_name="audit_runs")
    op.drop_index(op.f("ix_audit_runs_call_session_id"), table_name="audit_runs")
    op.drop_index(op.f("ix_audit_runs_call_event_id"), table_name="audit_runs")
    op.drop_table("audit_runs")

    op.drop_index(op.f("ix_audit_findings_policy_version_id"), table_name="audit_findings")
    op.drop_index(op.f("ix_audit_findings_call_session_id"), table_name="audit_findings")
    op.drop_index(op.f("ix_audit_findings_call_event_id"), table_name="audit_findings")
    op.drop_table("audit_findings")

    op.drop_index("ix_call_events_status_created", table_name="call_events")
    op.drop_index(op.f("ix_call_events_processing_status"), table_name="call_events")
    op.drop_index(op.f("ix_call_events_external_call_id"), table_name="call_events")
    op.drop_index(op.f("ix_call_events_call_session_id"), table_name="call_events")
    op.drop_table("call_events")

    op.drop_index(op.f("ix_policy_versions_is_active"), table_name="policy_versions")
    op.drop_table("policy_versions")

    op.drop_index(op.f("ix_call_sessions_external_call_id"), table_name="call_sessions")
    op.drop_index(op.f("ix_call_sessions_agent_id"), table_name="call_sessions")
    op.drop_table("call_sessions")
