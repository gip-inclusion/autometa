"""audit told correction : the correction an admin approved for a finding, the one shown in its conversation."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "640c1b13a7fb"
down_revision: Union[str, Sequence[str], None] = "e5a1c9d47b30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("audit_findings", sa.Column("told_correction", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_findings", "told_correction")
