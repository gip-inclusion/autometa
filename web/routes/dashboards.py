"""Dashboard management screen routes."""

import logging
from datetime import timedelta
from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select

from lib.dashboards import DashboardNotFound, update_dashboard
from lib.taxonomy import FACETS_BY_NAME, apply_toggle, load_vocabulary, normalize_tag_name, ordered_facets
from lib.variants import list_variants
from web import access, s3
from web.can import can
from web.concurrency import run_in_thread
from web.cron import DASHBOARD_BATCH, cadence, get_last_runs, next_cron_run
from web.database import store
from web.db import get_db
from web.deps import get_current_user, templates
from web.helpers import format_future_date, format_relative_date, utcnow
from web.models import DashboardPublication, Tag
from web.publications import (
    BLOCKED_CODES,
    ENVIRONMENTS,
    PublicationBlocked,
    drifted_environments,
    list_active_publications,
    list_publications,
    pause_refresh,
    publish,
    resume_refresh,
    unpublish,
)

from .html import get_sidebar_data, group_items_by_date

logger = logging.getLogger(__name__)

router = APIRouter()

VIEWS = ("latest", "mine", "archived", "published")

Slug = Annotated[str, PathParam(pattern=r"^[a-z0-9_-]+$", max_length=100)]
PublicationId = Annotated[str, PathParam(pattern=r"^[a-z0-9]{6}$")]


FACET_TERM_CAP = 6


def facet_filters(active_tags: list[str], slugs: set[str] | None = None) -> list[dict]:
    """Facettes affichables : celles portant au moins un terme utilisé, dans l'ordre TDB."""
    used = store.get_used_dashboard_tags_by_type(slugs=slugs)
    filters = []
    for facet in ordered_facets("dashboard"):
        terms = used.get(facet.name)
        if not terms:
            continue
        # Why: l'ordre ne dépend que des compteurs (stables, calculés hors filtre) — cocher une
        # case ne doit jamais déplacer les autres sous le curseur.
        ranked = sorted(terms, key=lambda t: (-t["count"], t["label"]))
        head, tail = ranked[:FACET_TERM_CAP], ranked[FACET_TERM_CAP:]
        # Why: un terme sélectionné hors du top N doit rester visible, sinon on ne peut plus le décocher.
        selected_tail = [t for t in tail if t["name"] in active_tags]
        filters.append({
            "name": facet.name,
            "label": facet.label,
            "terms": sorted(head + selected_tail, key=lambda t: (-t["count"], t["label"])),
            "overflow": [t for t in tail if t["name"] not in active_tags],
        })
    return filters


def matches(q: str, title: str, author_email: str, *more: str) -> bool:
    """Vrai si chaque mot de la recherche figure dans le titre, l'auteur sans le domaine commun, ou le reste."""
    haystack = " ".join([title, author_email.removesuffix("@inclusion.gouv.fr"), *more]).lower()
    return all(word in haystack for word in q.lower().split())


def build_published_groups() -> list[dict]:
    """Active publications grouped by dashboard (most recently published first), production line first."""
    pubs = list_active_publications()
    for p in pubs:
        p["published_relative"] = format_relative_date(p["published_at"]) if p.get("published_at") else ""
        p["refresh_relative"] = (
            format_relative_date(p["last_successful_refresh_at"]) if p.get("last_successful_refresh_at") else ""
        )
        p["paused_relative"] = format_relative_date(p["refresh_paused_at"]) if p.get("refresh_paused_at") else ""
        prefix, _, name = p["url"].split("://", 1)[-1].rpartition("/")
        p["url_prefix"] = f"{prefix}/"
        p["url_name"] = name
    groups: dict[str, dict] = {}
    for p in pubs:
        group = groups.setdefault(
            p["dashboard_slug"],
            {"slug": p["dashboard_slug"], "title": p["dashboard_title"], "publications": []},
        )
        group["publications"].append(p)
    for group in groups.values():
        group["publications"].sort(key=lambda p: 0 if p["environment"] == "production" else 1)
    return list(groups.values())


