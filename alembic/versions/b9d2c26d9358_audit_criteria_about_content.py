"""audit criteria about content : the criteria whose findings say an answer is wrong."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b9d2c26d9358"
down_revision: Union[str, Sequence[str], None] = "2b7e94c0d1a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "audit_criteria", sa.Column("about_content", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("audit_criteria", "about_content")
