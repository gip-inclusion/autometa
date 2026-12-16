"""Crée le ticket dans le Backlog unifié ; sans --go, montre seulement ce qui serait créé."""

import argparse
import json
import sys
from pathlib import Path

import httpx

from lib import backlog, backlog_creation, backlog_storage, notion
from skills.draft_ticket.scripts.common import ORDINARY_PAGE, check_config, conversation_folder, template_ids
from web import config

LIST_FIELDS = ("teams", "types")


def check_fields(draft: dict) -> None:
    if not isinstance(draft, dict):
        raise ValueError("Le brouillon doit être un objet JSON")
    body = () if draft.get("template") else ("body",)
    for field in ("title", *body, "status", *LIST_FIELDS):
        if not draft.get(field):
            raise ValueError(f"Champ manquant dans le brouillon : {field}")
    for field in (*LIST_FIELDS, "squads", "labels"):
        values = draft.get(field, [])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError(f"Le champ {field} du brouillon doit être une liste de textes")
    if not isinstance(draft.get("doc_update", False), bool):
        raise ValueError("Le champ doc_update du brouillon doit être true ou false")
    if draft.get("template"):
        if draft.get("body"):
            raise ValueError("Avec un modèle, le contenu va dans sections, pas dans body")
        sections = draft.get("sections")
        if not sections or not isinstance(sections, dict) or not all(isinstance(v, str) for v in sections.values()):
            raise ValueError("Le champ sections du brouillon doit être un objet non vide : rubrique → Markdown")
        if not isinstance(draft.get("tail") or "", str):
            raise ValueError("Le champ tail du brouillon doit être un texte")


def opening(blocks: list[dict]) -> str:
    """Texte brut du premier paragraphe, le marqueur Autometa compris."""
    first = next(b for b in blocks if b["type"] == "paragraph")
    return "".join(
        backlog_creation.MARKER if t["type"] == "mention" else t["text"]["content"]
        for t in first["paragraph"]["rich_text"]
    )


def resolve(draft: dict, context: dict, author: backlog.Author | None) -> backlog_creation.Ticket:
    check_fields(draft)
    teams = {e["name"]: e for e in context["teams"]}
    unknown = [n for n in draft["teams"] if n not in teams]
    if unknown:
        raise ValueError(f"Équipe inconnue : {', '.join(unknown)}")
    ids = [teams[n]["id"] for n in draft["teams"]]
    template = None
    if draft.get("template"):
        try:
            template = notion.db_id_from_url(draft["template"])
        except ValueError as error:
            raise ValueError(f"Ce n'est pas un lien de page Notion : {draft['template']}") from error
    epic = None
    if draft.get("epic"):
        epics = {e["name"]: e["id"] for n in draft["teams"] for e in teams[n]["epics"]}
        if draft["epic"] not in epics:
            raise ValueError(f"Épic inconnu pour ces équipes : {draft['epic']}")
        epic = epics[draft["epic"]]
    return backlog_creation.Ticket(
        title=draft["title"],
        body=draft.get("body") or "",
        teams=ids,
        status=draft["status"],
        types=draft["types"],
        figma=draft.get("figma") or None,
        epic=epic,
        squads=draft.get("squads", []),
        labels=draft.get("labels", []),
        doc_update=draft.get("doc_update", False),
        author_field=draft.get("author_field") or (backlog.author_field(author, ids) if author else None),
        author_notion_id=author.notion_id if author else None,
        names={**{teams[n]["id"]: n for n in draft["teams"]}, **({epic: draft["epic"]} if epic else {})},
        template=template,
        sections=draft.get("sections") or {},
        tail=draft.get("tail") or "",
        is_backlog_template=template in template_ids(context),
    )


