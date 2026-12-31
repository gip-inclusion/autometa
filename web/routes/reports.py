"""Reports: API routes + HTML views."""

import json
import logging
import re

import httpx
import markdown as md
import nh3
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from markupsafe import Markup

from lib import ascii_text, notion
from web import access, report_marks
from web.can import Refused, can
from web.database import get_db, store
from web.deps import get_current_user, templates
from web.models import Report

from .html import get_sidebar_data

logger = logging.getLogger(__name__)

# --- HTML routes ---

html_router = APIRouter()


@html_router.get("/rapports", dependencies=[can("read", "report")])
def rapports_list(report_id: int | None = Query(default=None, alias="id")):
    """Legacy rapports list — redirects to /rechercher."""
    if report_id is not None:
        return RedirectResponse(f"/rapports/{int(report_id)}", status_code=301)
    return RedirectResponse("/rechercher?show=reports", status_code=301)


@html_router.get("/rapports/{report_id}.txt", dependencies=[can("read", "report")])
def rapport_txt(report_id: int):
    """Ancienne « version exportable » — les liens déjà partagés doivent continuer de mener au rapport."""
    # Why: `int()` est redondant — FastAPI a déjà converti le paramètre — mais l'analyse statique ne
    # suit pas la coercition et lit une redirection ouverte. Même parade qu'à `rapports_list`.
    return RedirectResponse(f"/rapports/{int(report_id)}.md", status_code=301)


def download_filename(report: Report) -> str:
    """Nom du fichier téléchargé, tiré du titre et replié sur le numéro quand le titre ne donne rien."""
    slug = ascii_text.slug(report.title or "")
    return f"{slug}.md" if slug else f"rapport-{report.id}.md"


@html_router.get("/rapports/{report_id}.md", dependencies=[can("read", "report")])
def rapport_markdown(report_id: int, user_email: str = Depends(get_current_user)):
    report = store.get_report(report_id)
    if not report:
        return JSONResponse({"error": "Report not found"}, status_code=404)
    return PlainTextResponse(
        report_marks.with_note(report.content or "", report_marks.marks([report])[report_id]),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{download_filename(report)}"'},
    )


@html_router.get("/rapports/{report_id}", dependencies=[can("read", "report")])
def rapport_detail(report_id: int, request: Request, user_email: str = Depends(get_current_user)):
    data = get_sidebar_data(user_email, request)

    current_report = store.get_report(report_id)
    if not current_report:
        return JSONResponse({"error": "Report not found"}, status_code=404)

    current_report_tags = store.get_report_tags(report_id)
    report_front_matter, report_html = render_report_content(current_report.content)

    return templates.TemplateResponse(
        request,
        "rapports.html",
        {
            "section": "conversations",
            "show": "reports",
            "current_report": current_report,
            "current_report_tags": current_report_tags,
            "report_front_matter": report_front_matter,
            "report_html": report_html,
            "audit_mark": report_marks.marks([current_report])[report_id],
            **data,
        },
    )


def render_report_content(raw_content: str) -> tuple[dict, Markup]:
    front_matter = {}
    content = raw_content

    fm_match = re.match(r"^---\n(.*?)\n---\n", content, re.DOTALL)
    if fm_match:
        for line in fm_match.group(1).split("\n"):
            idx = line.find(":")
            if idx > 0:
                key = line[:idx].strip().lower()
                value = line[idx + 1 :].strip()
                front_matter[key] = value
        content = content[fm_match.end() :]

    # Why: the agent writes reports, so nothing active survives; heading ids keep in-report links, the
    # mermaid class lets the page draw diagrams.
    html = nh3.clean(
        md.markdown(content, extensions=["fenced_code", "tables", "toc"]),
        attributes={**nh3.ALLOWED_ATTRIBUTES, **dict.fromkeys(("h1", "h2", "h3", "h4", "h5", "h6"), {"id"})},
        allowed_classes={"code": {"language-mermaid"}},
    )
    html = html.replace("<table>", '<table class="table table-sm table-striped">')

    return front_matter, Markup(html)


# --- Apps pin/unpin ---


@html_router.post("/api/apps/{slug}/pin", dependencies=[can("pin", "home")])
async def pin_app(slug: str, request: Request, user_email: str = Depends(get_current_user)):
    apps = {a["slug"]: a for a in store.list_dashboards()}
    app = apps.get(slug)
    if not app:
        return JSONResponse({"error": "App not found"}, status_code=404)

    body = await request.body()
    data = (await request.json()) if body else {}
    label = data.get("label", "").strip() or app["title"]
    store.pin_item("app", slug, label)
    return {"ok": True, "label": label}


@html_router.delete("/api/apps/{slug}/pin", dependencies=[can("pin", "home")])
def unpin_app(slug: str, user_email: str = Depends(get_current_user)):
    store.unpin_item("app", slug)
    return {"ok": True}


# --- API routes ---

api_router = APIRouter(prefix="/api/reports")


@api_router.get("/tags", dependencies=[can("read", "report")])
def list_tags(type: str | None = Query(default=None, alias="type")):
    if type:
        tags = store.get_all_tags(tag_type=type)
    else:
        tags = store.get_all_tags()

    return {"tags": [{"name": t.name, "type": t.type, "label": t.label} for t in tags]}


@api_router.get("", dependencies=[can("read", "report")])
def list_reports(
    website: str | None = Query(default=None),
    category: str | None = Query(default=None),
    limit: int = Query(default=50),
):
    reports = store.list_reports(website=website, category=category, limit=limit)
    return {
        "reports": [
            {
                "id": r.id,
                "title": r.title,
                "website": r.website,
                "category": r.category,
                "conversation_id": r.conversation_id,
                "version": r.version,
                "updated_at": r.updated_at.isoformat(),
                "links": {
                    "self": f"/api/reports/{r.id}",
                    "conversation": f"/api/conversations/{r.conversation_id}",
                },
            }
            for r in reports
        ]
    }


