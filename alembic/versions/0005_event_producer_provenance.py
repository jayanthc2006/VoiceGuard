"""Add authenticated event producer provenance columns to call_events.

Revision ID: 0005_event_producer_provenance
Revises: 0004_one_processing_per_call
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_event_producer_provenance"
down_revision: str | None = "0004_one_processing_per_call"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "call_events",
        sa.Column("producer_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "call_events",
        sa.Column(
            "producer_authenticated",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("call_events", "producer_authenticated")
    op.drop_column("call_events", "producer_id")
