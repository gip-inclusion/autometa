"""A conversation as the HTML of its page: questions, answers, report cards, limit and model notices, member lines, action pills; on open and as a turn runs."""

import functools
import hashlib
import json
import logging
import re
import threading
from collections import OrderedDict
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import parse_qs, unquote, unquote_plus, urlsplit

from markupsafe import Markup, escape

from lib import permalinks
from lib.answer_html import Link, render_answer, render_user
from web import config, conversation_actions, dashboard_context, memories
from web.database import store
from web.helpers import format_day, to_local
from web.slack_context import left_out
from web.stores.conversations import FROM_CHANNEL, MEMBER_LINES, THREAD_KINDS
from web.stores.dashboards import NamedDashboard

logger = logging.getLogger(__name__)

# What follows the name of an attached file in a question: its properties, then its text when it is short.
FILE_PROPERTIES = re.compile(r"\]\n(?:- [^\n]+\n)+(?:```[\s\S]*?```\n?)?")


def file_blocks(content: str) -> list[tuple[int, int, str]]:
    """Where web/uploads.py described an attached file in a question: (start, end, file name), in order."""
    found, start, bracket = [], content.find("[Uploaded file: "), -1
    while start != -1:
        name = start + len("[Uploaded file: ")
        # Why: the bracket that closes a name is looked for once, however many openings come before it.
        if bracket < name:
            bracket = content.find("]", name)
            if bracket == -1:
                break
        properties = FILE_PROPERTIES.match(content, bracket) if bracket > name else None
        if properties:
            found.append((start, properties.end(), content[name:bracket]))
        start = content.find("[Uploaded file: ", properties.end() if properties else name)
    return found


def file_size(size: int) -> str:
    """A size as the composer writes it: one decimal, a half rounded up."""
    if size < 1024:
        return f"{size} o"
    unit, name = (1024, "Ko") if size < 1024**2 else (1024**2, "Mo")
    return f"{Decimal(size / unit).quantize(Decimal('0.1'), ROUND_HALF_UP)} {name}"


def file_icon(mime: str) -> str:
    if mime.startswith("image/"):
        return "ri-image-line"
    if mime.startswith("text/") or "json" in mime or "xml" in mime:
        return "ri-file-text-line"
    if "pdf" in mime:
        return "ri-file-pdf-line"
    if any(word in mime for word in ("spreadsheet", "excel", "csv")):
        return "ri-file-excel-line"
    return "ri-file-word-line" if "word" in mime or "document" in mime else "ri-file-line"


def file_pill(name: str, block: str) -> Markup:
    size = re.search(r"- Size: ([0-9,]+) bytes", block)
    mime = (re.search(r"- Type: ([^\n]+)", block) or ["", ""])[1]
    shown = size and Markup(' <span class="file-context-size">({})</span>').format(
        file_size(int(size[1].replace(",", "")))
    )
    return Markup('<span class="file-context-pill" title="{}"><i class="{}"></i> {}{}</span>').format(
        mime, file_icon(mime), name, shown or ""
    )


def user_html(content: str) -> Markup:
    """A question: its attached files as pills, then its text."""
    blocks, text, at = file_blocks(content), [], 0
    for start, end, _ in blocks:
        text.append(content[at:start])
        at = end
    text = "".join([*text, content[at:]])
    if blocks:
        text = re.sub(r"^\s*---\n", "", text).strip()
    # Why: past the length the queue accepts for waiting messages, a question is shown as typed, without Markdown;
    # reading it would hold the server's only worker for seconds.
    if len(text) > 20_000:
        rendered = escape(text).replace("\n", Markup("<br>"))
    else:
        rendered = Markup(render_user(text))
    shown = Markup('<div class="user-text">{}</div>').format(rendered) if text or not blocks else ""
    if not blocks:
        return shown
    pills = [file_pill(name, content[start:end]) for start, end, name in blocks]
    return Markup('<div class="file-context-pills">{}</div>{}').format(Markup().join(pills), shown)


def permalink_button(url: str, label: str) -> Markup:
    return Markup(
        '<button type="button" class="permalink-btn" data-url="{0}" title="Copier le lien vers {1}" '
        'aria-label="Copier le lien vers {1}"><i class="ri-link" aria-hidden="true"></i></button>'
    ).format(url, label)


