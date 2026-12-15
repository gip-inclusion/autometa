"""audit nightly : the batches, heartbeat and error of a run, and the observations outside the grid."""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d9b3f6a82c17"
down_revision: Union[str, Sequence[str], None] = "c7e2a15f4d08"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "audit_observations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("symptom", sa.Text(), nullable=False),
        sa.Column("mechanism", sa.Text(), nullable=False),
        sa.Column("why_serious", sa.Text(), nullable=False),
        sa.Column("detection", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["audit_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_audit_observations_run", "audit_observations", ["run_id"], unique=False)
    op.add_column(
        "audit_runs",
        sa.Column(
            "batches", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
    )
    op.add_column("audit_runs", sa.Column("error", sa.Text(), nullable=True))
    op.add_column("audit_runs", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_runs", "heartbeat_at")
    op.drop_column("audit_runs", "error")
    op.drop_column("audit_runs", "batches")
    op.drop_index("idx_audit_observations_run", table_name="audit_observations")
    op.drop_table("audit_observations")
