"""audit triage : the theme of an issue, who decided on it and when, and who grouped a finding by hand."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c7e2a15f4d08"
down_revision: Union[str, Sequence[str], None] = "b506188070a0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("audit_findings", sa.Column("grouped_by", sa.Text(), nullable=True))
    op.add_column("audit_issues", sa.Column("theme", sa.Text(), server_default="", nullable=False))
    op.add_column("audit_issues", sa.Column("decided_by", sa.Text(), nullable=True))
    op.add_column("audit_issues", sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_issues", "decided_at")
    op.drop_column("audit_issues", "decided_by")
    op.drop_column("audit_issues", "theme")
    op.drop_column("audit_findings", "grouped_by")
