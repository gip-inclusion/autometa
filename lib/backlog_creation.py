"""Création d'un ticket dans le Backlog unifié, après accord de l'auteur."""

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import takewhile

import httpx

from lib import backlog, backlog_templates, figma, notion
from web import config

logger = logging.getLogger(__name__)

MARKER = ":autometa:"
MAX_TEXT_LENGTH = 2000
MAX_BLOCKS = 100
TAIL_HEADINGS = ("## À trancher", "## Pistes techniques évoquées", "## Sources")
# Why: Notion recalcule ces propriétés sur la page créée ; la page modèle ne les pose pas.
COMPUTED_TYPES = ("created_time", "last_edited_time", "formula", "unique_id")
TAIL = "fin de ticket"
CLEARED = "propriétés recopiées de la page, à vider"
EMPTY_VALUES = {
    "select": None,
    "status": None,
    "multi_select": [],
    "people": [],
    "relation": [],
    "rich_text": [],
    "number": None,
    "date": None,
    "url": None,
    "email": None,
    "phone_number": None,
    "checkbox": False,
}


@dataclass(frozen=True)
class Ticket:
    title: str
    body: str
    teams: list[str]
    status: str
    types: list[str]
    figma: str | None = None
    epic: str | None = None
    author_field: str | None = None
    author_notion_id: str | None = None
    names: dict[str, str] = field(default_factory=dict)
    squads: list[str] | None = None
    labels: list[str] | None = None
    doc_update: bool = False
    template: str | None = None
    sections: dict[str, str] = field(default_factory=dict)
    tail: str = ""
    is_backlog_template: bool = False


class PartialTicket(RuntimeError):
    """Ticket créé dans Notion mais pas entièrement rempli : son lien et ce qui manque."""

    def __init__(self, url: str, missing: list[str]):
        super().__init__(f"{url} : manque {', '.join(missing)}")
        self.url = url
        self.missing = missing


@dataclass(frozen=True)
class Plan:
    """Tout ce que la création au modèle écrira : propriétés, rubriques remplies et fin du ticket."""

    properties: dict
    fills: list[tuple[backlog_templates.Section, list[dict]]]
    tail: list[dict]
    presets: dict
    follow_up: list[str]
    data_source_id: str


def build_properties(ticket: Ticket, schema: dict) -> dict:
    """Propriétés Notion du ticket, limitées à celles que l'auteur peut poser et aux options du schéma."""
    # Why: Notion crée en silence une option de select inconnue, par exemple un statut renommé depuis.
    allowed = [s for s in schema["statuses"] if s in backlog.ALLOWED_STATUSES]
    if ticket.status not in allowed:
        raise ValueError(f"Statut non proposable : {ticket.status}. Valeurs : {', '.join(allowed)}")
    if not ticket.types or not set(ticket.types) <= set(schema["types"]):
        raise ValueError(f"Type inconnu : {ticket.types}. Valeurs : {', '.join(schema['types'])}")
    if not ticket.teams:
        raise ValueError("Au moins une équipe est requise")
    props = {
        "Nom": {"title": [{"text": {"content": ticket.title}}]},
        "Pizza team": {"relation": [{"id": e} for e in ticket.teams]},
        "Statut": {"select": {"name": ticket.status}},
        "Type": {"multi_select": [{"name": t} for t in ticket.types]},
    }
    for values, options, kind in (
        (ticket.squads, "squads", "Squad inconnue"),
        (ticket.labels, "labels", "Label inconnu"),
    ):
        if values and not set(values) <= set(schema[options]):
            valid = ", ".join(schema[options])
            raise ValueError(f"{kind} : {values}. Valeurs : {valid}")
    # Why: une liste vide retire les valeurs que pose le modèle ; absente, elles restent.
    if ticket.squads is not None:
        props["Squad(s) bizdev"] = {"multi_select": [{"name": v} for v in ticket.squads]}
    if ticket.labels is not None:
        props[schema["label_property"]] = {"multi_select": [{"name": v} for v in ticket.labels]}
    if ticket.doc_update:
        props["Documentation à maj"] = {"checkbox": True}
    if ticket.figma:
        props["Figma"] = {"url": ticket.figma}
    if ticket.epic:
        props["Epic - feuille de route"] = {"relation": [{"id": ticket.epic}]}
    if ticket.author_field and ticket.author_field not in ("POM", "UX", "Développeurs", "Contributeurs"):
        raise ValueError(f"Champ d'auteur inconnu : {ticket.author_field}")
    if ticket.author_field and ticket.author_notion_id:
        props[ticket.author_field] = {"people": [{"id": ticket.author_notion_id}]}
    return props