@router.get("/dashboards", dependencies=[can("read", "dashboard")])
def dashboards_page(
    request: Request,
    user_email: str = Depends(get_current_user),
    view: str = Query(default="latest"),
    q: str = Query(default=""),
    tag: list[str] = Query(default=[]),
):
    if view not in VIEWS:
        view = "latest"

    grouped_items = None
    pinned_cards = []
    published_groups = None
    active_tags = [t for t in tag if t]
    facet_slugs = None

    if view == "published":
        published_groups = build_published_groups()
        facet_slugs = {g["slug"] for g in published_groups}
        if active_tags or q:
            authors = {d["slug"]: d["first_author_email"] for d in store.list_dashboards(tag_names=active_tags)}
            published_groups = [
                g for g in published_groups if g["slug"] in authors and matches(q, g["title"], authors[g["slug"]])
            ]
    else:
        active = store.list_dashboards(tag_names=active_tags)

        if view == "archived":
            items = store.list_archived_dashboards(tag_names=active_tags)
        elif view == "mine":
            items = [d for d in active if d["first_author_email"] == user_email]
        else:
            items = active

        items = [d for d in items if matches(q, d["title"], d["first_author_email"], d["description"], *d["tags"])]

        if view == "latest":
            active_by_slug = {d["slug"]: d for d in active}
            pinned_cards = [
                active_by_slug[p.item_id] for p in store.list_pinned_items("app") if p.item_id in active_by_slug
            ]

        last_runs = get_last_runs()
        for d in items:
            run = last_runs.get(d["slug"])
            d["cron_status"] = run["status"] if run else None
            d["cron_run_date"] = format_relative_date(run["started_at"]) if run and run.get("started_at") else None
            d["updated_date"] = format_relative_date(d["updated"]) if d.get("updated") else ""
            d["sort_date"] = d["updated"]

        grouped_items = group_items_by_date(items)

    data = get_sidebar_data(user_email, request)
    return templates.TemplateResponse(
        request,
        "dashboards.html",
        {
            "section": "dashboards",
            "current_conv": None,
            "view": view,
            "q": q,
            "grouped_items": grouped_items,
            "pinned_cards": pinned_cards,
            "published_groups": published_groups,
            "facets": facet_filters(active_tags, facet_slugs),
            "active_tags": active_tags,
            **data,
        },
    )


def page_leak_warning(slug: str) -> str | None:
    """Ce que la page d'un TDB converti laisse fuir : le referrer, ou l'URL réelle vers Matomo."""
    index_html = s3.interactive.download(f"{slug}/index.html") or b""
    problems = []
    if b'content="no-referrer"' not in index_html:
        problems.append("aucune balise referrer no-referrer")
    if b"container_" in index_html and b"matomo" in index_html.lower():
        problems.append("le conteneur Matomo est chargé par la page, avant la lecture de ?q")
    if not problems:
        return None
    return "La page peut laisser fuir le jeton : " + " ; ".join(problems) + ". Repartir du gabarit multi-sources."


def variants_with_links(slug: str, dashboard_publications: list[dict]) -> list[dict]:
    """Déclinaisons d'un TDB avec leurs liens publics et la présence de leur fichier de données."""
    declared = list_variants(slug)
    if not declared:
        return []
    present = {f["path"].rsplit("/", 1)[-1] for f in s3.interactive.list_files(f"{slug}/data/")}
    return [
        {
            "key": v["key"],
            "label": v["label"],
            "token": v["token"],
            "url": v["url"],
            "public_urls": [f"{p['url']}/?q={v['token']}" for p in dashboard_publications],
            "has_data": f"{v['token']}.json" in present,
        }
        for v in declared
    ]


@router.get("/dashboards/{slug}", dependencies=[can("read", "dashboard")])
def dashboard_redirect(slug: Slug, user_email: str = Depends(get_current_user)):
    return RedirectResponse(f"/dashboards/{slug}/edit", status_code=301)


@router.get("/api/dashboards/{slug}/variants", dependencies=[can("read", "dashboard")])
def dashboard_variants(slug: Slug, user_email: str = Depends(get_current_user)):
    if store.get_dashboard(slug) is None:
        return JSONResponse({"error": "Dashboard not found"}, status_code=404)
    return {"slug": slug, "variants": variants_with_links(slug, list_publications(slug))}


