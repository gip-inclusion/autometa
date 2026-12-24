"""Plan d'une page Notion prise pour modèle de ticket : ses rubriques et celles qui servent au suivi."""

from dataclasses import dataclass
from itertools import takewhile

import httpx

from lib import backlog, notion

HEADINGS = ("heading_1", "heading_2", "heading_3")
FOLLOW_UP_WORDS = ("recette", "retest", "reunion", "demo")
# Why: une vue liée (Réunions, Recette) se lit child_database, ou unsupported quand sa source n'est pas partagée ;
# un bouton de modèle se lit aussi unsupported (block_type button) : gardé dans la page, il ne marque pas le suivi.
FOLLOW_UP_BLOCKS = ("child_database", "unsupported")


@dataclass(frozen=True)
class Section:
    """Rubrique : un titre de la page et ses blocs, ses enfants s'il est repliable, sinon les blocs jusqu'au titre suivant."""

    title: str
    key: str
    block_id: str
    level: int
    toggle: bool
    follow_up: bool
    blocks: list[dict]


def children(block_id: str) -> list[dict]:
    """Blocs enfants directs, lus en version récente."""
    return notion.block_children(block_id, version=notion.DATA_SOURCES_VERSION)


def section_key(title: str) -> str:
    """Titre de rubrique comparable : minuscules, sans accents, emoji, astérisque ni espaces en trop."""
    return " ".join(backlog.normalize(title).replace("*", "").split())


def is_linked_view(block: dict) -> bool:
    """Vue liée : base intégrée, ou bloc illisible par l'API qui n'est pas un bouton."""
    return block["type"] == "child_database" or (
        block["type"] == "unsupported" and block["unsupported"].get("block_type") != "button"
    )


def is_follow_up(key: str, blocks: list[dict]) -> bool:
    """Rubrique de suivi : titre Recette, Retest, Réunion ou Démo, ou vue liée à un niveau près."""
    if any(word in key for word in FOLLOW_UP_WORDS) or any(is_linked_view(b) for b in blocks):
        return True
    return any(
        is_linked_view(c)
        for b in blocks
        if b["has_children"] and b["type"] != "child_database"
        for c in children(b["id"])
    )


def outline(page_id: str) -> list[Section]:
    """Rubriques d'une page : ses titres de premier niveau, chacun avec ses blocs."""
    try:
        blocks = children(page_id)
    except httpx.HTTPStatusError as error:
        if error.response.status_code != 404:
            raise
        raise ValueError(
            "Page illisible par Autometa : la partager avec l'intégration (••• → Connexions → Autometa)"
        ) from error
    sections = []
    for index, heading in enumerate(blocks):
        if heading["type"] not in HEADINGS:
            continue
        title = notion.extract_block_text(heading).strip()
        key = section_key(title)
        toggle = heading[heading["type"]].get("is_toggleable", False)
        if toggle:
            content = children(heading["id"]) if heading["has_children"] else []
        else:
            content = list(takewhile(lambda b: b["type"] not in HEADINGS, blocks[index + 1 :]))
        sections.append(
            Section(title, key, heading["id"], int(heading["type"][-1]), toggle, is_follow_up(key, content), content)
        )
    if not sections:
        raise ValueError(
            "La page n'a aucun titre de rubrique : impossible de s'en servir comme modèle ; utiliser le format Autometa"
        )
    return sections


def format_outline(sections: list[Section]) -> str:
    """Une ligne par rubrique : titre, marque de suivi et début du texte d'aide."""
    lines = []
    for section in sections:
        line = f"- {section.title}"
        if section.follow_up:
            line += " (suivi : ne pas remplir)"
        help_text = " ".join(t for t in (notion.extract_block_text(b).strip() for b in section.blocks) if t)
        if help_text:
            line += f" : {help_text[:160]}"
        lines.append(line)
    return "\n".join(lines)
