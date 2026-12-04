"""Add retry scheduling, failure classification, and dead-letter columns to call_events.

Revision ID: 0003_retry_backoff_dlq
Revises: 0002_worker_queue_and_heartbeats
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_retry_backoff_dlq"
down_revision: str | None = "0002_worker_queue_and_heartbeats"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("call_events") as batch_op:
        batch_op.add_column(sa.Column("failure_kind", sa.String(length=32), nullable=True))
        batch_op.add_column(
            sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("dead_lettered_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("dead_letter_reason", sa.Text(), nullable=True))

    op.create_index(
        "ix_call_events_status_next_retry",
        "call_events",
        ["processing_status", "next_retry_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_call_events_status_next_retry", table_name="call_events")

    with op.batch_alter_table("call_events") as batch_op:
        batch_op.drop_column("dead_letter_reason")
        batch_op.drop_column("dead_lettered_at")
        batch_op.drop_column("next_retry_at")
        batch_op.drop_column("failure_kind")