def answer_anchors(parts: list[tuple[int, str]]) -> list[tuple[int, int, permalinks.Anchor]]:
    """Each section, table and chart of an answer: its message, that message's first line once joined, its anchor."""
    found, line, glued = [], 0, False
    for message_id, content in parts:
        content = content.replace("\r\n", "\n")
        # Why: a lone carriage return is a line break for the renderer and not for the slicer; lines would not agree.
        if "\r" in content:
            return []
        # Why: joined to a message that does not end its last line, a first line starts no element.
        found += [(message_id, line, a) for a in permalinks.anchors(content) if a.start or not glued]
        line += content.count("\n")
        if content:
            glued = not content.endswith("\n")
    return found


def element_links(conv_id: str, parts: list[tuple[int, str]], skipped: int, alone: bool) -> tuple[Link, ...]:
    """The link of each section, table and chart of an answer, at its line in the text once its messages are joined."""
    links = []
    labels = {"section": "cette section", "table": "ce tableau", "chart": "ce graphique"}
    for message_id, first, anchor in answer_anchors(parts):
        line = first - skipped
        url = f"/c/{conv_id}/{message_id}/{anchor.kind}-{anchor.rank}-{anchor.digest}"
        attributes = Markup(
            'data-anchor="{}-{}-{}" data-anchor-kind="{}" data-anchor-title="{}" data-anchor-level="{}" '
            'data-anchor-url="{}"'
        ).format(message_id, anchor.kind, anchor.rank, anchor.kind, anchor.title, anchor.level, url)
        links.append(
            Link(
                anchor.kind,
                line + anchor.start,
                line + anchor.end,
                anchor.level,
                attributes,
                permalink_button(url, labels[anchor.kind]),
            )
        )
    return tuple(whole_turn_unlinked(links, parts, skipped, alone))


def whole_turn_unlinked(links: list[Link], parts: list[tuple[int, str]], skipped: int, alone: bool) -> list[Link]:
    """The links, without the button of a section that is all its turn says: the answer's own link names the same."""
    sections = [link for link in links if link.kind == "section"]
    lines = "".join(content for _, content in parts).replace("\r\n", "\n").split("\n")[skipped:]
    first = next((n for n, line in enumerate(lines) if line.strip()), None)
    # Why: a section runs through the answers after its own; where the turn says more than this answer, the answer's
    # link names less than the section, which then keeps its own.
    if not alone or not sections or sections[0].start != first:
        return links
    if any(s.level <= sections[0].level for s in sections[1:]):
        return links
    return [replace(link, button=Markup("")) if link is sections[0] else link for link in links]


def report_file(text: str) -> str | None:
    """The first report file name in a text: YYYY-MM-, then letters, digits, hyphens or underscores, then .md."""
    # Why: read word by word; tried from each of its dates, a long word that ends in no .md would be read as many times.
    for word in re.finditer(r"[A-Za-z0-9_-]+", text):
        if text.startswith(".md", word.end()) and (name := re.search(r"[0-9]{4}-[0-9]{2}-[A-Za-z0-9_-]", word[0])):
            return f"{word[0][name.start() :]}.md"
    return None


def report_header(text: str, front_matter: str) -> Markup:
    """The header of an answer that opens with front matter: its category, date, site and the report file it names."""
    fields = {}
    for line in front_matter.split("\n"):
        name, _, rest = line.partition(":")
        # Why: as the page's JavaScript reads a field — an ASCII name, then spaces, then what is left of the line
        # after its last line terminator; read by hand, since a regex tries each run of spaces again and again.
        value = rest[max(rest.rfind(end) for end in "\r\u2028\u2029") + 1 :]
        blank = rest[: len(rest) - len(value)]
        if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_\s]*", name) and value and (not blank or blank.isspace()):
            fields[name.strip()] = value.strip()
    header = Markup('<div class="report-title"><i class="ri-file-text-line"></i> {}</div>').format(
        fields.get("query category") or "Rapport"
    )
    for name, icon in (("date", "ri-calendar-line"), ("website", "ri-global-line")):
        if fields.get(name):
            header += Markup('<div class="report-meta"><i class="{}"></i> {}</div>').format(icon, fields[name])
    if filename := report_file(text):
        header += Markup(
            '<a href="/api/reports/{}" target="_blank" class="report-link">'
            '<i class="ri-external-link-line"></i> Voir le rapport complet</a>'
        ).format(filename)
    return Markup('<div class="report-header">{}</div>').format(header)