def check_markdown(markdown: str) -> list[dict]:
    """Refuse un Markdown que Notion tronquerait ou n'accepterait pas, ou un lien non http(s), et renvoie ses blocs."""
    first_line = next((row for row in markdown.splitlines() if row.strip()), "")
    if first_line.startswith("# "):
        raise ValueError("Corps refusé : le titre ne va pas dans le corps")
    blocks = notion.markdown_to_blocks(markdown)
    # Why: au-delà de 100 blocs il faudrait un second appel, et un échec laisserait un ticket écrit à moitié ;
    # le marqueur peut ajouter un paragraphe.
    if len(blocks) >= MAX_BLOCKS:
        raise ValueError(f"Ticket trop long : {len(blocks)} blocs, {MAX_BLOCKS - 1} au plus")
    chunks = [c for b in blocks for c in b[b["type"]].get("rich_text", [])]
    chunks += [
        c
        for b in blocks
        if b["type"] == "table"
        for row in b["table"]["children"]
        for cell in row["table_row"]["cells"]
        for c in cell
    ]
    if any(len(c.get("text", {}).get("content", "")) >= MAX_TEXT_LENGTH for c in chunks):
        raise ValueError(
            f"Corps refusé : paragraphe, cellule ou bloc de code de {MAX_TEXT_LENGTH} caractères ou plus, "
            "le découper avec des lignes vides"
        )
    for url in re.findall(r"\]\(([^)]+)\)", markdown):
        if not url.strip().startswith(("http://", "https://")):
            raise ValueError(f"Lien refusé : {url}")
    return blocks


def check_body(ticket: Ticket) -> None:
    """Refuse un titre ou un corps que Notion n'accepterait pas, ou un lien Figma invalide."""
    if len(ticket.title) >= MAX_TEXT_LENGTH:
        raise ValueError(f"Titre refusé : {MAX_TEXT_LENGTH} caractères ou plus")
    check_markdown(ticket.body)
    if ticket.figma and not figma.parse_link(ticket.figma):
        raise ValueError(f"Ce n'est pas un lien Figma : {ticket.figma}")


def autometa_emoji() -> str | None:
    """Identifiant de l'emoji personnalisé de l'espace, s'il existe."""
    results = notion.notion_request("GET", "custom_emojis?name=autometa").get("results", [])
    return next((e["id"] for e in results if e.get("name") == "autometa"), None)


def place_marker(blocks: list[dict], emoji_id: str | None) -> list[dict]:
    """Ouvre le corps par le marqueur Autometa (emoji de l'espace, sinon texte), au besoin dans un paragraphe neuf."""
    marker = (
        {"type": "mention", "mention": {"type": "custom_emoji", "custom_emoji": {"id": emoji_id}}}
        if emoji_id
        else {"type": "text", "text": {"content": MARKER}}
    )
    space = {"type": "text", "text": {"content": " "}}
    # Why: un paragraphe sous un en-tête (« Version A » sous Attendu) n'ouvre jamais le ticket.
    if not blocks or blocks[0].get("type") != "paragraph":
        blocks.insert(0, {"type": "paragraph", "paragraph": {"rich_text": [marker]}})
        return blocks
    texts = blocks[0]["paragraph"]["rich_text"]
    if texts and texts[0].get("text", {}).get("content", "").lstrip().startswith(MARKER):
        rest = texts[0]["text"]["content"].lstrip()[len(MARKER) :].lstrip()
        if rest:
            texts[0]["text"]["content"] = rest
        else:
            texts.pop(0)
    texts[:0] = [marker, space] if texts else [marker]
    return blocks