@api_router.get("/{report_id}", dependencies=[can("read", "report")])
def get_report(report_id: int):
    report = store.get_report(report_id)
    if not report:
        return JSONResponse({"error": "Report not found"}, status_code=404)

    return {
        "id": report.id,
        "title": report.title,
        "website": report.website,
        "category": report.category,
        "tags": report.tags,
        "original_query": report.original_query,
        "version": report.version,
        "content": report.content,
        "source_conversation_id": report.source_conversation_id,
        "created_at": report.created_at.isoformat(),
        "updated_at": report.updated_at.isoformat(),
        "links": {
            "self": f"/api/reports/{report.id}",
            "view": f"/rapports/{report.id}",
        },
    }


@api_router.delete("/{report_id}", dependencies=[can("delete", "report")])
def delete_report(report_id: int):
    if store.delete_report(report_id):
        return Response(status_code=200)
    return JSONResponse({"error": "Report not found"}, status_code=404)


@api_router.post("/{report_id}/archive", dependencies=[can("write", "report")])
def archive_report(report_id: int):
    if store.archive_report(report_id):
        return Response(status_code=200)
    return JSONResponse({"error": "Report not found"}, status_code=404)


@api_router.post("", dependencies=[can("create", "report")])
async def create_report(request: Request, user_email: str = Depends(get_current_user)):
    data = await request.json()
    if not data or "title" not in data or "content" not in data:
        return JSONResponse({"error": "Missing title or content"}, status_code=400)
    # Why: un rapport rattaché à une conversation y ajoute un message : c'est une écriture dans cette conversation.
    source = data.get("source_conversation_id")
    if source:
        conv = store.get_conversation(source, include_messages=False)
        if not conv:
            return JSONResponse({"error": "Conversation not found"}, status_code=404)
        if not access.can_write(conv, user_email):
            raise Refused

    report = store.create_report(
        title=data["title"],
        content=data["content"],
        website=data.get("website"),
        category=data.get("category"),
        tags=data.get("tags"),
        original_query=data.get("original_query"),
        source_conversation_id=data.get("source_conversation_id"),
        user_id=user_email,
    )

    if not report:
        return JSONResponse({"error": "Failed to create report"}, status_code=500)

    if data.get("tags"):
        store.set_report_tags(report.id, data["tags"], update_timestamp=False)

    if data.get("source_conversation_id"):
        store.add_message(
            data["source_conversation_id"], "report", json.dumps({"report_id": report.id, "title": report.title})
        )

    return JSONResponse(
        {
            "id": report.id,
            "title": report.title,
            "links": {
                "self": f"/api/reports/{report.id}",
                "view": f"/rapports/{report.id}",
            },
        },
        status_code=201,
    )


@api_router.post("/{report_id}/publish-notion", dependencies=[can("write", "report")])
def publish_to_notion(report_id: int):
    if not notion.is_configured():
        return JSONResponse({"error": "Notion not configured"}, status_code=503)

    report = store.get_report(report_id)
    if not report:
        return JSONResponse({"error": "Report not found"}, status_code=404)

    if report.notion_url:
        return {"url": report.notion_url}

    try:
        _page_id, url = notion.publish_report(
            title=report.title,
            content=report_marks.with_note(report.content or "", report_marks.marks([report])[report_id]),
            website=report.website,
            original_query=report.original_query,
        )
    except httpx.HTTPStatusError as e:
        body = e.response.text[:200]
        logger.error("Notion API error %d: %s", e.response.status_code, body)
        return JSONResponse({"error": "Notion API error"}, status_code=502)
    # Why: Notion client may raise various errors (network, JSON parsing, auth);
    # this endpoint must return a clean HTTP error, not crash.
    except Exception:
        logger.exception("Notion publish failed")
        return JSONResponse({"error": "Failed to publish to Notion"}, status_code=500)

    with get_db() as session:
        report_obj = session.get(Report, report_id)
        if report_obj:
            report_obj.notion_url = url

    return {"url": url}


@api_router.post("/{report_id}/pin", dependencies=[can("pin", "home")])
async def pin_report(report_id: int, request: Request, user_email: str = Depends(get_current_user)):
    report = store.get_report(report_id)
    if not report:
        return JSONResponse({"error": "Report not found"}, status_code=404)

    body = await request.body()
    data = (await request.json()) if body else {}
    label = data.get("label", "").strip() or report.title
    store.pin_item("report", str(report_id), label)
    return {"ok": True, "label": label}


@api_router.delete("/{report_id}/pin", dependencies=[can("pin", "home")])
def unpin_report(report_id: int, user_email: str = Depends(get_current_user)):
    store.unpin_item("report", str(report_id))
    return {"ok": True}


@api_router.get("/{report_id}/tags", dependencies=[can("read", "report")])
def get_report_tags(report_id: int):
    tags = store.get_report_tags(report_id)
    return {"tags": [{"name": t.name, "type": t.type, "label": t.label} for t in tags]}


@api_router.put("/{report_id}/tags", dependencies=[can("write", "report")])
async def set_report_tags(report_id: int, request: Request):
    data = await request.json()
    if not data or "tags" not in data:
        return JSONResponse({"error": "Missing 'tags' field"}, status_code=400)

    tag_names = data["tags"]
    if not isinstance(tag_names, list):
        return JSONResponse({"error": "'tags' must be a list"}, status_code=400)

    store.set_report_tags(report_id, tag_names)
    tags = store.get_report_tags(report_id)
    return {"tags": [{"name": t.name, "type": t.type, "label": t.label} for t in tags]}