def named_slugs(parts: list[tuple[int, str]]) -> set[str]:
    """What an answer may name as a dashboard, declared or not."""
    return set(re.findall(r"/interactive/([a-z0-9_-]{1,100})", "".join(content for _, content in parts)))


def dashboard_card(dashboards: tuple[NamedDashboard, ...], href: str, text: str) -> Markup | None:
    """The card of the dashboard a link opens; None when it leads elsewhere, or to a folder no dashboard declares."""
    try:
        parts = urlsplit(href)
    except ValueError:
        return None
    # Why: a browser reads « ///interactive/x/ » as the address of another host.
    if (parts.scheme or href.startswith("//")) and f"{parts.scheme}://{parts.netloc}" != config.BASE_URL:
        return None
    path = re.fullmatch(r"/interactive/([a-z0-9_-]+)(?:/(?:index\.html)?)?", parts.path)
    dashboard = path and next((d for d in dashboards if d.slug == path[1]), None)
    if not dashboard:
        return None
    # Why: a variant, a filter or a tab of a dashboard shares its title; what the answer calls each tells them apart.
    shown = parse_qs(parts.query).get("q", [unquote_plus(parts.query) or unquote(parts.fragment)])[0]
    called = shown if text in ("", href, unquote(href), dashboard.title) else text
    title = f"{dashboard.title} · {called}" if shown and called != dashboard.title else dashboard.title
    # Why: the last link, hidden, is the one the answer wrote: a selection copies it, and nothing else of the card.
    return Markup(
        '<span class="dashboard-card"><i class="ri-dashboard-line" aria-hidden="true"></i>'
        '<span class="dashboard-card-text"><span class="dashboard-card-title">{title}</span>'
        '<span class="dashboard-card-owner">Par {owner}{archived}</span></span>'
        '<span class="dashboard-card-actions">'
        '<a href="{href}" aria-label="Ouvrir à côté : {title}">Ouvrir à côté</a>'
        '<a href="{href}" class="dashboard-card-full" target="_blank" rel="noopener" '
        'aria-label="Plein écran : {title}, dans un nouvel onglet">Plein écran</a></span>'
        '<a href="{href}" class="dashboard-card-copied" tabindex="-1" aria-hidden="true">{text}</a></span>'
    ).format(
        title=title,
        owner=dashboard.owner,
        archived=Markup(' · <span class="dashboard-card-archived">Archivé</span>') if dashboard.archived else "",
        href=href,
        text=text,
    )


def answer_block(
    conv_id: str,
    parts: list[tuple[int, str]],
    partial: bool,
    alone: bool,
    dashboards: tuple[NamedDashboard, ...] = (),
) -> dict:
    """An answer: consecutive agent messages read as one text. One still being written has no link yet."""
    text = "".join(content for _, content in parts)
    front_matter = re.match(r"---\n(.*?)\n---\n", text, re.S)
    start = front_matter.end() if front_matter else 0
    links = () if partial else element_links(conv_id, parts, text[:start].count("\n"), alone)
    card = functools.partial(dashboard_card, dashboards) if dashboards else None
    body = Markup(render_answer(text[start:], links, card, growing=partial))
    if front_matter:
        body = report_header(text, front_matter[1]) + Markup('<div class="report-body">{}</div>').format(body)
    link = "" if partial else permalink_button(f"/c/{conv_id}/{parts[0][0]}", "cette réponse")
    return {"report": bool(front_matter), "html": link + body}


def report_card(content: str) -> Markup:
    """The card of a saved report, from the JSON the agent's tool left."""
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        data = None
    data = data if isinstance(data, dict) else {}
    ids = (i for i in (data.get("report_id"), data.get("id")) if isinstance(i, int | float) and not isinstance(i, bool))
    return Markup(
        '<div class="report-card-inline"><a href="/rapports/{}" class="report-card-link">'
        '<i class="ri-file-text-line"></i><span class="report-card-title">{}</span>'
        '<i class="ri-arrow-right-s-line"></i></a></div>'
    ).format(next(ids, 0), data.get("title") or "Rapport")