@router.get("/api/dashboards/{slug}/version", dependencies=[can("read", "dashboard")])
def dashboard_version(slug: Slug, user_email: str = Depends(get_current_user)):
    """Ce qui est servi d'un TDB, lu sur S3 : l'ETag de chaque fichier, et ceux qu'un navigateur peut encore garder périmés."""
    dashboard = store.name_dashboards([slug]).get(slug)
    if dashboard is None:
        return JSONResponse({"error": "Tableau de bord introuvable."}, status_code=404)
    try:
        stored = s3.interactive.list_files(f"{slug}/", raise_errors=True)
    except (ClientError, BotoCoreError) as error:
        logger.warning("Files of a dashboard could not be listed: %s", error)
        return JSONResponse({"error": "Stockage injoignable."}, status_code=503)
    # Why: un script n'est jamais servi, le changer ne change rien à la page.
    served = {f["path"].removeprefix(f"{slug}/"): f for f in stored if not f["path"].endswith(".py")}
    # Why: /interactive/ laisse un navigateur garder un fichier une heure (web/app.py, serve_interactive).
    kept_since = utcnow() - timedelta(hours=1)
    return {
        "slug": slug,
        "title": dashboard.title,
        "owner": "vous" if dashboard.is_owned_by(user_email) else dashboard.owner,
        "persists": dashboard.persists,
        "files": {path: f["etag"] for path, f in served.items()},
        "recent": [path for path, f in served.items() if f["last_modified"] > kept_since],
    }


@router.get("/dashboards/{slug}/edit", dependencies=[can("read", "dashboard")])
def dashboard_detail(slug: Slug, request: Request, user_email: str = Depends(get_current_user)):
    dashboard = store.get_dashboard(slug)
    if dashboard is None:
        return RedirectResponse("/dashboards", status_code=302)

    cron_cadence = cadence(dashboard["cron_schedule"])
    dashboard["formatted_date"] = format_relative_date(dashboard["updated"]) if dashboard.get("updated") else ""
    dashboard_publications = list_publications(slug)
    can_publish = not (dashboard["has_api_access"] or dashboard["has_persistence"])

    drifted = drifted_environments(slug, dashboard_publications)
    dashboard_drifted = bool(drifted)
    drift_has_production = "production" in drifted
    has_active_production = any(p["environment"] == "production" for p in dashboard_publications)
    relative_updated = dashboard["formatted_date"]

    for p in dashboard_publications:
        p["last_refresh_relative"] = (
            format_relative_date(p["last_successful_refresh_at"]) if p.get("last_successful_refresh_at") else ""
        )
        p["paused_relative"] = format_relative_date(p["refresh_paused_at"]) if p.get("refresh_paused_at") else ""

    last_run = None
    next_run_label = ""
    if dashboard["has_cron"]:
        last_run = get_last_runs(slug).get(slug)
        if last_run and last_run["started_at"]:
            last_run["formatted_date"] = format_relative_date(last_run["started_at"])
        if dashboard["cron_enabled"]:
            next_run_label = format_future_date(next_cron_run(dashboard["cron_schedule"], DASHBOARD_BATCH))

    is_pinned = ("app", slug) in store.get_pinned_ids()
    data = get_sidebar_data(user_email, request)
    return templates.TemplateResponse(
        request,
        "dashboard_detail.html",
        {
            "section": "dashboards",
            "current_conv": None,
            "dashboard": dashboard,
            "variants": (declared := variants_with_links(slug, dashboard_publications)),
            "page_leak_warning": page_leak_warning(slug) if declared and dashboard["obfuscate_variants"] else None,
            "publications": dashboard_publications,
            "can_publish": can_publish,
            "dashboard_drifted": dashboard_drifted,
            "drifted_environments": drifted,
            "drift_has_production": drift_has_production,
            "has_active_production": has_active_production,
            "relative_updated": relative_updated,
            "cron_cadence": cron_cadence,
            "last_run": last_run,
            "next_run_label": next_run_label,
            "is_pinned": is_pinned,
            "is_admin": access.is_admin(user_email),
            **tag_editor_context(slug, dashboard["tags"]),
            **data,
        },
    )


