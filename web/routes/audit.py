"""Audit screen, admins only: the findings of the conversation audit, their issues and the runs that produced them."""

from collections import Counter
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import StringConstraints
from sqlalchemy import Text, case, cast, func, select

from web import audit_notify, audit_ticket, audit_triage
from web.config import ADMIN_USERS
from web.db import get_db
from web.deps import get_current_user, same_origin, templates
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditRun, AuditSend, Conversation

from .html import get_sidebar_data

SEVERITIES = ("CRITIQUE", "GRAVE", "MOYEN", "MINEUR")
STATUSES = {
    "to_triage": "à trier",
    "watched": "suivi",
    "accepted": "accepté",
    "resolved": "résolu",
    "ignored": "écarté",
}
VERIFICATIONS = {"confirmed": "confirmé", "partial": "partiel", "unverified": "non vérifié"}
# Why: MOYEN and MINEUR findings are noisy one by one and old ones are history; the page opens on what needs a look.
DEFAULT_VIEW = "/audit/findings?severity=CRITIQUE&severity=GRAVE&days=30"
# Why: an ignored issue is settled; the page opens on the ones that still ask for something.
DEFAULT_ISSUES = "/audit?status=to_triage&status=watched&status=accepted"
# Why: a page of findings stays readable; the filters narrow it down, the count says how many are left out.
PAGE = 200
# The filters of the findings, by query parameter: each takes several values, and none means all.
FACETS = {
    "severity": ("Sévérité", AuditFinding.severity),
    "status": ("Statut", AuditFinding.status),
    "verification": ("Vérification", AuditFinding.verification),
    "criterion": ("Critère", AuditFinding.criterion),
    "cause": ("Cause", AuditFinding.cause),
    "issue": ("Problème", AuditIssue.code),
    "author": ("Auteur", AuditFinding.author_email),
    "run": ("Run", cast(AuditFinding.run_id, Text)),
}


def admin_only(user_email: str = Depends(get_current_user)) -> None:
    """Why: 404 and not 403, the page describes colleagues' errors and its existence is not everyone's business."""
    if user_email not in ADMIN_USERS:
        raise HTTPException(status_code=404)


# Why: checked before the parameters, so a stranger gets the same 404 whatever they send; only a body that is not
# JSON at all is refused before, by FastAPI, with a 422 that says no more than the code of this public repository.
router = APIRouter(dependencies=[Depends(admin_only)])


def columns(row) -> dict:
    """The plain column values of a row: the template renders after the session is closed."""
    return {column.key: getattr(row, column.key) for column in row.__table__.columns}


def joined(statement):
    return statement.select_from(AuditFinding).outerjoin(AuditIssue, AuditIssue.id == AuditFinding.issue_id)


def matching(chosen: dict[str, list[str]], days: int, correction: bool, but: str = "") -> list:
    """The conditions of the chosen filters, leaving out the filter `but`: its own counts must not depend on it."""
    conditions = [column.in_(chosen[key]) for key, (_, column) in FACETS.items() if chosen[key] and key != but]
    conditions += [AuditFinding.message_at >= utcnow() - timedelta(days=days)] if days else []
    conditions += [AuditFinding.correction != ""] if correction else []
    return conditions


def terms(key: str, counts: dict[str, int], chosen: list[str], definitions: dict[str, str]) -> list[dict]:
    """The values offered by one filter, with what each is called and how many findings it would show."""
    fixed = {"severity": dict.fromkeys(SEVERITIES), "status": STATUSES, "verification": VERIFICATIONS}.get(key)
    values = list(fixed) if fixed else sorted(counts, key=lambda value: (-counts[value], value))
    labels = {
        "status": STATUSES,
        "verification": VERIFICATIONS,
        "author": {value: value.split("@")[0] for value in values},
        "run": {value: f"Run {value}" for value in values},
    }.get(key, {})
    return [
        {
            "value": value,
            "label": labels.get(value, value),
            "hint": definitions.get(value, "") if key == "criterion" else "",
            "count": counts.get(value, 0),
            "checked": value in chosen,
        }
        for value in values
    ]


def severity_counts(rows) -> dict:
    """Counts by severity for each owner of findings, from rows of (owner, severity, count)."""
    counts = {}
    for owner, severity, n in rows:
        counts.setdefault(owner, {})[severity] = n
    return counts


