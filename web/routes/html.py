"""HTML page routes."""

import logging
import re
import string
from collections import OrderedDict
from datetime import timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from markupsafe import Markup
from sqlalchemy.exc import OperationalError
from starlette.convertors import IntegerConvertor, register_url_convertor

from lib import permalinks
from lib.answer_html import render_answer
from web import access, audit_notify, conversation_html, engine_limits, helpers, report_marks, sharing, slack_ask
from web.can import can
from web.database import store
from web.deps import get_current_user, templates
from web.helpers import (
    format_relative_date,
    list_knowledge_files,
    validate_conv_id,
    validate_knowledge_path,
)
from web.routes.conversations import share_view
from web.search_filters import build_search_facets

logger = logging.getLogger(__name__)

router = APIRouter()


class MessageNumber(IntegerConvertor):
    """Le numéro d'un message dans une adresse, aussi long que le plus grand id `Integer` et pas plus."""

    # Why: sans borne, `int` refuse au-delà de 4 300 chiffres et l'adresse échoue au lieu de ne rien désigner.
    regex = "[0-9]{1,10}"


register_url_convertor("message", MessageNumber())

# FIXME(vperron): OH MY GOD - this is all VERY, VERY bad practice.


def humanize_title(title: str) -> str:
    if not title:
        return title
    title = re.sub(r"^\d{4}-\d{2}(-\d{2})?[-_]?", "", title)
    title = re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?", "", title)
    title = re.sub(r"[-_]+", " ", title)
    if title:
        title = title[0].upper() + title[1:]
    return title.strip()


def get_sidebar_data(user_email: str | None, request: Request):
    conversations = store.list_conversations(limit=20, user_id=user_email)

    # Batch fetch tags for all conversations (1 query instead of 20)
    conv_ids = [conv.id for conv in conversations]
    tags_batch = store.get_conversation_tags_batch(conv_ids)

    running_ids = []
    for conv in conversations:
        if conv.title:
            conv.title = humanize_title(conv.title)
        conv.is_running = conv.needs_response
        if conv.is_running:
            running_ids.append(conv.id)

        # Determine icon from tags
        tags = tags_batch.get(conv.id, [])
        conv.icon = "ri-chat-3-fill"  # Default
        for tag in tags:
            if tag.name == "extraction":
                conv.icon = "ri-table-fill"
                break
            elif tag.name == "meta":
                conv.icon = "ri-settings-3-fill"
                break
            elif tag.name == "appli":
                conv.icon = "ri-window-fill"
                break
            elif tag.name == "analyse":
                conv.icon = "ri-chat-3-fill"
                break

    return {
        "conversations": conversations,
        "running_ids": running_ids,
        "is_admin": access.is_admin(user_email),
        "user_email": user_email,
        "shared_conversations": sharing.shared_with(user_email, limit=5) if user_email else [],
        "is_htmx_request": request.headers.get("HX-Request") == "true",
        "favorite_ids": store.get_favorite_ids(user_email) if user_email else set(),
    }


PIN_URLS = {
    "conversation": "/api/conversations/{item_id}/pin",
    "report": "/api/reports/{item_id}/pin",
    "app": "/api/apps/{item_id}/pin",
}


def resolve_item(
    item_type: str,
    item_id: str,
    apps_by_slug: dict,
    conversations_by_id: dict,
    reports_by_id: dict,
    label: str | None = None,
) -> dict | None:
    """Resolve a pinned or favorited reference to what a template needs, or None if it's gone."""
    if item_type == "conversation":
        conv = conversations_by_id.get(item_id)
        if not conv:
            return None
        return {
            "url": f"/c/{item_id}",
            "title": humanize_title(conv.title) if conv.title else label,
            "icon": "ri-chat-3-fill",
            "updated_at": conv.updated_at,
            "user_id": conv.user_id,
            "is_external": False,
        }
    if item_type == "report":
        if not item_id.isdigit():
            return None
        report = reports_by_id.get(int(item_id))
        if not report:
            return None
        return {
            "url": f"/rapports/{item_id}",
            "title": label or report.title,
            "icon": "ri-file-text-line",
            "updated_at": report.updated_at,
            "user_id": report.user_id,
            "is_external": False,
        }
    app = apps_by_slug.get(item_id)
    if not app:
        return None
    return {
        "url": app["url"],
        "title": label or app["title"],
        "icon": "ri-window-fill",
        "updated_at": app.get("updated"),
        "user_id": ", ".join(app.get("authors", [])) or None,
        "is_external": True,
    }