def template_lines(ticket: backlog_creation.Ticket, plan: backlog_creation.Plan, context: dict) -> list[str]:
    """Ce que la page pose, ce que le brouillon remplace ou vide, puis le ticket rubrique par rubrique."""
    names = {page["id"]: page["name"] for team in context["teams"] for page in (team, *team["epics"])}
    shown = {
        name: [names.get(v, v) for v in value] if isinstance(value, list) else value
        for name, value in plan.presets.items()
    }
    presets = json.dumps(shown, ensure_ascii=False) if shown else "rien"
    replaced = (
        ", ".join(
            name if any(value.values()) else f"{name} (vidé)"
            for name, value in plan.properties.items()
            if name in plan.presets or not any(value.values())
        )
        or "rien"
    )
    lines = [f"La page pose : {presets}", f"Le brouillon remplace : {replaced}"]
    lines += [f"## {section.title} : {len(blocks)} blocs" for section, blocks in plan.fills]
    lines.append(opening(plan.fills[0][1]))
    if plan.tail:
        lines.append(f"Fin du ticket : {len(plan.tail)} blocs")
    if plan.follow_up:
        lines.append(f"Rubriques de suivi laissées vides : {', '.join(plan.follow_up)}")
    if not ticket.is_backlog_template:
        lines.append(ORDINARY_PAGE)
    return lines


def run(args: argparse.Namespace) -> str:
    missing = check_config(directory=False)
    if missing:
        raise ValueError(missing)
    path = Path(args.draft) if args.draft else conversation_folder() / "ticket-draft.json"
    draft = json.loads(path.read_text(encoding="utf-8"))
    email = config.agent_user_email()
    author, warnings = None, []
    if email and config.NOTION_ANNUAIRE_DB:
        try:
            author = backlog.find_author(email)
        except httpx.HTTPError, notion.NotionRateLimitError:
            warnings.append("Auteur non inscrit : annuaire ou comptes Notion illisibles.")
    elif email:
        warnings.append("Auteur non inscrit : NOTION_ANNUAIRE_DB absent.")
    context = backlog_storage.current_context()
    ticket = resolve(draft, context, author)
    if not args.go:
        if not ticket.author_notion_id and not warnings:
            warnings.append("Auteur non inscrit : pas de compte Notion.")
        if ticket.template:
            plan = backlog_creation.prepare_from_template(ticket)
            properties, details = plan.properties, template_lines(ticket, plan, context)
        else:
            payload = backlog_creation.prepare(ticket)
            properties = payload["properties"]
            details = [f"Corps : {len(payload['children'])} blocs", opening(payload["children"])]
        return "\n".join([
            "Vérification seulement (sans --go) : rien n'est créé.",
            json.dumps(properties, ensure_ascii=False, indent=2),
            "Noms résolus :",
            json.dumps(ticket.names, ensure_ascii=False, indent=2),
            *details,
            *warnings,
        ])
    try:
        _, url = (backlog_creation.create_from_template if ticket.template else backlog_creation.create_ticket)(ticket)
        result = f"Ticket créé : {url}"
    except backlog_creation.PartialTicket as partial:
        result = (
            f"Ticket créé mais incomplet : {partial.url}. Manque : {', '.join(partial.missing)}. "
            "Compléter dans Notion, ne pas relancer --go."
        )
    # Why: la page existe même incomplète ; un brouillon gardé permettrait un second --go après 10 min, donc un doublon.
    path.unlink(missing_ok=True)
    return "\n".join([result, *warnings])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("draft", nargs="?", help="fichier JSON du brouillon (défaut : celui de la conversation)")
    parser.add_argument("--go", action="store_true", help="créer vraiment, après l'accord explicite de l'auteur")
    try:
        print(run(parser.parse_args()))
    except (OSError, ValueError) as error:
        sys.exit(f"Refusé, rien n'est créé : {error}")
    except httpx.HTTPStatusError as error:
        if error.response.status_code >= 500:
            sys.exit(
                "Notion ne répond pas correctement : vérifier dans Notion si le ticket existe avant de relancer --go."
            )
        sys.exit(f"Notion répond {error.response.status_code} : {error.response.text[:300]}")
    except httpx.TransportError:
        sys.exit("Notion ne répond pas : vérifier dans Notion si le ticket existe avant de relancer --go.")
    except notion.NotionRateLimitError:
        sys.exit("Notion limite les appels : réessayer dans une minute, après avoir vérifié si le ticket existe.")


if __name__ == "__main__":
    main()