@router.get("/audit/findings")
def findings_page(
    request: Request, days: int = 0, correction: bool = False, user_email: str = Depends(get_current_user)
):
    if not request.query_params:
        return RedirectResponse(DEFAULT_VIEW)
    chosen = {key: request.query_params.getlist(key) for key in FACETS}
    conditions = matching(chosen, days, correction)
    rank = case({name: position for position, name in enumerate(SEVERITIES)}, value=AuditFinding.severity)
    with get_db() as session:
        definitions = dict(session.execute(select(AuditCriterion.code, AuditCriterion.definition)).all())
        personal = audit_notify.personal_data(session)
        rows = session.execute(
            joined(select(AuditFinding, AuditIssue.code, AuditIssue.title, Conversation.title, AuditSend))
            .outerjoin(Conversation, Conversation.id == AuditFinding.conversation_id)
            .outerjoin(AuditSend, AuditSend.id == AuditFinding.send_id)
            .where(*conditions)
            .order_by(rank, AuditFinding.message_at.desc(), AuditFinding.id)
            .limit(PAGE)
        ).all()
        facets = [
            {
                "key": key,
                "title": title,
                "terms": terms(
                    key,
                    dict(
                        session.execute(
                            joined(select(column, func.count()))
                            .where(*matching(chosen, days, correction, but=key), column.is_not(None))
                            .group_by(column)
                        ).all()
                    ),
                    chosen[key],
                    definitions,
                ),
            }
            for key, (title, column) in FACETS.items()
        ]
        context = {
            "view": "findings",
            "days": days,
            "correction": correction,
            "filtered": request.url.path + "?" + request.url.query != DEFAULT_VIEW,
            "total": session.scalar(joined(select(func.count(AuditFinding.id))).where(*conditions)),
            "findings": [
                {
                    **columns(f),
                    "issue": code,
                    "issue_title": issue_title,
                    "title": title,
                    "correctable": audit_notify.correctable(f, personal),
                    "told": columns(sent) if sent else None,
                }
                for f, code, issue_title, title, sent in rows
            ],
            "facets": facets,
            "definitions": definitions,
            "problems": session.execute(select(AuditIssue.code, AuditIssue.title).order_by(AuditIssue.id)).all(),
        }
    return page(request, user_email, context)


@router.get("/audit")
def issues_page(
    request: Request,
    issue: str = "",
    status: list[str] = Query(default=[]),
    user_email: str = Depends(get_current_user),
):
    if not request.query_params:
        return RedirectResponse(DEFAULT_ISSUES)
    with get_db() as session:
        counts = severity_counts(
            session.execute(
                select(AuditFinding.issue_id, AuditFinding.severity, func.count()).group_by(
                    AuditFinding.issue_id, AuditFinding.severity
                )
            )
        )
        rows = session.execute(
            select(AuditIssue, func.min(AuditFinding.message_at), func.max(AuditFinding.message_at))
            .outerjoin(AuditFinding, AuditFinding.issue_id == AuditIssue.id)
            .group_by(AuditIssue.id)
        ).all()
        issues = [
            {**columns(i), "counts": counts.get(i.id, {}), "first_seen": first_seen, "last_seen": last_seen}
            for i, first_seen, last_seen in rows
        ]
    # Why: the page sends an empty status when every box is unticked, which means every status.
    status = [value for value in status if value]
    # Why: an issue nobody has seen for two weeks may be fixed; the page says so and lets an admin close it.
    latest = max((i["last_seen"] for i in issues if i["last_seen"]), default=None)
    for i in issues:
        i["quiet"] = bool(
            i["last_seen"] and i["status"] in ("watched", "accepted") and i["last_seen"] < latest - timedelta(days=14)
        )
    by_status = Counter(i["status"] for i in issues)
    facet = {"key": "status", "title": "Statut", "terms": terms("status", by_status, status, {})}
    problems = sorted((i["id"], i["code"], i["title"], i["theme"]) for i in issues)
    issues = [i for i in issues if not status or i["status"] in status]
    # Why: like a medal table, the issue with the most CRITIQUE findings comes first, GRAVE breaks ties, and so on.
    issues.sort(key=lambda issue: ([-issue["counts"].get(severity, 0) for severity in SEVERITIES], issue["id"]))
    by_theme = {}
    for i in issues:
        by_theme.setdefault(i["theme"], []).append(i)
    themes = [
        {
            "name": name,
            "issues": members,
            "counts": {severity: sum(i["counts"].get(severity, 0) for i in members) for severity in SEVERITIES},
            "open": any(i["code"] == issue for i in members),
        }
        for name, members in by_theme.items()
    ]
    themes.sort(key=lambda theme: ([-theme["counts"][severity] for severity in SEVERITIES], theme["name"]))
    return page(
        request,
        user_email,
        {
            "view": "issues",
            "issues": issues,
            "themes": themes,
            "theme_names": sorted({name for _, _, _, name in problems if name}),
            "opened": issue,
            "facets": [facet],
            "problems": [(code, title) for _, code, title, _ in problems],
            "filtered": request.url.path + "?" + request.url.query != DEFAULT_ISSUES,
        },
    )


@router.post("/api/audit/issues/{code}/status", dependencies=[Depends(same_origin)])
def decide_issue(
    code: str,
    status: Literal["to_triage", "watched", "resolved", "ignored"] = Body(embed=True),
    user_email: str = Depends(get_current_user),
):
    audit_triage.decide(code, status, user_email)
    return {"code": code, "status": status}


