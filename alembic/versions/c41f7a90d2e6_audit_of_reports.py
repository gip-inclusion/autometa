"""Un incident d'audit nomme les rapports et les versions où il a été lu ; chaque version lue est notée."""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c41f7a90d2e6"
down_revision: Union[str, Sequence[str], None] = "5b0e7d92c4a8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "audit_report_reads",
        sa.Column("report_id", sa.Integer(), nullable=False),
        sa.Column("report_version", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "untraced", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["audit_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("report_id", "report_version"),
    )
    op.create_table(
        "audit_finding_reports",
        sa.Column("finding_id", sa.Integer(), nullable=False),
        sa.Column("report_id", sa.Integer(), nullable=False),
        sa.Column("report_version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["finding_id"], ["audit_findings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("finding_id", "report_id", "report_version"),
    )
    op.create_index("idx_audit_finding_reports_report", "audit_finding_reports", ["report_id"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_audit_finding_reports_report", table_name="audit_finding_reports")
    op.drop_table("audit_finding_reports")
    op.drop_table("audit_report_reads")
