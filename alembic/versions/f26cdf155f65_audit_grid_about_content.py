"""audit grid about content : the fourteen criteria whose findings say an answer is wrong or unreliable."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "f26cdf155f65"
down_revision: Union[str, Sequence[str], None] = "b9d2c26d9358"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CRITERIA = sa.table("audit_criteria", sa.column("code"), sa.column("about_content"))
ABOUT_CONTENT = ["A1", "A2", "A4", "D16", "D18", "D19", "F25", "F26", "F27", "G29", "G30", "G31", "G32", "G34"]


def upgrade() -> None:
    # Why: production reads the grid from this table, seeded once from grille.json; a grid edit reaches it here.
    op.execute(CRITERIA.update().where(CRITERIA.c.code.in_(ABOUT_CONTENT)).values(about_content=True))


def downgrade() -> None:
    # Why: the column goes with the previous revision.
    pass