@router.post("/api/audit/issues/{code}/title", dependencies=[Depends(same_origin)])
def rename_issue(
    code: str,
    title: str = Body(embed=True, min_length=1, max_length=200),
    user_email: str = Depends(get_current_user),
):
    audit_triage.rename(code, title)
    return {"code": code, "title": title}


@router.post("/api/audit/issues/{code}/theme", dependencies=[Depends(same_origin)])
def file_issue(code: str, theme: str = Body(embed=True, max_length=80), user_email: str = Depends(get_current_user)):
    audit_triage.file_under(code, theme)
    return {"code": code, "theme": theme}


@router.post("/api/audit/issues/{code}/merge", dependencies=[Depends(same_origin)])
def merge_issue(code: str, into: str = Body(embed=True), user_email: str = Depends(get_current_user)):
    audit_triage.merge(code, into, user_email)
    return {"code": into}


@router.post("/api/audit/findings/{finding_id}/issue", dependencies=[Depends(same_origin)])
def regroup_finding(
    finding_id: int,
    issue: str = Body(""),
    title: str = Body("", max_length=200),
    user_email: str = Depends(get_current_user),
):
    return {"id": finding_id, "issue": audit_triage.regroup(finding_id, user_email, issue, title)}


@router.get("/audit/runs")
def runs_page(request: Request, user_email: str = Depends(get_current_user)):
    with get_db() as session:
        counts = severity_counts(
            session.execute(
                select(AuditFinding.run_id, AuditFinding.severity, func.count()).group_by(
                    AuditFinding.run_id, AuditFinding.severity
                )
            )
        )
        runs = [
            {**columns(r), "conversations": r.stats.get("conversations"), "counts": counts.get(r.id, {})}
            for r in session.scalars(select(AuditRun).order_by(AuditRun.id.desc()))
        ]
    return page(request, user_email, {"view": "runs", "runs": runs})


@router.get("/audit/criteria")
def criteria_page(request: Request, user_email: str = Depends(get_current_user)):
    with get_db() as session:
        counts = dict(
            session.execute(select(AuditFinding.criterion, func.count()).group_by(AuditFinding.criterion)).all()
        )
        criteria = [
            {**columns(c), "findings": counts.get(c.code, 0)}
            for c in session.scalars(select(AuditCriterion).order_by(AuditCriterion.code))
        ]
    # Why: what waits for an admin comes first; the grid in use follows, then what was retired.
    order = {"proposed": 0, "active": 1, "retired": 2}
    criteria.sort(key=lambda c: (order[c["status"]], c["code"][0], int(c["code"][1:])))
    return page(request, user_email, {"view": "criteria", "criteria": criteria})


@router.post("/api/audit/criteria/{code}/status", dependencies=[Depends(same_origin)])
def decide_criterion(
    code: str,
    status: Literal["active", "retired"] = Body(embed=True),
    user_email: str = Depends(get_current_user),
):
    audit_triage.set_criterion(code, status)
    return {"code": code, "status": status}


@router.get("/api/audit/issues/{code}/ticket")
def draft_ticket(code: str, user_email: str = Depends(get_current_user)):
    return audit_ticket.draft(code)


@router.post("/api/audit/issues/{code}/ticket", dependencies=[Depends(same_origin)])
def create_ticket(
    code: str,
    title: str = Body(min_length=1, max_length=200),
    body: str = Body(min_length=1, max_length=20000),
    kind: Literal["Bug", "Sécurité", "Technique"] = Body(),
    user_email: str = Depends(get_current_user),
):
    return audit_ticket.accept(code, title, body, kind, user_email)


@router.get("/api/audit/conversations/{conversation_id}/notice")
def draft_notice(conversation_id: str, user_email: str = Depends(get_current_user)):
    return audit_notify.notice(conversation_id)


@router.post("/api/audit/conversations/{conversation_id}/notice", dependencies=[Depends(same_origin)])
def send_notice(
    conversation_id: str,
    kind: Literal["dm", "thread", "stamp"] = Body(),
    text: str = Body(min_length=1, max_length=6000),
    corrections: dict[int, Annotated[str, StringConstraints(min_length=1, max_length=2000)]] = Body(),
    user_email: str = Depends(get_current_user),
):
    return audit_notify.send(conversation_id, kind, text, corrections, user_email)


def page(request: Request, user_email: str, context: dict):
    return templates.TemplateResponse(
        request,
        "audit.html",
        {
            **context,
            "section": "audit",
            "default_view": DEFAULT_VIEW,
            "severities": SEVERITIES,
            "statuses": STATUSES,
            "verifications": VERIFICATIONS,
            **get_sidebar_data(user_email, request),
        },
    )
