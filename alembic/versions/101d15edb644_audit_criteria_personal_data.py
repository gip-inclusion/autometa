"""audit criteria personal data : the criteria whose findings are never told nor quoted outside the admin page."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "101d15edb644"
down_revision: Union[str, Sequence[str], None] = "640c1b13a7fb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "audit_criteria", sa.Column("personal_data", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("audit_criteria", "personal_data")
