"""Le tableau de bord ouvert à côté de la conversation quand un message part : gardé en JSON sous la question, puis dit à l'agent."""

import json
import re
import unicodedata

from lib import prompts
from lib.variants import KEY_RE
from web.redaction import SENSITIVE_NAME, redact
from web.stores.dashboards import NamedDashboard

# Why: l'étiquette d'un champ est écrite pour son lecteur, en français ; ses accents sont retirés avant la lecture.
SECRET_LABEL = re.compile(
    rf"{SENSITIVE_NAME}|(?i:(?:.*_)?(?:mot_de_passe|jeton|clef?_(?:d_)?(?:api|acces)|clef?_secrete)(?:_.*)?)"
)
# Why: « Pass IAE », `statut_pass` : ici, « pass » dans un nom plus long est le PASS IAE, sauf dans ces deux noms.
PASS_IAE = re.compile(r"(?i)(?!^(?:(?:db|user)_)?pass$)^(.*_)?pass(_.*)?$")


def line(value: object, limit: int) -> str:
    """Un texte venu de la page sur une seule ligne, sans caractère invisible ni secret, borné."""
    # Why: borné avant le masquage, pour qu'un texte démesuré ne soit pas relu en entier.
    whole = "".join(c for c in " ".join(str(value)[: 4 * limit].split()) if c.isprintable())
    whole = redact(whole)
    return whole if len(whole) <= limit else f"{whole[:limit]}…"


def says_secret(name: str) -> bool:
    """Si un nom de paramètre ou l'étiquette d'un champ annonce un secret."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    words = PASS_IAE.sub(r"\1\2", re.sub(r"\W+", "_", plain).strip("_"))
    return bool(SECRET_LABEL.fullmatch(words.strip("_")))


def pairs(found: object) -> list[tuple[str, str]]:
    """Les vingt premiers couples (nom, valeur) lisibles de ce que la page envoie."""
    listed = found if isinstance(found, list) else []
    read = [(line(p[0], 80), line(p[1], 200)) for p in listed[:20] if isinstance(p, list) and len(p) == 2]
    # Why: dit à part de son nom, un secret de forme quelconque ne se reconnaît plus.
    return [(name, "***" if says_secret(name) else value) for name, value in read if name and value]


def attached(dashboard: NamedDashboard, page: dict, author: str) -> str:
    """Ce que montre la page du tableau `dashboard`, borné, et s'il est à `author`, tel qu'on le garde sous sa question."""
    params = page.get("params")
    # Why: seul un jeton bien formé entre dans l'adresse ; le reste de la page n'est jamais recopié hors des données.
    given = (
        [p[1] for p in params if isinstance(p, list) and len(p) == 2 and p[0] == "q"]
        if isinstance(params, list)
        else []
    )
    token = next((q for q in given if isinstance(q, str) and KEY_RE.fullmatch(q)), "")
    tabs = page.get("tabs")
    owner, email = dashboard.owner, dashboard.owner_email
    named = owner if owner == email else f"{owner} ({email})"
    return json.dumps(
        {
            "slug": dashboard.slug,
            "title": line(dashboard.title, 200),
            "owner": line(named, 160),
            "own": dashboard.is_owned_by(author),
            "address": f"/interactive/{dashboard.slug}/{f'?q={token}' if token else ''}",
            "params": pairs(params),
            "tabs": [t for t in (line(tab, 80) for tab in tabs[:5]) if t] if isinstance(tabs, list) else [],
            "controls": pairs(page.get("controls")),
            "unsaid": unsaid if isinstance(unsaid := page.get("unsaid"), int) and 0 < unsaid < 1000 else 0,
        },
        ensure_ascii=False,
    )


def displayed(shown: dict) -> list[str]:
    """Ce que la page affichait, une ligne par onglet, réglage ou paramètre d'adresse."""
    return [
        *(f"Onglet actif : {tab}" for tab in shown["tabs"]),
        *(f"{label} : {value}" for label, value in shown["controls"]),
        *(f"Paramètre d'adresse {name} : {value}" for name, value in shown["params"]),
        *([f"Et {shown['unsaid']} autres réglages, non repris ici"] if shown.get("unsaid") else []),
    ]


def belonging(shown: dict) -> str:
    """À qui est le tableau, et ce que cela demande à l'agent."""
    return prompts.prompt("dashboard_own" if shown["own"] else "dashboard_of_another", owner=shown["owner"])


def recalled(context: str) -> str:
    """Le tableau ouvert lors d'une question que l'agent n'a pas vue : son adresse et à qui il est, sans ce qu'il affichait."""
    shown = json.loads(context)
    # Why: la question peut être d'un autre que la personne qui écrit maintenant ; seul le nom du propriétaire reste vrai.
    return f"[tableau de bord ouvert] {shown['address']}\n{prompts.prompt('dashboard_owner', owner=shown['owner'])}"


def prompt(context: str | None, request: str, question: str | None = None) -> str:
    """La demande telle que l'agent la lit : le tableau ouvert d'abord, ou celui de `question`, partie juste avant elle."""
    if not context:
        return request
    shown = json.loads(context)
    said = {"slug": shown["slug"], "address": shown["address"], "belongs": belonging(shown)}
    if question is None:
        head = prompts.prompt("dashboard_context", **said)
    else:
        head = prompts.prompt("dashboard_of_earlier", question=line(question, 200), **said)
    lines = [f"> {said}" for said in (f"Titre : {shown['title']}", *displayed(shown))]
    return "\n".join([head, "", *lines, "", f"User request: {request}"])
