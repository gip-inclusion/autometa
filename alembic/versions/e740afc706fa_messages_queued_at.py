"""Heure d'écriture d'un message parti de la file d'attente ; NULL pour un message envoyé directement."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e740afc706fa"
down_revision: Union[str, Sequence[str], None] = "f38627eeb148"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("queued_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "queued_at")