def slack_context(content: str) -> Markup:
    """The Slack thread a question came with, folded under it: each message with its author and time."""
    read = conversation_actions.stored(content, {})
    messages = [m for m in read.get("messages") or [] if isinstance(m, dict)]
    lines = Markup().join(
        Markup("<p><strong>{}</strong> <span>{}</span><br>{}</p>").format(
            m.get("author", ""), m.get("at", ""), Markup("<br>").join(str(m.get("text", "")).split("\n"))
        )
        for m in messages
    )
    away = read.get("left_out")
    said = " ".join(part for part in (read.get("note"), left_out(away if isinstance(away, int) else 0)) if part)
    # Why: une demande sans fil garde son message, qui dit jusqu'où le fil a été lu ; la page n'en montre rien.
    if not messages and not said:
        return Markup("")
    note = Markup("<p><em>{}</em></p>").format(said) if said else ""
    if not messages:
        return note
    count = f"{len(messages)} message{'s' if len(messages) > 1 else ''}"
    return Markup(
        '<details><summary><i class="ri-slack-line" aria-hidden="true"></i> Contexte du fil Slack · {}</summary>'
        "{}{}</details>"
    ).format(count, note, lines)


def dashboard_mention(content: str) -> Markup:
    """The dashboard open beside the conversation when a question left: its link, and on hover what it displayed."""
    shown = json.loads(content)
    return Markup(
        '<i class="ri-dashboard-line" aria-hidden="true"></i> Avec le tableau de bord <a href="{}" title="{}">{}</a>'
    ).format(shown["address"], "\n".join(dashboard_context.displayed(shown)), shown["title"])


def dashboard_target(content: str) -> Markup:
    """The dashboards the agent chose to change for a request, or the one it has just created, each with its link."""
    told = json.loads(content)
    created, added = told.get("created"), told.get("chosen")
    chosen = [each for each in told["dashboards"] if not added or each["slug"] in added]
    said = "Tableau de bord choisi" if len(chosen) == 1 else f"{len(chosen)} tableaux de bord choisis"
    link = Markup('<a href="/interactive/{}/"{}>{}</a>')
    if created:
        # Why: what was a target already stays one; the line leads only to the new one.
        chosen = [each for each in chosen if each["slug"] == created]
        said, link = "Tableau de bord créé", Markup('<a href="/interactive/{}/" data-created{}>{}</a>')
    links = Markup(", ").join(
        link.format(each["slug"], Markup(" data-by-variant") if each.get("by_variant") else "", each["title"])
        for each in chosen
    )
    return Markup('<i class="ri-focus-3-line" aria-hidden="true"></i> {} : {}').format(said, links)


PROPOSED = {
    "add": "Autometa propose de retenir",
    "replace": "Autometa propose de remplacer un souvenir",
    "remove": "Autometa propose d'oublier",
}
DECIDED = {"pending": "En attente", "kept": "Gardé en mémoire", "ignored": "Ignoré"}


def memory_card(card: dict | None) -> Markup:
    """A change of memory the agent proposes: what it would write, then two buttons or what became of it."""
    if card is None:
        return Markup('<div class="memory-card"><p class="memory-card-state">Proposition de mémoire retirée</p></div>')
    lines = [Markup('<p class="memory-card-title"><i class="ri-user-heart-line" aria-hidden="true"></i> {}</p>')]
    lines[0] = lines[0].format(PROPOSED[card["operation"]])
    if card["old"]:
        lines.append(Markup("<p><del>{}</del></p>" if card["text"] else "<p>{}</p>").format(card["old"]))
    if card["text"]:
        until = f" · jusqu'au {card['expires_at']:%d/%m/%Y}" if card["expires_at"] else ""
        lines.append(Markup("<p>{}<br><small>{}{}</small></p>").format(card["text"], card["section"], until))
    if card["open"]:
        button = Markup(
            '<button type="button" class="btn btn-sm {}" data-memory-decision="/api/memories/proposals/{}/{}">{}</button>'
        )
        lines.append(
            Markup('<p class="memory-card-choice">{} {}</p>').format(
                button.format("btn-primary", card["id"], "keep", "Garder"),
                button.format("btn-outline-secondary", card["id"], "ignore", "Ignorer"),
            )
        )
    else:
        state = DECIDED.get(card["status"]) or f"Impossible : {card['reason']}"
        if (card["operation"], card["status"]) == ("remove", "kept"):
            state = "Retiré de la mémoire"
        lines.append(Markup('<p class="memory-card-state">{}</p>').format(state))
    return Markup('<div class="memory-card">{}</div>').format(Markup().join(lines))


