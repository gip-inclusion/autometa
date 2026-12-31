"""Lecture du Backlog unifié pour rédiger un ticket : équipes, épics, tickets proches, auteur."""

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

from lib import ascii_text, notion
from web import config

# Why: Priorité, Période, Estimation et les statuts d'avancement de dev sont des décisions d'équipe.
ALLOWED_STATUSES = (
    "Bac à sable 🏝️",
    "stand-by",
    "𝗨𝗫 À faire",
    "Métier",
    "Cadrage",
    "𝗨𝗫/𝗗𝗘𝗩 Conception",
    "𝗨𝗫 Test utilisateur",
    "𝗨𝗫 À valider",
    "𝗗𝗘𝗩 Prêt à développer",
)
PM_ROLES = {"Responsable d'équipe", "Gestionnaire de produit", "Product Owner", "Produit", "Responsable de Mission"}
DESIGN_ROLES = {"Designer", "Design"}
DEV_ROLES = {"Dev", "Data", "Data analyst"}
STOP_WORDS = {
    "pour",
    "dans",
    "avec",
    "sans",
    "quand",
    "plus",
    "moins",
    "leur",
    "leurs",
    "cette",
    "afin",
    "afficher",
    "ajouter",
    "permettre",
    "pouvoir",
    "faire",
    "depuis",
    "apres",
    "avant",
    "entre",
    "tous",
    "toutes",
    "tout",
    "page",
    "ecran",
    "etre",
    "avoir",
    "lors",
    "aussi",
}


@dataclass(frozen=True)
class Author:
    name: str
    roles: list[str]
    teams: list[str]
    notion_id: str | None


def title(page: dict) -> str:
    """Titre d'une page, sans espaces aux bords."""
    return notion.extract_page_title(page).strip()


def relation_ids(page: dict, prop: str) -> list[str]:
    """Identifiants des pages liées par une relation."""
    return [r["id"] for r in page["properties"].get(prop, {}).get("relation", [])]


def backlog_schema() -> dict:
    """Bases Équipes et Épics, statuts et types du backlog, lus dans son schéma."""
    props = notion.notion_request("GET", f"databases/{config.NOTION_BACKLOG_DB}")["properties"]
    # Why: la colonne réelle s'appelle « Label » avec une espace finale ; on l'écrit sous son nom réel.
    names = {name.strip(): name for name in props}
    column = {name: props[real] for name, real in names.items()}
    return {
        "teams": column["Pizza team"]["relation"]["database_id"],
        "epics": column["Epic - feuille de route"]["relation"]["database_id"],
        "statuses": [o["name"] for o in column["Statut"]["select"]["options"]],
        "types": [o["name"] for o in column["Type"]["multi_select"]["options"]],
        "squads": [o["name"] for o in column["Squad(s) bizdev"]["multi_select"]["options"]],
        "labels": [o["name"] for o in column["Label"]["multi_select"]["options"]],
        "label_property": names["Label"],
        "columns": {name: prop["type"] for name, prop in props.items()},
    }


def list_templates(data_source_id: str) -> list[dict]:
    """Modèles d'une source de données, nom et identifiant."""
    response = notion.notion_request(
        "GET", f"data_sources/{data_source_id}/templates?page_size=100", version=notion.DATA_SOURCES_VERSION
    )
    return [{"id": t["id"], "name": t["name"]} for t in response["templates"]]


def active_teams(teams_database: str) -> list[dict]:
    """Équipes produit actives."""
    return notion.query_database(
        teams_database,
        filter={
            "and": [
                {"property": "Activité", "select": {"equals": "Actif"}},
                {"property": "Type", "select": {"equals": "Équipe produit"}},
            ]
        },
    )


def active_epics(epics_database: str) -> list[dict]:
    """Épics dont le statut n'est pas dans le groupe Complete (en prod, archivé…) du schéma de leur base."""
    status = notion.notion_request("GET", f"databases/{epics_database}")["properties"]["Statut"]["status"]
    done = next((g["option_ids"] for g in status["groups"] if g["name"] == "Complete"), None)
    if done is None:
        raise ValueError("Groupe Complete introuvable dans le schéma des épics")
    excluded = [
        {"property": "Statut", "status": {"does_not_equal": o["name"]}} for o in status["options"] if o["id"] in done
    ]
    return notion.query_database(epics_database, filter={"and": excluded} if excluded else None)


def recent_titles(team_id: str) -> list[str]:
    """Titres des 15 tickets non annulés et titrés les plus récents d'une équipe."""
    pages = notion.query_database(
        config.NOTION_BACKLOG_DB,
        filter={
            "and": [
                {"property": "Pizza team", "relation": {"contains": team_id}},
                {"property": "Statut", "select": {"does_not_equal": "Annulé"}},
                {"property": "Nom", "title": {"is_not_empty": True}},
            ]
        },
        sorts=[{"timestamp": "created_time", "direction": "descending"}],
        limit=15,
    )
    return [title(p) for p in pages]


