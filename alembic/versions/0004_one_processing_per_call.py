"""Enforce at most one active PROCESSING event per call session via partial unique index.

Revision ID: 0004_one_processing_per_call
Revises: 0003_retry_backoff_dlq
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_one_processing_per_call"
down_revision: str | None = "0003_retry_backoff_dlq"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "uq_call_events_one_processing_per_session"


def upgrade() -> None:
    conn = op.get_bind()
    duplicates = conn.execute(
        sa.text(
            "SELECT call_session_id, COUNT(*) AS cnt "
            "FROM call_events "
            "WHERE processing_status = 'PROCESSING' "
            "GROUP BY call_session_id "
            "HAVING COUNT(*) > 1"
        )
    ).fetchall()
    if duplicates:
        details = ", ".join(f"{row[0]} ({row[1]} rows)" for row in duplicates[:10])
        raise RuntimeError(
            f"Cannot create {INDEX_NAME}: found call_sessions with multiple active "
            f"PROCESSING events: {details}. Allow active workers to drain or run "
            "stale-lease recovery before retrying migration 0004_one_processing_per_call."
        )

    op.create_index(
        INDEX_NAME,
        "call_events",
        ["call_session_id"],
        unique=True,
        postgresql_where=sa.text("processing_status = 'PROCESSING'"),
        sqlite_where=sa.text("processing_status = 'PROCESSING'"),
    )


def downgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="call_events")