@router.post("/api/dashboards/{slug}/archive", dependencies=[can("write", "dashboard")])
async def toggle_archive(slug: Slug, request: Request, user_email: str = Depends(get_current_user)):
    body = await request.body()
    payload = (await request.json()) if body else {}
    archived = bool(payload.get("archived", True))
    if archived:
        for pub in list_publications(slug, active_only=True):
            await run_in_thread(unpublish, pub["publication_id"])
    try:
        update_dashboard(slug=slug, updater_email=user_email, is_archived=archived)
    except DashboardNotFound:
        return JSONResponse({"error": "Dashboard not found"}, status_code=404)
    return {"slug": slug, "is_archived": archived}


@router.post("/api/dashboards/{slug}/api-access", dependencies=[can("write", "dashboard")])
async def toggle_api_access(slug: Slug, request: Request, user_email: str = Depends(get_current_user)):
    body = await request.body()
    payload = (await request.json()) if body else {}
    enabled = bool(payload.get("enabled", True))
    try:
        update_dashboard(slug=slug, updater_email=user_email, has_api_access=enabled)
    except DashboardNotFound:
        return JSONResponse({"error": "Dashboard not found"}, status_code=404)
    return {"slug": slug, "has_api_access": enabled}


def tag_editor_context(slug: str, dashboard_tags: list[str]) -> dict:
    """Vocabulaire actif groupé par facette, avec l'état coché du TDB."""
    with get_db() as session:
        vocabulary = load_vocabulary(session)
    groups = []
    for facet in ordered_facets("dashboard"):
        terms = vocabulary.get(facet.name, [])
        # Why: une facette extensible reste offerte même vide, sinon on ne peut jamais y créer le premier terme.
        if not terms and not facet.user_extensible:
            continue
        groups.append({
            "name": facet.name,
            "label": facet.label,
            "single": facet.max_terms == 1,
            "extensible": facet.user_extensible,
            "selected": [t.label for t in terms if t.name in dashboard_tags],
            "terms": [
                {
                    "name": t.name,
                    "label": t.label,
                    "description": t.description,
                    "pending": t.pending,
                    "checked": t.name in dashboard_tags,
                }
                for t in terms
            ],
        })
    return {"slug": slug, "tag_groups": groups, "dashboard_tags": dashboard_tags}


@router.post("/api/dashboards/{slug}/tags", dependencies=[can("write", "dashboard")])
async def toggle_dashboard_tag(slug: Slug, request: Request, user_email: str = Depends(get_current_user)):
    form = await request.form()
    name = (form.get("tag") or "").strip()
    facet = (form.get("facet") or "").strip()
    dashboard = store.get_dashboard(slug)
    if dashboard is None:
        return JSONResponse({"error": "Dashboard not found"}, status_code=404)

    with get_db() as session:
        facet_of = dict(session.execute(select(Tag.name, Tag.type).where(Tag.active)).all())

    current = list(dashboard["tags"])
    if not name and facet:
        target = [t for t in current if facet_of.get(t) != facet]
    elif name in facet_of:
        target = apply_toggle(current, name, facet_of)
    else:
        return JSONResponse({"error": f"Unknown or inactive tag: {name}"}, status_code=400)

    update_dashboard(slug=slug, updater_email=user_email, set_tags=target)

    return templates.TemplateResponse(request, "_dashboard_tags_oob.html", tag_editor_context(slug, target))


@router.post("/api/dashboards/{slug}/tags/new", dependencies=[can("write", "dashboard")])
async def create_dashboard_tag(slug: Slug, request: Request, user_email: str = Depends(get_current_user)):
    form = await request.form()
    facet = (form.get("facet") or "").strip()
    label = (form.get("label") or "").strip()[:80]
    dashboard = store.get_dashboard(slug)
    if dashboard is None:
        return JSONResponse({"error": "Dashboard not found"}, status_code=404)

    definition = FACETS_BY_NAME.get(facet)
    if definition is None or not definition.user_extensible:
        return JSONResponse({"error": f"Facette non extensible : {facet}"}, status_code=400)

    name = normalize_tag_name(label)
    if not name:
        return JSONResponse({"error": "Libellé vide"}, status_code=400)

    with get_db() as session:
        existing = session.scalar(select(Tag).where(Tag.name == name))
        if existing is None:
            session.add(Tag(name=name, type=facet, label=label, active=True, pending=True))
            session.flush()
            logger.info("tag proposé par %s : %s (%s)", user_email, name, facet)
        elif not existing.active:
            return JSONResponse({"error": f"Terme désactivé : {name}"}, status_code=400)
        facet_of = dict(session.execute(select(Tag.name, Tag.type).where(Tag.active)).all())

    target = apply_toggle(list(dashboard["tags"]), name, facet_of) if name not in dashboard["tags"] else None
    if target is not None:
        update_dashboard(slug=slug, updater_email=user_email, set_tags=target)

    return templates.TemplateResponse(
        request, "_dashboard_tags.html", tag_editor_context(slug, target or list(dashboard["tags"]))
    )


