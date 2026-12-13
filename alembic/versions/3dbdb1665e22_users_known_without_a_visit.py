"""Une personne connue sans être jamais venue : ses dates de visite peuvent rester vides."""

from typing import Sequence, Union

from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "3dbdb1665e22"
down_revision: Union[str, Sequence[str], None] = "c5e9a2d74f18"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = ("first_seen_at", "last_seen_at")


def upgrade() -> None:
    for column in COLUMNS:
        op.alter_column("users", column, existing_type=postgresql.TIMESTAMP(timezone=True), nullable=True)


def downgrade() -> None:
    # Why: l'ancien schéma exige une date ; une personne jamais venue y prend celle du retour arrière.
    op.execute(
        "UPDATE users SET first_seen_at = coalesce(first_seen_at, now()), last_seen_at = coalesce(last_seen_at, now())"
    )
    for column in COLUMNS:
        op.alter_column("users", column, existing_type=postgresql.TIMESTAMP(timezone=True), nullable=False)