def check_relations(ticket: Ticket, schema: dict) -> None:
    """Vérifie dans Notion que chaque équipe est une équipe produit active, et l'épic un épic actif de l'une d'elles."""
    # Why: les identifiants viennent d'un contexte rangé hors de Notion ; on ne les écrit qu'après vérification.
    expected = [(ticket.teams, backlog.active_teams(schema["teams"]), "une équipe produit active")]
    if ticket.epic:
        expected.append(([ticket.epic], backlog.active_epics(schema["epics"]), "un épic actif"))
    for ids, pages, kind in expected:
        by_id = {page["id"]: page for page in pages}
        for page_id in ids:
            if page_id not in by_id:
                raise ValueError(f"Relation refusée : {page_id} n'est pas {kind}")
            name = ticket.names.get(page_id)
            if name is None:
                raise ValueError(f"Relation refusée : {page_id} : nom non fourni")
            if backlog.title(by_id[page_id]) != name:
                raise ValueError(f"Relation refusée : {page_id} ne s'appelle pas « {name} »")
            if page_id == ticket.epic and not set(backlog.relation_ids(by_id[page_id], "Pizza team")) & set(
                ticket.teams
            ):
                raise ValueError("Relation refusée : l'épic n'appartient à aucune des équipes choisies")


def check_ticket(ticket: Ticket, schema: dict) -> dict:
    """Vérifie propriétés, relations et absence de doublon récent, et renvoie les propriétés."""
    props = build_properties(ticket, schema)
    check_relations(ticket, schema)
    # Why: un nouvel essai après un délai dépassé ou une demande de correction ne doit pas créer un doublon.
    since = (datetime.now(UTC) - timedelta(minutes=10)).isoformat(timespec="seconds")
    existing = notion.query_database(
        config.NOTION_BACKLOG_DB,
        filter={
            "and": [
                {"property": "Nom", "title": {"equals": ticket.title}},
                {"property": "Statut", "select": {"does_not_equal": "Annulé"}},
                {"timestamp": "created_time", "created_time": {"on_or_after": since}},
            ]
        },
    )
    if existing:
        raise ValueError(
            f"Un ticket au même titre vient d'être créé : {existing[0].get('url', '')}. "
            "Corriger dans Notion plutôt que relancer --go."
        )
    return props


def prepare(ticket: Ticket) -> dict:
    """Vérifie le ticket et renvoie le payload exact de la création, sans rien écrire."""
    check_body(ticket)
    props = check_ticket(ticket, backlog.backlog_schema())
    blocks = place_marker(notion.markdown_to_blocks(ticket.body), autometa_emoji())
    return {"parent": {"database_id": config.NOTION_BACKLOG_DB}, "properties": props, "children": blocks}


def check_tail(tail: str) -> list[dict]:
    """Refuse une fin de ticket qui ne s'ouvre pas sur l'un des trois titres admis ou en porte un autre."""
    # Why: un titre indenté n'est pas lu comme un titre par markdown_to_blocks, il partirait en paragraphe.
    rows = [row.rstrip() for row in tail.splitlines() if row.strip()]
    headings = {row for row in rows if re.match(r"#+\s", row)}
    if rows and (rows[0] not in TAIL_HEADINGS or not headings <= set(TAIL_HEADINGS)):
        raise ValueError(f"Fin de ticket refusée : ses titres sont {', '.join(TAIL_HEADINGS)}")
    return check_markdown(tail)


