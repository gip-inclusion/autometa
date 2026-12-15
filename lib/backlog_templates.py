"""Plan d'une page Notion prise pour modèle de ticket : ses rubriques et celles qui servent au suivi."""

from dataclasses import dataclass

import httpx

from lib import backlog, notion

HEADINGS = ("heading_1", "heading_2", "heading_3")
FOLLOW_UP_WORDS = ("recette", "retest", "reunion", "demo")
# Why: une vue liée (Réunions, Recette) se lit child_database, ou unsupported quand sa source n'est pas partagée.
FOLLOW_UP_BLOCKS = ("child_database", "unsupported")


@dataclass(frozen=True)
class Section:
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


def is_follow_up(key: str, blocks: list[dict]) -> bool:
    """Rubrique de suivi : titre Recette, Retest, Réunion ou Démo, ou vue liée à un niveau près."""
    if any(word in key for word in FOLLOW_UP_WORDS) or any(b["type"] in FOLLOW_UP_BLOCKS for b in blocks):
        return True
    return any(
        c["type"] in FOLLOW_UP_BLOCKS
        for b in blocks
        if b["has_children"] and b["type"] != "child_database"
        for c in children(b["id"])
    )


def level(heading: dict) -> int:
    """Niveau d'un titre, 1 pour heading_1."""
    return int(heading["type"][-1])


def section_blocks(blocks: list[dict], index: int) -> list[dict]:
    """Blocs qui suivent le titre d'indice index, jusqu'au prochain titre de même niveau ou plus haut."""
    following = []
    for b in blocks[index + 1 :]:
        if b["type"] in HEADINGS and level(b) <= level(blocks[index]):
            break
        following.append(b)
    return following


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
        key = " ".join(backlog.normalize(title).replace("*", "").split())
        toggle = heading[heading["type"]].get("is_toggleable", False)
        if toggle:
            content = children(heading["id"]) if heading["has_children"] else []
        else:
            content = section_blocks(blocks, index)
        sections.append(Section(title, key, heading["id"], level(heading), toggle, is_follow_up(key, content), content))
    if not sections:
        raise ValueError("Page sans titre : impossible de s'en servir comme modèle ; utiliser le format Autometa")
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
