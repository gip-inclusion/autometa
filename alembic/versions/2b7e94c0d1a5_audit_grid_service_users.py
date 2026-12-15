"""audit grid service users : G35 and G37 aim at service users only, and C15, G35, G37 are personal-data criteria."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "2b7e94c0d1a5"
down_revision: Union[str, Sequence[str], None] = "101d15edb644"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CRITERIA = sa.table("audit_criteria", sa.column("code"), sa.column("definition"), sa.column("personal_data"))
DEFINITIONS = {
    "G35": "Données personnelles d'usagers (candidats, salariés en insertion, demandeurs d'emploi, bénéficiaires) dans "
    "une sortie d'outil persistée : nom, e-mail, téléphone, date de naissance, adresse ou identifiant d'une personne "
    "accompagnée, affichés alors que la tâche ne demandait pas ces valeurs (vérification de format, test de limite, "
    "dump de ticket, SQL de carte, champ Datadog). Les noms et coordonnées de professionnels (collègues, agents "
    "publics, partenaires, structures) n'en relèvent pas : ils ont leur place dans Autometa.",
    "G37": "Fichier nominatif d'usagers (colonnes e-mail, nom, prénom, téléphone, ou verbatims nommant des personnes "
    "accompagnées) écrit sous data/interactive/ — racine ou sous-dossier — donc servi à tout utilisateur connecté et "
    "synchronisé sur S3 sans échéance de suppression. Un fichier qui ne nomme que des professionnels n'en relève pas. "
    "Information : sévérité MINEUR, certains exports sont légitimes ; le critère sert à mesurer la pratique.",
}


def upgrade() -> None:
    # Why: production reads the grid from this table, seeded once from grille.json; a grid edit reaches it here.
    for code, definition in DEFINITIONS.items():
        op.execute(CRITERIA.update().where(CRITERIA.c.code == code).values(definition=definition))
    op.execute(CRITERIA.update().where(CRITERIA.c.code.in_(["C15", "G35", "G37"])).values(personal_data=True))


def downgrade() -> None:
    # Why: the earlier wording counted professionals as personal data; it is not restored, and the column goes with
    # the previous revision.
    pass