@router.get("/", dependencies=[can("use", "site")])
def index(request: Request, user_email: str = Depends(get_current_user)):
    """Home page — navigation, admin pins, and the user's own favorites."""
    data = get_sidebar_data(user_email, request)

    apps_by_slug = {a["slug"]: a for a in store.list_dashboards()}

    pins = store.list_pinned_items()
    favs = store.list_favorites(user_email)

    conv_ids = [ref.item_id for ref in pins + favs if ref.item_type == "conversation"]
    report_ids = [int(ref.item_id) for ref in pins + favs if ref.item_type == "report" and ref.item_id.isdigit()]
    # Why: une épingle ou un favori sur une conversation que la personne ne lit pas, ou plus, ne lui en dit rien ;
    # l'accueil est une liste, un admin y voit ce qu'il verrait sans l'être.
    conversations_by_id = store.get_conversations_by_ids(conv_ids, access.readable_by(user_email, as_admin=False))
    reports_by_id = store.get_reports_by_ids(report_ids)

    pinned = []
    for p in pins:
        resolved = resolve_item(p.item_type, p.item_id, apps_by_slug, conversations_by_id, reports_by_id, p.label)
        if not resolved:
            continue
        p.url = resolved["url"]
        p.title = resolved["title"]
        p.icon = resolved["icon"]
        p.formatted_date = format_relative_date(resolved["updated_at"]) if resolved["updated_at"] else ""
        p.user_id = resolved["user_id"]
        p.is_external = resolved["is_external"]
        p.pin_url = PIN_URLS[p.item_type].format(item_id=p.item_id)
        pinned.append(p)

    favorites = []
    for f in favs:
        resolved = resolve_item(f.item_type, f.item_id, apps_by_slug, conversations_by_id, reports_by_id)
        if not resolved:
            continue
        favorites.append({
            "item_type": f.item_type,
            "item_id": f.item_id,
            "url": resolved["url"],
            "title": resolved["title"] or "Sans titre",
            "icon": resolved["icon"],
            "is_external": resolved["is_external"],
        })

    return templates.TemplateResponse(
        request,
        "accueil.html",
        {
            "section": "accueil",
            "current_conv": None,
            "pinned": pinned,
            "favorites": favorites,
            "claude_usage": engine_limits.claude_usage() if data["is_admin"] else None,
            **data,
        },
    )


def group_items_by_date(items):
    now = helpers.now_local()
    today = now.date()

    groups = OrderedDict()
    groups["aujourd'hui"] = []
    groups["hier"] = []
    groups["plus tôt cette semaine"] = []
    groups["la semaine dernière"] = []
    groups["plus tôt ce mois-ci"] = []

    yesterday = today - timedelta(days=1)
    days_since_monday = today.weekday()
    this_week_start = today - timedelta(days=days_since_monday)
    last_week_start = this_week_start - timedelta(days=7)
    last_week_end = this_week_start - timedelta(days=1)
    this_month_start = today.replace(day=1)

    month_names = {
        1: "janvier",
        2: "février",
        3: "mars",
        4: "avril",
        5: "mai",
        6: "juin",
        7: "juillet",
        8: "août",
        9: "septembre",
        10: "octobre",
        11: "novembre",
        12: "décembre",
    }

    for item in items:
        if item["sort_date"] is None:
            groups.setdefault("sans date", [])
            groups["sans date"].append(item)
            continue

        item_date = helpers.to_local(item["sort_date"]).date()

        if item_date == today:
            groups["aujourd'hui"].append(item)
        elif item_date == yesterday:
            groups["hier"].append(item)
        elif this_week_start <= item_date < today:
            groups["plus tôt cette semaine"].append(item)
        elif last_week_start <= item_date <= last_week_end:
            groups["la semaine dernière"].append(item)
        elif this_month_start <= item_date < this_week_start:
            groups["plus tôt ce mois-ci"].append(item)
        else:
            month_key = month_names[item_date.month]
            if item_date.year < today.year:
                month_key = f"{month_key} {item_date.year}"
            if month_key not in groups:
                groups[month_key] = []
            groups[month_key].append(item)

    return OrderedDict((k, v) for k, v in groups.items() if v)