def load_context() -> dict:
    """Schéma et modèles du backlog, équipes produit actives, avec leurs épics actifs et leurs titres de tickets récents."""
    schema = backlog_schema()
    teams = active_teams(schema["teams"])
    epics = active_epics(schema["epics"])
    data_source_id = notion.data_sources(config.NOTION_BACKLOG_DB)[0]["id"]
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "statuses": schema["statuses"],
        "types": schema["types"],
        "squads": schema["squads"],
        "labels": schema["labels"],
        "data_source_id": data_source_id,
        "templates": list_templates(data_source_id),
        "teams": [
            {
                "id": team["id"],
                "name": title(team),
                "epics": [
                    {"id": e["id"], "name": title(e)} for e in epics if team["id"] in relation_ids(e, "Pizza team")
                ],
                "recent_titles": recent_titles(team["id"]),
            }
            for team in teams
        ],
    }


def format_context(context: dict) -> str:
    """Le contexte du backlog en Markdown, pour l'agent."""
    lines = [
        f"# Backlog unifié (au {context['generated_at'][:10]})",
        "",
        "- Statuts proposables : " + " ; ".join(s for s in context["statuses"] if s in ALLOWED_STATUSES),
        "- Types : " + " ; ".join(context["types"]),
        "- Squads bizdev : " + " ; ".join(context["squads"]),
        "- Labels : " + " ; ".join(context["labels"]),
        "",
        "# Modèles du Backlog",
        "",
        *(f"- {t['name']} — {t['id']}" for t in context["templates"]),
        "",
        "# Équipes produit actives",
        "",
    ]
    for team in sorted(context["teams"], key=lambda e: e["name"]):
        lines.append(f"## {team['name']}")
        if team["epics"]:
            lines.append("- Épics actifs : " + " ; ".join(e["name"] for e in team["epics"]))
        if team["recent_titles"]:
            lines.append("- Tickets récents :")
            lines.extend(f"  - {t}" for t in team["recent_titles"])
        else:
            lines.append("- Tickets récents : aucun")
        lines.append("")
    return "\n".join(lines)


def normalize(text: str) -> str:
    """Texte en minuscules, sans accents."""
    return ascii_text.fold(text.replace("’", "'")).lower()


def keywords(text: str) -> list[str]:
    """Mots porteurs de sens d'un titre, sans doublon."""
    words: list[str] = []
    text = re.sub(r"^\s*\[[^\]]*\]\s*", "", text)
    for word in re.findall(r"[^\W\d_][\w-]{3,}", text):
        if normalize(word) not in STOP_WORDS and normalize(word) not in {normalize(m) for m in words}:
            words.append(word)
    return words[:8]


def find_duplicates(text: str) -> list[dict]:
    """Tickets non annulés dont le titre partage au moins la moitié des mots-clés de text (et deux), les plus proches d'abord."""
    words = keywords(text)
    if len(words) < 2:
        return []
    # Why: un mot-clé courant remonte une bonne partie du backlog ; on n'en lit que les tickets modifiés en dernier.
    pages = notion.query_database(
        config.NOTION_BACKLOG_DB,
        filter={
            "and": [
                {"property": "Statut", "select": {"does_not_equal": "Annulé"}},
                {"or": [{"property": "Nom", "title": {"contains": word}} for word in words]},
            ]
        },
        sorts=[{"timestamp": "last_edited_time", "direction": "descending"}],
        limit=300,
    )
    targets = {normalize(m) for m in words}
    # Why: seuil mesuré sur le backlog réel, voir la décision 3 de paved-road/rediger-ticket/definition-of-done.md.
    threshold = max(2, math.ceil(len(targets) / 2))
    scores = [(sum(1 for c in targets if re.search(rf"\b{re.escape(c)}", normalize(title(p)))), p) for p in pages]
    scores.sort(key=lambda score: score[0], reverse=True)
    return [
        {
            "title": title(p),
            "url": p.get("url", ""),
            "status": (p["properties"].get("Statut", {}).get("select") or {}).get("name", ""),
            "shared": shared,
        }
        for shared, p in scores[:5]
        if shared >= threshold
    ]


def notion_user(email: str) -> tuple[str, str] | None:
    """Identifiant et nom du compte Notion qui porte cet e-mail."""
    cursor = None
    while True:
        suffix = f"&start_cursor={quote(cursor, safe='')}" if cursor else ""
        response = notion.notion_request("GET", "users?page_size=100" + suffix)
        for account in response["results"]:
            if (
                account.get("type") == "person"
                and (account.get("person") or {}).get("email", "").lower() == email.lower()
            ):
                return account["id"], account.get("name", "")
        if not response.get("has_more"):
            return None
        cursor = response["next_cursor"]


def find_author(email: str) -> Author | None:
    """Rôles et équipes de l'auteur d'après l'Annuaire, et son compte Notion."""
    records = notion.query_database(
        config.NOTION_ANNUAIRE_DB, filter={"property": "Email", "email": {"equals": email}}, limit=1
    )
    account = notion_user(email)
    if not records and not account:
        return None
    props = notion.extract_page_properties(records[0]) if records else {}
    return Author(
        name=account[1] if account else title(records[0]),
        roles=props.get("Rôle") or [],
        teams=relation_ids(records[0], "🍕 Équipes") if records else [],
        notion_id=account[0] if account else None,
    )


def author_field(author: Author, target_teams: list[str]) -> str:
    """Propriété de personne où inscrire l'auteur, selon son rôle et l'équipe destinataire."""
    roles = set(author.roles)
    if roles & PM_ROLES:
        return "POM" if set(author.teams) & set(target_teams) else "Contributeurs"
    if roles & DESIGN_ROLES:
        return "UX"
    if roles & DEV_ROLES:
        return "Développeurs"
    return "Contributeurs"