def block(
    conv_id: str,
    kind: str,
    parts: list[tuple[int, str]],
    partial: bool,
    alone: bool,
    dashboards: tuple[NamedDashboard, ...] = (),
) -> dict:
    """A block's HTML, and whether it is a report; its text alone, marked `unreadable`, when the renderer cannot read it."""
    try:
        if kind == "assistant":
            return answer_block(conv_id, parts, partial, alone, dashboards)
        content = parts[0][1]
        if kind == "user":
            return {"html": user_html(content)}
        if kind == "report":
            return {"html": report_card(content)}
        if kind == "slack_context":
            return {"html": slack_context(content)}
        if kind == "dashboard_context":
            return {"html": dashboard_mention(content)}
        if kind == "dashboard_target":
            return {"html": dashboard_target(content)}
        icon = "ri-information-line" if kind == "model_notice" else "ri-time-line"
        return {"html": Markup('<i class="{}" aria-hidden="true"></i><div>{}</div>').format(icon, content)}
    except Exception:
        # Why: a message the renderer cannot read must not make its whole conversation impossible to open.
        # Why: the conversation's id comes from the address asked for, which a log must not repeat as it is; the
        # message's, read from the database, names the conversation as well.
        logger.exception("Block %s could not be rendered", parts[0][0])
        return {"html": Markup("<pre>{}</pre>").format("".join(content for _, content in parts)), "unreadable": True}


class RenderedBlocks:
    """Finished blocks' HTML, the least recently read dropped first once their total size passes the budget."""

    def __init__(self, budget: int):
        self.budget, self.size = budget, 0
        self.blocks: OrderedDict[tuple, dict] = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key: tuple) -> dict | None:
        with self.lock:
            if key in self.blocks:
                self.blocks.move_to_end(key)
            return self.blocks.get(key)

    def put(self, key: tuple, shown: dict) -> None:
        size = len(shown["html"])
        # Why: one block bigger than a sixteenth of the budget (a pasted file, a huge answer) would evict all the others.
        if size > self.budget // 16:
            return
        with self.lock:
            if key not in self.blocks:
                self.blocks[key], self.size = shown, self.size + size
            while self.size > self.budget:
                self.size -= len(self.blocks.popitem(last=False)[1]["html"])

    def clear(self) -> None:
        with self.lock:
            self.blocks.clear()
            self.size = 0


# Why: 16 million characters of HTML per worker (32 to 64 MB once in memory) is a few hundred long answers; the keys
# hold a digest of the text, never the text.
block_cache = RenderedBlocks(16 * 1024 * 1024)


def finished_block(
    conv_id: str,
    kind: str,
    parts: list[tuple[int, str]],
    partial: bool,
    alone: bool,
    dashboards: tuple[NamedDashboard, ...] = (),
) -> dict:
    """A block, rendered once per worker when its turn is over: only the dashboards it names may change from then on."""
    if partial:
        return block(conv_id, kind, parts, partial, alone, dashboards)
    digest = hashlib.sha256("\0".join(content for _, content in parts).encode(errors="surrogatepass")).digest()
    key = (conv_id, kind, tuple(message_id for message_id, _ in parts), digest, alone, dashboards)
    if (shown := block_cache.get(key)) is not None:
        return shown
    shown = block(conv_id, kind, parts, False, alone, dashboards)
    # Why: a renderer's failure can be passing (a recursion limit depends on the caller's stack); its fallback is not kept.
    if not shown.get("unreadable"):
        block_cache.put(key, shown)
    return shown