def prepare_from_template(ticket: Ticket) -> Plan:
    """Vérifie un ticket au modèle rubrique par rubrique et renvoie ce que la création écrira, sans rien écrire."""
    check_body(ticket)
    blank = next((name for name, markdown in ticket.sections.items() if not markdown.strip()), None)
    if blank is not None:
        raise ValueError(f"Rubrique vide : {blank}, la retirer du brouillon")
    drafts = {name: check_markdown(markdown) for name, markdown in ticket.sections.items()}
    tail = check_tail(ticket.tail)
    schema = backlog.backlog_schema()
    props = check_ticket(ticket, schema)
    sections = backlog_templates.outline(ticket.template)
    fills = {}
    for name, blocks in drafts.items():
        found = [s for s in sections if s.key == backlog_templates.section_key(name)]
        if not found:
            fillable = ", ".join(s.title for s in sections if not s.follow_up)
            raise ValueError(f"Rubrique inconnue : {name}. Rubriques : {fillable}")
        if len(found) > 1:
            raise ValueError(f"Rubrique ambiguë : {name}")
        target = found[0]
        if target.follow_up:
            raise ValueError(f"Rubrique de suivi, laissée vide : {name}")
        if target.block_id in fills:
            raise ValueError(f"Rubrique en double : {name}")
        # Why: inséré dans la page, un titre au niveau de la rubrique ou au-dessus y ouvrirait une fausse rubrique.
        levels = [int(b["type"][-1]) for b in blocks if b["type"] in backlog_templates.HEADINGS]
        if levels and (not target.toggle or min(levels) <= target.level):
            raise ValueError(f"Pas de titre dans la rubrique {name} : utiliser du gras ou une liste")
        fills[target.block_id] = blocks
    ordered = [(s, fills[s.block_id]) for s in sections if s.block_id in fills]
    place_marker(ordered[0][1], autometa_emoji())
    page = notion.notion_request("GET", f"pages/{ticket.template}", version=notion.DATA_SOURCES_VERSION)
    presets = {
        name: value
        for name, value in notion.extract_page_properties(page).items()
        if value and page["properties"][name]["type"] not in (*COMPUTED_TYPES, "title")
    }
    # Why: Notion recopie les propriétés de la page choisie ; celles d'un ticket exemplaire (personnes, priorité,
    # période) ne sont pas celles du nouveau ticket.
    if not ticket.is_backlog_template:
        for name, value in page["properties"].items():
            kind = value["type"]
            # Why: une page d'une autre base porte des colonnes que le Backlog n'a pas, ou d'un autre type ;
            # les nommer à la création ferait refuser le ticket entier.
            if (
                name not in props
                and schema["columns"].get(name) == kind
                and kind in EMPTY_VALUES
                and value[kind] != EMPTY_VALUES[kind]
            ):
                props[name] = {kind: EMPTY_VALUES[kind]}
    return Plan(
        properties=props,
        fills=ordered,
        tail=tail,
        presets=presets,
        follow_up=[s.title for s in sections if s.follow_up],
        data_source_id=notion.data_sources(config.NOTION_BACKLOG_DB)[0]["id"],
    )


def create_ticket(ticket: Ticket) -> tuple[str, str]:
    """Crée la page du ticket, après vérification de ses champs et relations, et renvoie son identifiant et son URL."""
    payload = prepare(ticket)
    page = notion.notion_request("POST", "pages", payload)
    logger.info("Ticket créé dans le backlog : %s", page["id"])
    return page["id"], page["url"]


def write(method: str, endpoint: str, payload: dict | None = None) -> dict:
    """Écriture dans Notion en version récente, celle qui crée une page à partir d'une autre."""
    return notion.notion_request(method, endpoint, payload, version=notion.DATA_SOURCES_VERSION)


def applied_blocks(page_id: str) -> list[dict]:
    """Blocs de la page créée, dès que deux lectures de suite en comptent autant ; la dernière lecture après 10."""
    # Why: Notion applique la page choisie après avoir répondu à la création, en 1 s environ, et par morceaux.
    blocks: list[dict] = []
    for _ in range(10):
        previous, blocks = blocks, backlog_templates.children(page_id)
        if blocks and len(blocks) == len(previous):
            return blocks
        time.sleep(1)
    return blocks


def tree(blocks: list[dict]) -> list[tuple[dict, list]]:
    """Blocs avec leurs descendants, sans ouvrir une vue liée."""
    return [
        (b, tree(backlog_templates.children(b["id"])) if b["has_children"] and b["type"] != "child_database" else [])
        for b in blocks
    ]


def holds(node: tuple[dict, list], headings: tuple[str, ...]) -> bool:
    """Bloc à garder : titre parmi `headings`, case, vue liée, ou bloc qui en contient un."""
    block, inner = node
    return block["type"] in (*headings, "to_do", *backlog_templates.FOLLOW_UP_BLOCKS) or any(
        holds(n, headings) for n in inner
    )


def fill(page_id: str, section: backlog_templates.Section, nodes: list, blocks: list[dict]) -> str | None:
    """Écrit les blocs dans l'encadré vide de la rubrique, sinon sous son titre, et renvoie l'encadré rempli."""
    box = next(
        (
            block
            for block, inner in nodes
            if block["type"] == "callout"
            and not notion.extract_block_text(block).strip()
            and not any(child["type"] == "to_do" for child, _ in inner)
        ),
        None,
    )
    # Why: l'encadré « vide » d'un modèle du Backlog porte des retours à la ligne, affichés au-dessus du contenu.
    if box and notion.extract_block_text(box):
        write("PATCH", f"blocks/{box['id']}", {"callout": {"rich_text": []}})
    if box or section.toggle:
        write("PATCH", f"blocks/{box['id'] if box else section.block_id}/children", {"children": blocks})
    else:
        position = {"type": "after_block", "after_block": {"id": section.block_id}}
        write("PATCH", f"blocks/{page_id}/children", {"children": blocks, "position": position})
    return box["id"] if box else None


