"""La question du tour auquel appartient le message Slack qui vit dans le fil."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "d4f1a8c36b27"
down_revision: Union[str, Sequence[str], None] = "b8d2f6a41c39"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("slack_question_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("conversations", "slack_question_id")
