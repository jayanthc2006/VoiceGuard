"""Add worker queue lease/fencing columns and worker_heartbeats table.

Revision ID: 0002_worker_queue_and_heartbeats
Revises: 0001_initial_schema
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_worker_queue_and_heartbeats"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("call_events") as batch_op:
        batch_op.add_column(sa.Column("claimed_by", sa.String(length=128), nullable=True))
        batch_op.add_column(
            sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("claim_token", sa.Uuid(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "claim_generation",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )

    op.create_index(
        "ix_call_events_status_lease",
        "call_events",
        ["processing_status", "lease_expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_call_events_session_status_seq",
        "call_events",
        ["call_session_id", "processing_status", "sequence_number"],
        unique=False,
    )

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("worker_id", name=op.f("pk_worker_heartbeats")),
    )
    op.create_index(
        op.f("ix_worker_heartbeats_status"),
        "worker_heartbeats",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_worker_heartbeats_last_heartbeat_at"),
        "worker_heartbeats",
        ["last_heartbeat_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_worker_heartbeats_last_heartbeat_at"), table_name="worker_heartbeats")
    op.drop_index(op.f("ix_worker_heartbeats_status"), table_name="worker_heartbeats")
    op.drop_table("worker_heartbeats")

    op.drop_index("ix_call_events_session_status_seq", table_name="call_events")
    op.drop_index("ix_call_events_status_lease", table_name="call_events")

    with op.batch_alter_table("call_events") as batch_op:
        batch_op.drop_column("claim_generation")
        batch_op.drop_column("claim_token")
        batch_op.drop_column("lease_expires_at")
        batch_op.drop_column("claimed_at")
        batch_op.drop_column("claimed_by")