def reference(action: dict) -> Markup:
    return Markup('<span class="action-footnote" data-action-index="{}" title="{}"><i class="{}"></i></span>').format(
        action["index"], action["label"], action["icon"]
    )


def grouping(messages: list[tuple[int, str, str]]) -> tuple[list[tuple[str, list[tuple[int, str]]]], int | None]:
    """The thread's blocks, each its kind and messages, consecutive agent messages making one answer; the one it ends on."""
    grouped, joining = [], None
    for message_id, kind, content in messages:
        # Why: a report's header is only read at the start of a block; a relaunched question can bring one after a note.
        if kind == "assistant" and joining is not None and not content.startswith("---\n"):
            grouped[joining][1].append((message_id, content))
            continue
        if kind in (*THREAD_KINDS, *MEMBER_LINES):
            grouped.append((kind, [(message_id, content)]))
        # Why: tool calls show in the sidebar; in the thread they just end the answer being joined. A member's line
        # written meanwhile does not: it comes after the answer, which goes on.
        if kind in (*THREAD_KINDS, "tool_use", "tool_result"):
            joining = len(grouped) - 1 if kind == "assistant" else None
    return grouped, joining


def written_by(author: str | None, name: str | None, reader: str | None) -> str:
    """Who wrote a question, as its reader is told: themselves, a name, else the address before its domain."""
    if not author:
        return "Auteur inconnu"
    return "Vous" if author == (reader or "").lower() else name or author.split("@")[0]