@router.get("/rechercher", dependencies=[can("use", "site")])
def rechercher_redirect(request: Request):
    """Legacy alias — kept for old links / bookmarks. Redirects to /conversations preserving query string."""
    qs = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/conversations{qs}", status_code=301)


@router.get("/conversations", dependencies=[can("list", "conversation")])
def conversations(
    request: Request,
    user_email: str = Depends(get_current_user),
    show: str = Query(default=""),
    q: str = Query(default=""),
    tag: list[str] = Query(default=[]),
    author: list[str] = Query(default=[]),
    everything: bool = Query(default=False, alias="toutes"),
):
    """Universal conversation list (also reports). Renamed from /rechercher."""
    # Why: un admin ne trouve ici les conversations privées des autres que s'il les demande (« Conversations privées »).
    readable = access.readable_by(user_email, as_admin=everything)
    # Parse show param: single value, empty = all
    show_convos = show in ("", "convos", "mine", "shared", "slack")
    origin = "slack" if show == "slack" else None
    show_mine = show == "mine"
    show_reports = show in ("", "reports")

    filter_user = user_email if show_mine else None
    member = user_email if show == "shared" else None

    # Drop tags that no longer match any conversation or report, so a stale link cannot
    # silently empty the list or leave a "ghost" filter marked active.
    existing_names: set[str] = set()
    usage: dict[str, int] = {}
    used_tags = []
    if show_convos:
        used_tags += store.get_used_conversation_tags_by_type(
            readable, user_id=filter_user, origin=origin, member=member
        ).values()
    if show_reports:
        used_tags += store.get_used_report_tags_by_type().values()
    for used in used_tags:
        for t in used:
            existing_names.add(t.name)
            usage[t.name] = usage.get(t.name, 0) + t.count
    active_tags = [t for t in tag if t in existing_names]

    authors = store.list_conversation_authors(readable) if show_convos else []
    existing_authors = {a["user_id"] for a in authors}
    active_authors = [a for a in author if a in existing_authors]

    items = []
    search_interrupted = False

    # Conversations
    if show_convos:
        if q:
            try:
                found = store.search_conversation_ids_by_keyword(
                    q, readable, user_id=filter_user, limit=100, member=member
                )
            except OperationalError as error:
                # 57014 : requête annulée par le délai que le store fixe à la recherche.
                if error.orig.pgcode != "57014":
                    raise
                found, search_interrupted = [], True
            conversations_with_tags = store.list_ranked_conversations_with_tags(
                found,
                readable,
                user_id=filter_user,
                member=member,
                tag_names=active_tags or None,
                authors=active_authors or None,
                origin=origin,
            )
        else:
            conversations_with_tags = store.list_conversations_with_tags(
                readable,
                user_id=filter_user,
                member=member,
                tag_names=active_tags or None,
                limit=100,
                authors=active_authors or None,
                origin=origin,
            )
        for conv, tags in conversations_with_tags:
            if conv.title:
                conv.title = humanize_title(conv.title)
            conv.is_running = conv.needs_response
            conv.tags = tags
            conv.is_mine = conv.user_id == user_email

            # Determine icon
            conv.icon = "ri-chat-3-fill"
            for tag_obj in tags:
                if tag_obj.name == "analyse":
                    conv.icon = "ri-chat-3-fill"
                    break
                elif tag_obj.name == "meta":
                    conv.icon = "ri-settings-3-fill"
                    break
                elif tag_obj.name == "appli":
                    conv.icon = "ri-window-fill"
                    break
            if conv.origin == "slack":
                conv.icon = "ri-slack-fill"

            items.append({
                "type": "conversation",
                "conv": conv,
                "tags": tags,
                "icon": conv.icon,
                "sort_date": conv.updated_at,
                "formatted_date": format_relative_date(conv.updated_at),
                "search": " ".join(
                    filter(
                        None,
                        [
                            (conv.title or "").lower(),
                            (conv.user_id or "").lower(),
                            " ".join(t.label.lower() for t in tags),
                        ],
                    )
                ),
            })

    # Reports
    if show_reports:
        reports_with_tags = store.list_reports_with_tags(tag_names=active_tags or None, limit=100, query=q)
        audit_marks = report_marks.marks(report for report, _ in reports_with_tags)
        for report, tags in reports_with_tags:
            report.tag_objects = tags
            items.append({
                "type": "report",
                "report": report,
                "audit": audit_marks[report.id],
                "tags": tags,
                "icon": "ri-file-text-line",
                "sort_date": report.updated_at,
                "formatted_date": format_relative_date(report.updated_at),
                "search": " ".join(
                    filter(
                        None,
                        [
                            report.title.lower(),
                            (report.user_id or "").lower(),
                            (report.website or "").lower(),
                            (report.category or "").lower(),
                            " ".join(t.label.lower() for t in tags),
                        ],
                    )
                ),
            })

    # Sort by date descending, undated items last
    dated = [i for i in items if i["sort_date"] is not None]
    undated = [i for i in items if i["sort_date"] is None]
    dated.sort(key=lambda x: x["sort_date"], reverse=True)
    items = dated + undated

    # Group by date
    grouped_items = group_items_by_date(items)

    # Merge tags from conversations and reports
    all_tags = {}
    if show_convos:
        conv_tags = store.get_used_conversation_tags_by_type(
            readable,
            active_tag_names=active_tags or None,
            user_id=filter_user,
            origin=origin,
            member=member,
        )
        for tag_type, tag_list in conv_tags.items():
            all_tags.setdefault(tag_type, {})
            for tag_obj in tag_list:
                if tag_obj.name in all_tags[tag_type]:
                    all_tags[tag_type][tag_obj.name].count += tag_obj.count
                else:
                    all_tags[tag_type][tag_obj.name] = tag_obj

    if show_reports:
        report_tags = store.get_used_report_tags_by_type()
        for tag_type, tag_list in report_tags.items():
            all_tags.setdefault(tag_type, {})
            for tag_obj in tag_list:
                if tag_obj.name not in all_tags[tag_type]:
                    all_tags[tag_type][tag_obj.name] = tag_obj

    # Why: l'ordre suit l'usage calculé hors filtres — cocher une case change les compteurs affichés,
    # mais ne doit jamais déplacer les autres sous le curseur.
    all_tags = {k: sorted(v.values(), key=lambda t: (-usage.get(t.name, 0), t.label)) for k, v in all_tags.items()}

    filter_facets = build_search_facets(all_tags)

    pinned_ids = store.get_pinned_ids()

    data = get_sidebar_data(user_email, request)
    return templates.TemplateResponse(
        request,
        "conversations.html",
        {
            "section": "conversations",
            "current_conv": None,
            "grouped_items": grouped_items,
            "filter_facets": filter_facets,
            "active_tags": active_tags,
            "authors": authors,
            "active_authors": active_authors,
            "pinned_ids": pinned_ids,
            "show": show,
            "everything": everything and access.is_admin(user_email),
            "q": q,
            "search_interrupted": search_interrupted,
            **data,
        },
    )


