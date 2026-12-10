"""Les textes donnés aux modèles, rangés dans prompts/ plutôt que dans le code."""

import re
from functools import cache
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parents[1] / "prompts"


@cache
def text(name: str) -> str:
    """Le texte de prompts/<name>.md, lu une fois par processus : une modification sur disque n'est jamais relue."""
    # Why: l'agent a Bash dans un conteneur partagé ; un prompt réécrit par un tour piégé ne doit pas devenir les
    # consignes des tours suivants. Comme le code, un prompt ne change qu'au redéploiement.
    return (DIRECTORY / f"{name}.md").read_text().strip()


def prompt(name: str, **values: object) -> str:
    """Le texte de prompts/<name>.md, chaque {clé} donnée remplacée par sa valeur en une seule passe."""
    # Why: une seule passe, pour qu'une valeur insérée (le contenu d'un fichier, une demande) qui contient
    # elle-même « {clé} » ne soit pas remplacée à son tour ; les accolades d'un exemple JSON restent intactes.
    return re.sub(r"\{(\w+)\}", lambda found: str(values.get(found[1], found[0])), text(name))