def thread(
    conv_id: str,
    messages: list[tuple[int, str, str]],
    after: int = 0,
    question: int | None = None,
    actions_before: int = 0,
    rendered: dict | None = None,
    details: dict | None = None,
    reader: str | None = None,
) -> dict:
    """The blocks holding a message after `after` and the pills of the tool calls answered after it, from a turn's start."""
    # Why: `details` gives each message its time, its author and their name: a block says when it was written and
    # whether it opens a new day, a question who asked it. The day before the first block is that of the message
    # written just before it, which a stream that starts at a turn does not bring.
    details = details or {}
    opening = details.get(messages[0][0]) if messages else None
    earlier = [written for written, _, _ in details.values() if opening and written < opening[0]]
    day = to_local(max(earlier)).date() if earlier else None
    grouped, joining = grouping(messages)
    place = {message_id: index for index, (_, parts) in enumerate(grouped) for message_id, _ in parts}
    # Why: a tool call is referenced under the answer before it; those made before a turn's first answer go under
    # that one, unless later calls already did.
    actions, references, answer, waiting, unplaced = [], {}, None, [], []
    for message_id, kind, content in messages:
        if kind in ("user", "assistant"):
            if answer is not None and not references.get(answer):
                references[answer] = unplaced
            if answer is not None or kind == "user":
                unplaced = []
            # Why: a call left unanswered by a turn cut short is not answered by a result of the next.
            if kind == "user":
                waiting = []
            answer = place[message_id] if kind == "assistant" else None
        elif kind == "tool_use":
            waiting.append((message_id, content))
        elif kind == "tool_result" and waiting:
            action = conversation_actions.pill(
                conv_id, actions_before + len(actions) + 1, waiting.pop(0), (message_id, content)
            )
            actions.append(action)
            unplaced = [*unplaced, action]
            if answer is not None:
                references[answer] = [*references.get(answer, []), action]
    if answer is not None and not references.get(answer):
        references[answer] = unplaced
    # Why: a section that is all its turn says has no link of its own; that is read on the answers of the whole turn.
    alone, speaking = set(), []
    for index, (kind, parts) in enumerate([*grouped, ("user", [])]):
        if kind == "user":
            alone.update(speaking * (len(speaking) == 1))
            speaking = []
        elif kind == "assistant" and "".join(content for _, content in parts).strip():
            speaking.append(index)
    # Why: `rendered` is left holding what this reading used and nothing else, for the next to find it there.
    known, rendered = dict(rendered or {}), {} if rendered is None else rendered
    rendered.clear()
    found, last = [], None
    slugs = {
        index: named_slugs(parts)
        for index, (kind, parts) in enumerate(grouped)
        if kind == "assistant" and parts[-1][0] > after
    }
    declared = store.name_dashboards(set().union(*slugs.values()))
    # Why: a card shows its state of now, to this reader; it is read at each look and never kept with finished blocks.
    proposed = {
        index: conversation_actions.stored(parts[0][1], {}).get("proposal")
        for index, (kind, parts) in enumerate(grouped)
        if kind == "memory_proposal" and parts[-1][0] > after
    }
    cards = memories.cards(conv_id, list(proposed.values()), reader)
    for index, (kind, parts) in enumerate(grouped):
        dashboards = tuple(declared[slug] for slug in sorted(slugs.get(index, ())) if slug in declared)
        # Why: the answer a running turn ends on may still grow, and is not yet the turn's final one.
        partial = question is not None and index == joining
        key = (kind, tuple(parts), partial, index in alone, dashboards)
        shown = {"kind": kind, "ids": [message_id for message_id, _ in parts], "partial": partial}
        written, author, name = details.get(parts[0][0]) or (None, None, None)
        if written:
            written = to_local(written)
            shown["time"] = f"{written:%H:%M}"
            if written.date() != day:
                day, shown["day"] = written.date(), format_day(written)
        if kind == "user":
            shown["who"] = written_by(author, name, reader) if written else "Vous"
        # Why: the page asks again the last question of its thread; it reads it here, as it was sent.
        if kind == "user":
            shown["question"] = parts[0][1]
            # Why: une demande venue de Slack est suivie du fil qu'elle a repris ; plusieurs parties ensemble le partagent.
            following = next(
                (
                    later
                    for later, _ in grouped[index + 1 :]
                    if later not in ("user", "dashboard_context", *MEMBER_LINES)
                ),
                None,
            )
            shown["slack"] = following == "slack_context"
        # Why: a block is read whole, so one that `after` cuts is given again from its first message.
        if parts[-1][0] > after and kind == "member_joined" and parts[0][1] == FROM_CHANNEL:
            line = "Les membres du canal Slack ont rejoint la conversation."
            found.append(shown | {"html": Markup("<span>{}</span>").format(line), "references": []})
        elif parts[-1][0] > after and kind in MEMBER_LINES:
            who = name or (author or parts[0][1]).split("@")[0]
            said = (
                "a rejoint la conversation." if kind == "member_joined" else "ne fait plus partie de la conversation."
            )
            found.append(shown | {"html": Markup("<span>{} {}</span>").format(who, said), "references": []})
        elif index in proposed:
            found.append(shown | {"html": memory_card(cards.get(proposed[index])), "references": []})
        elif parts[-1][0] > after:
            rendered[key] = known.get(key) or finished_block(conv_id, kind, parts, partial, index in alone, dashboards)
            shown |= rendered[key]
            shown["references"] = [reference(action) for action in references.get(index, [])]
            found.append(shown)
        elif kind == "assistant":
            shown["report"] = bool(re.match(r"---\n.*?\n---\n", "".join(content for _, content in parts), re.S))
        if kind == "assistant" and not shown.get("report"):
            last = shown
        elif kind == "user" and last:
            last["final"], last = True, None
    if last and question is None:
        last["final"] = True
    pills = [action for action in actions if action["message"] > after]
    return {"blocks": found, "pills": pills}


def finished(conv_id: str, running: bool) -> tuple[list[tuple[int, str, str]], int]:
    """The messages of a conversation's finished turns, and the id of the last of them."""
    messages = store.get_thread_messages(conv_id)
    # Why: the text of the running turn's messages still changes; the stream brings them, from the question on.
    question = max((message_id for message_id, kind, _ in messages if kind == "user"), default=1) if running else None
    last_id = question - 1 if running else max((message_id for message_id, _, _ in messages), default=0)
    return [message for message in messages if message[0] <= last_id], last_id


def output(conv_id: str, running: bool, reader: str | None = None) -> dict:
    """The finished turns of a conversation as `reader` sees them, their pills, and the message its stream resumes after."""
    messages, last_id = finished(conv_id, running)
    shown = thread(conv_id, messages, details=store.get_thread_details(conv_id), reader=reader)
    return {**shown, "last_id": last_id}