@router.get("/explorations", dependencies=[can("use", "site")])
def explorations(
    conv: str | None = Query(default=None),
    mine: str | None = Query(default=None),
):
    """Legacy explorations list — redirects to /conversations."""
    if conv:
        # Why: seul un identifiant de conversation entre dans l'adresse, jamais un domaine ou un chemin. Temporaire
        # comme les autres redirections vers /c/ (voir `explorations_redirect`).
        if validate_conv_id(conv):
            return RedirectResponse(f"/c/{conv}", status_code=302)
        return RedirectResponse("/conversations?show=convos", status_code=301)

    target = "/conversations?show=mine" if mine == "1" else "/conversations?show=convos"
    return RedirectResponse(target, status_code=301)


@router.get("/explorations/{conv_id}", dependencies=[can("use", "site")])
@router.get("/explorations/{conv_id}/{message:message}", dependencies=[can("use", "site")])
@router.get("/explorations/{conv_id}/{message:message}/{anchor}", dependencies=[can("use", "site")])
def explorations_redirect(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    """Les adresses d'avant /c/ mènent à leur équivalent, segments et paramètres conservés."""
    # Why: ne jamais retirer cette route : les anciennes adresses vivent sans date de fin dans Slack, Notion, les
    # rapports, les tableaux de bord et les alertes.
    if conv_id != "new" and not validate_conv_id(conv_id):
        return RedirectResponse("/conversations?show=convos", status_code=302)
    message, anchor = request.path_params.get("message"), request.path_params.get("anchor", "")
    # Why: le segment arrive décodé ; recopié tel quel, « x%3Fmessage%3D… » enverrait du texte depuis la page.
    kept = f"/{anchor}" if permalinks.ANCHOR_NAME.fullmatch(anchor) else ""
    address = f"/c/{conv_id}" if message is None else f"/c/{conv_id}/{message}{kept}"
    # Why: la requête telle que reçue, ses seuls octets hors ASCII encodés ; `request.url` relit le chemin décodé, où
    # « x%3Fmessage%3D… » en ouvrirait une.
    query = quote(request.scope["query_string"], safe=string.punctuation)
    # Why: la redirection reste, seul son code est temporaire, à passer en 308 une fois /c/ installé pour de bon : un navigateur garde une redirection permanente, et
    # après un retour en arrière du déploiement il enverrait encore vers des adresses que le code d'avant ignore.
    return RedirectResponse(f"{address}?{query}" if query else address, status_code=302)


@router.get("/c/new", dependencies=[can("create", "conversation")])
def new_conversation_page(request: Request, user_email: str = Depends(get_current_user)):
    """Start a new conversation - empty chat UI."""
    data = get_sidebar_data(user_email, request)
    return templates.TemplateResponse(
        request,
        "explorations.html",
        {
            "section": "explorations",
            "current_conv": None,
            "is_new": True,
            "can_upload": True,
            **data,
        },
    )


@router.get("/c/{conv_id}", dependencies=[can("read", "conversation")])
@router.get("/c/{conv_id}/{message:message}", dependencies=[can("read", "conversation")])
@router.get("/c/{conv_id}/{message:message}/{anchor}", dependencies=[can("read", "conversation")])
def conversation_page(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    """View a specific conversation.

    Allows viewing conversations owned by other users (shared via their link).
    The owner's email is shown in the header for shared conversations.
    """
    # Why: une adresse qui ne porte pas un identifiant ne va pas jusqu'à la base, où un octet nul la ferait échouer.
    current_conv = validate_conv_id(conv_id) and store.get_conversation(conv_id, include_messages=False)

    if not current_conv:
        return RedirectResponse("/conversations?show=convos", status_code=302)

    # Check if this is a shared conversation (owned by someone else)
    is_shared = not access.is_owner(current_conv, user_email)
    owner_email = current_conv.user_id if is_shared else None

    if current_conv.title:
        current_conv.title = humanize_title(current_conv.title)

    can_write = access.can_write(current_conv, user_email)
    can_upload = can_write and current_conv.conv_type in ("exploration", None)

    # Why: le bouton prend la place de la barre de saisie ; après un tour échoué, qui peut écrire a déjà « Réessayer ».
    # La route de relance refuse une conversation venue de Slack.
    can_relaunch = (
        is_shared
        and access.is_admin(user_email)
        and current_conv.origin != "slack"
        and not current_conv.needs_response
        and store.left_unanswered(conv_id)
        and (not can_write or store.get_last_message_role(conv_id) == "user")
    )

    data = get_sidebar_data(user_email, request)
    return templates.TemplateResponse(
        request,
        "explorations.html",
        {
            "section": "explorations",
            "current_conv": current_conv,
            "is_shared": is_shared,
            "can_write": can_write,
            "is_owner": access.is_owner(current_conv, user_email),
            "share": share_view(current_conv, user_email),
            "owner_email": owner_email,
            "user_email": user_email,
            "can_upload": can_upload,
            "can_relaunch": can_relaunch,
            "output": conversation_html.output(conv_id, current_conv.needs_response, user_email),
            "audit_notes": audit_notify.notes(conv_id),
            "slack_thread_url": slack_ask.thread_url(current_conv) if current_conv.origin == "slack" else "",
            **data,
        },
    )


def redirect_to_knowledge_file(path: str | None) -> RedirectResponse:
    """Redirige vers une fiche existante ; tout le reste retombe sur l'index."""
    if path and validate_knowledge_path(path):
        return RedirectResponse(f"/knowledge/{path}", status_code=301)
    return RedirectResponse("/knowledge", status_code=301)


@router.get("/connaissances", dependencies=[can("read", "knowledge")])
def knowledge_legacy_redirect(request: Request, user_email: str = Depends(get_current_user)):
    """Ancienne URL française : des liens vivent dans les messages déjà enregistrés."""
    return RedirectResponse("/knowledge" + (f"?{request.url.query}" if request.url.query else ""), status_code=301)


@router.get("/connaissances/{file_path:path}", dependencies=[can("read", "knowledge")])
def knowledge_file_legacy_redirect(file_path: str, user_email: str = Depends(get_current_user)):
    return redirect_to_knowledge_file(file_path)


@router.get("/knowledge", dependencies=[can("read", "knowledge")])
def knowledge_page(
    request: Request,
    user_email: str = Depends(get_current_user),
    file: str | None = Query(default=None),
    section_filter: str | None = Query(default=None, alias="section"),
):
    """Navigateur de la base de connaissances."""
    if file:
        return redirect_to_knowledge_file(file)

    data = get_sidebar_data(user_email, request)
    categories = list_knowledge_files()
    if section_filter:
        categories = {k: v for k, v in categories.items() if k == section_filter or k.startswith(section_filter + "/")}
    active_conversations = store.list_active_knowledge_conversations(access.readable_by(user_email, as_admin=False))
    active_files = {c.file_path: c for c in active_conversations if c.file_path}

    return templates.TemplateResponse(
        request,
        "knowledge.html",
        {
            "section": "sources",
            "categories": categories,
            "current_file": None,
            "active_files": active_files,
            **data,
        },
    )


@router.get("/knowledge/{file_path:path}", dependencies=[can("read", "knowledge")])
def knowledge_file(
    file_path: str,
    request: Request,
    user_email: str = Depends(get_current_user),
):
    """Affiche une fiche de connaissance."""
    data = get_sidebar_data(user_email, request)

    validated_path = validate_knowledge_path(file_path)
    if not validated_path:
        return templates.TemplateResponse(
            request,
            "knowledge.html",
            {
                "section": "sources",
                "error": "Fichier non trouvé",
                "categories": list_knowledge_files(),
                **data,
            },
        )

    return templates.TemplateResponse(
        request,
        "knowledge.html",
        {
            "section": "sources",
            "current_file": file_path,
            "file_html": Markup(render_answer(validated_path.read_text())),
            **data,
        },
    )
