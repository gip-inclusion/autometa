"""Propose les modèles du Backlog, ou affiche les rubriques de la page choisie pour modèle."""

import argparse

from lib import backlog_storage, backlog_templates, notion
from skills.draft_ticket.scripts.common import check_config, run_cli


def run(args: argparse.Namespace) -> str:
    missing = check_config()
    if missing:
        return missing
    context = backlog_storage.current_context()
    if not args.link:
        return "\n".join([
            "Modèles du Backlog :",
            *(f"- {t['name']} — {t['id']}" for t in context["templates"]),
            "- Coller le lien d'une page",
            "- Format Autometa (sans modèle)",
        ])
    try:
        page_id = notion.db_id_from_url(args.link)
    except ValueError:
        return f"Ce n'est pas un lien de page Notion : {args.link}"
    try:
        sections = backlog_templates.outline(page_id)
    except ValueError as error:
        return str(error)
    if page_id in {t["id"] for t in context["templates"]}:
        header = "Modèle du Backlog"
    else:
        header = "Page quelconque : son contenu ne sera pas recopié"
    return f"{header}\n\n{backlog_templates.format_outline(sections)}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link", nargs="?", help="lien ou identifiant de la page Notion choisie pour modèle")
    run_cli(run, parser)


if __name__ == "__main__":
    main()