def clean(nodes: list, headings: tuple[str, ...], keep: str | None = None) -> None:
    """Retire le texte d'aide à toute profondeur et décoche les cases, en gardant aussi l'encadré `keep`."""
    for block, inner in nodes:
        if block["id"] == keep:
            continue
        if not holds((block, inner), headings):
            write("DELETE", f"blocks/{block['id']}")
            continue
        if block["type"] == "to_do" and block["to_do"].get("checked"):
            write("PATCH", f"blocks/{block['id']}", {"to_do": {"checked": False}})
        clean(inner, headings)


def create_from_template(ticket: Ticket) -> tuple[str, str]:
    """Crée le ticket à partir de la page choisie puis remplit ses rubriques ; après la création, un échec rend le lien."""
    plan = prepare_from_template(ticket)
    page = write(
        "POST",
        "pages",
        {
            "parent": {"type": "data_source_id", "data_source_id": plan.data_source_id},
            "properties": plan.properties,
            "template": {"type": "template_id", "template_id": ticket.template},
        },
    )
    logger.info("Ticket créé dans le backlog à partir d'une page : %s", page["id"])
    fills = {section.key: (section.title, blocks) for section, blocks in plan.fills}
    # Why: Notion ignore une valeur nulle ou une liste de personnes vide à la création et garde celle de la page
    # choisie ; vider après coup.
    cleared = {name: value for name, value in plan.properties.items() if any(v in (None, []) for v in value.values())}
    missing = [title for title, _ in fills.values()] + ([TAIL] if plan.tail else []) + ([CLEARED] if cleared else [])
    try:
        blocks = applied_blocks(page["id"])
        if not blocks:
            raise PartialTicket(page["url"], ["modèle non appliqué", *missing])
        if not ticket.is_backlog_template:
            clean(tree(list(takewhile(lambda b: b["type"] not in backlog_templates.HEADINGS, blocks))), ())
        for section in backlog_templates.outline(page["id"]):
            if section.key not in fills and ticket.is_backlog_template:
                continue
            nodes = tree(section.blocks)
            # Why: la fin de l'ancien ticket ; celle du nouveau est ajoutée en bas de page.
            if not ticket.is_backlog_template and section.key in {
                backlog_templates.section_key(h.lstrip("# ")) for h in TAIL_HEADINGS
            }:
                write("DELETE", f"blocks/{section.block_id}")
                clean(nodes, ())
                continue
            callout = None
            if section.key in fills:
                title, content = fills.pop(section.key)
                callout = fill(page["id"], section, nodes, content)
                missing.remove(title)
            # Why: sur une page quelconque, un titre plus profond que le sous-titre est un contenu de l'ancien ticket.
            headings = backlog_templates.HEADINGS if ticket.is_backlog_template else (f"heading_{section.level + 1}",)
            clean(nodes, headings, keep=callout)
            # Why: l'encadré rempli d'une page quelconque porte encore le texte de l'ancien ticket.
            if callout and not ticket.is_backlog_template:
                clean(next(inner for block, inner in nodes if block["id"] == callout), headings)
        if plan.tail:
            write("PATCH", f"blocks/{page['id']}/children", {"children": plan.tail})
            missing.remove(TAIL)
        if cleared:
            write("PATCH", f"pages/{page['id']}", {"properties": cleared})
            missing.remove(CLEARED)
    # Why: après la création, une page illisible ou sans titre doit rendre le lien, pas « rien n'est créé ».
    except (httpx.HTTPError, notion.NotionRateLimitError, ValueError) as error:
        logger.warning("Remplissage du ticket %s interrompu : %s", page["id"], error)
        raise PartialTicket(page["url"], missing) from error
    if missing:
        raise PartialTicket(page["url"], missing)
    return page["id"], page["url"]