def progress(messages: list[tuple[int, str, str]]) -> str:
    """What the agent is doing, from the last message that says it: a tool call, an answer, an API call retried, a summary."""
    for _, kind, content in reversed(messages):
        if kind == "assistant":
            return "Appel modèle · génération de la réponse"
        read = conversation_actions.stored(content, {}) if kind in ("tool_use", "system") else {}
        if kind == "tool_use" and read.get("tool"):
            return f"Outil · {read['tool']}"
        if read.get("subtype") == "api_retry":
            status = f" · dernier statut {read['error_status']}" if read.get("error_status") not in (None, "") else ""
            tries = f"{read.get('attempt', '?')}/{read.get('max_retries', '?')}"
            return f"Appel API · tentative {tries}{status} · {read.get('error') or 'erreur'}"
        if read.get("subtype") == "status":
            if read.get("status") == "compacting":
                return (
                    "Votre conversation est longue : Autometa fait le point pour mieux vous répondre, "
                    "cela prend un peu plus de temps."
                )
            return "Appel modèle · génération de la réponse"
        if kind == "user":
            break
    return ""


class Live:
    """A conversation as a stream follows it: at each look, the blocks and pills that changed since the last one."""

    def __init__(self, conv_id: str, after: int, reader: str | None = None):
        self.conv_id, self.after, self.reader, self.details = conv_id, after, reader, {}
        kinds = store.get_message_kinds(conv_id)
        reached = min((message_id for message_id, _ in kinds if message_id > after), default=after)
        # Why: read from the start of the turn the page lacks a part of; what a block shows depends on its whole turn.
        self.start = max(
            (message_id for message_id, kind in kinds if kind == "user" and message_id <= reached), default=0
        )
        self.actions_before, waiting = 0, 0
        for message_id, kind in kinds:
            if message_id >= self.start:
                break
            if kind == "user":
                waiting = 0
            elif kind == "tool_use":
                waiting += 1
            elif kind == "tool_result" and waiting:
                waiting, self.actions_before = waiting - 1, self.actions_before + 1
        self.rendered, self.sent, self.cited, self.pills_sent, self.status = {}, None, {}, 0, ""

    def look(self, running: bool) -> dict | None:
        """What to put in the page now: blocks and references that changed, new pills, progress; None if all is as it was."""
        messages = store.get_thread_messages(self.conv_id, self.start)
        question = (
            max((message_id for message_id, kind, _ in messages if kind == "user"), default=0) if running else None
        )
        # Why: a message's time and author never change; they are read again only when a message comes without them.
        dated = (*THREAD_KINDS, *MEMBER_LINES)
        if any(kind in dated and message_id not in self.details for message_id, kind, _ in messages):
            self.details = store.get_thread_details(self.conv_id)
        shown = thread(
            self.conv_id, messages, self.after, question, self.actions_before, self.rendered, self.details, self.reader
        )
        marks = [(block["ids"], block["html"], block.get("final"), block["partial"]) for block in shown["blocks"]]
        first_look, known = self.sent is None, self.sent or []
        changed = [block for n, block in enumerate(shown["blocks"]) if n >= len(known) or known[n] != marks[n]]
        # Why: a reference comes under an answer long after it; sent apart, it leaves in place what the page drew there.
        cited = {block["ids"][0]: Markup().join(block["references"]) for block in shown["blocks"]}
        references = {
            first: html
            for first, html in cited.items()
            if html != self.cited.get(first, "") or (html and any(block["ids"][0] == first for block in changed))
        }
        pills = [pill for pill in shown["pills"] if pill["index"] > self.pills_sent]
        self.sent, self.cited = marks, cited
        self.pills_sent = max([self.pills_sent, *(pill["index"] for pill in pills)])
        status, said = progress(messages) if running else "", self.status
        self.status = status
        if not (first_look or pills or changed or references or status != said):
            return None
        settled = question - 1 if question else max((message_id for message_id, _, _ in messages), default=self.after)
        return {
            "blocks": [{**block, "references": []} for block in changed],
            "references": references,
            "pills": pills,
            "settled": max(settled, self.after) if not running else settled,
            "running": running,
            "status": status,
        }
