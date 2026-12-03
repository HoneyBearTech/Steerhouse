"""A cancel that can't get its run's row lock quickly (the run's job is being prepared) is
written down beside the run, one per run, and applied by whoever locks the run next.

Downgrading drops the table: cancels written down and not yet applied are lost.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-03 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "run_cancel_requests",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("requested_by", sa.String(length=150), nullable=False),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name=op.f("fk_run_cancel_requests_run_id_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_run_cancel_requests")),
    )


def downgrade() -> None:
    op.drop_table("run_cancel_requests")