@router.post("/api/dashboards/{slug}/rename", dependencies=[can("write", "dashboard")])
async def rename_dashboard(slug: Slug, request: Request, user_email: str = Depends(get_current_user)):
    body = await request.body()
    payload = (await request.json()) if body else {}
    title = (payload.get("title") or "").strip()
    if not title:
        return JSONResponse({"error": "Title required"}, status_code=400)
    try:
        update_dashboard(slug=slug, updater_email=user_email, title=title)
    except DashboardNotFound:
        return JSONResponse({"error": "Dashboard not found"}, status_code=404)
    return {"slug": slug, "title": title}


@router.post("/api/dashboards/{slug}/schedule", dependencies=[can("write", "dashboard")])
async def update_dashboard_schedule(slug: Slug, request: Request, user_email: str = Depends(get_current_user)):
    body = await request.body()
    payload = (await request.json()) if body else {}
    cron_schedule = payload.get("cron_schedule")
    cron_timeout = payload.get("cron_timeout")
    if cron_timeout is not None:
        try:
            cron_timeout = int(cron_timeout)
        except TypeError, ValueError:
            return JSONResponse({"error": "Invalid timeout"}, status_code=400)
    try:
        update_dashboard(
            slug=slug,
            updater_email=user_email,
            cron_schedule=cron_schedule,
            cron_timeout=cron_timeout,
        )
    except DashboardNotFound:
        return JSONResponse({"error": "Dashboard not found"}, status_code=404)
    except ValueError:
        return JSONResponse({"error": "Cadence ou timeout invalide"}, status_code=400)
    return {"ok": True, "slug": slug}


@router.post("/api/dashboards/{slug}/publish", dependencies=[can("publish", "dashboard")])
async def publish_dashboard(slug: Slug, request: Request, user_email: str = Depends(get_current_user)):
    body = await request.body()
    payload = (await request.json()) if body else {}
    environment = payload.get("environment", "staging")
    if environment not in ENVIRONMENTS:
        return JSONResponse({"error": "Invalid environment"}, status_code=400)
    try:
        return await run_in_thread(publish, slug, environment, user_email)
    except PublicationBlocked as exc:
        reason = exc.code if exc.code in BLOCKED_CODES else "blocked"
        body = {"error": "publication_blocked", "reason": reason}
        if exc.detail:
            body["detail"] = exc.detail
        return JSONResponse(body, status_code=409)


@router.post("/api/publications/{publication_id}/unpublish", dependencies=[can("publish", "dashboard")])
async def unpublish_publication(publication_id: PublicationId, user_email: str = Depends(get_current_user)):
    if not await run_in_thread(unpublish, publication_id):
        return JSONResponse({"error": "Not found"}, status_code=404)
    return {"ok": True}


@router.post("/api/publications/{publication_id}/refresh-pause", dependencies=[can("publish", "dashboard")])
async def pause_publication_refresh(publication_id: PublicationId, user_email: str = Depends(get_current_user)):
    if pause_refresh(publication_id) or _publication_exists(publication_id):
        return {"ok": True, "paused": True}
    return JSONResponse({"error": "Not found"}, status_code=404)


@router.post("/api/publications/{publication_id}/refresh-resume", dependencies=[can("publish", "dashboard")])
async def resume_publication_refresh(publication_id: PublicationId, user_email: str = Depends(get_current_user)):
    if resume_refresh(publication_id) or _publication_exists(publication_id):
        return {"ok": True, "paused": False}
    return JSONResponse({"error": "Not found"}, status_code=404)


def _publication_exists(publication_id: str) -> bool:
    with get_db() as session:
        return (
            session.scalar(
                select(DashboardPublication).where(
                    DashboardPublication.publication_id == publication_id,
                    DashboardPublication.unpublished_at.is_(None),
                )
            )
            is not None
        )
