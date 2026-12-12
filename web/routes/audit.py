"""Audit screen, admins only: the findings of the conversation audit, their issues and the runs that produced them."""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import Text, case, cast, func, select

from web.config import ADMIN_USERS
from web.db import get_db
from web.deps import get_current_user, templates
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditRun, Conversation

from .html import get_sidebar_data

router = APIRouter()

SEVERITIES = ("CRITIQUE", "GRAVE", "MOYEN", "MINEUR")
STATUSES = {"to_triage": "à trier", "watched": "suivi", "accepted": "accepté", "ignored": "écarté"}
VERIFICATIONS = {"confirmed": "confirmé", "partial": "partiel", "unverified": "non vérifié"}
# Why: MOYEN and MINEUR findings are noisy one by one and old ones are history; the page opens on what needs a look.
DEFAULT_VIEW = "/audit/findings?severity=CRITIQUE&severity=GRAVE&days=30"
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


def admin_only(user_email: str) -> None:
    """Why: 404 and not 403, the page describes colleagues' errors and its existence is not everyone's business."""
    if user_email not in ADMIN_USERS:
        raise HTTPException(status_code=404)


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
    admin_only(user_email)
    if not request.query_params:
        return RedirectResponse(DEFAULT_VIEW)
    chosen = {key: request.query_params.getlist(key) for key in FACETS}
    conditions = matching(chosen, days, correction)
    rank = case({name: position for position, name in enumerate(SEVERITIES)}, value=AuditFinding.severity)
    with get_db() as session:
        definitions = dict(session.execute(select(AuditCriterion.code, AuditCriterion.definition)).all())
        rows = session.execute(
            joined(select(AuditFinding, AuditIssue.code, AuditIssue.title, Conversation.title))
            .outerjoin(Conversation, Conversation.id == AuditFinding.conversation_id)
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
                {**columns(f), "issue": code, "issue_title": issue_title, "title": title}
                for f, code, issue_title, title in rows
            ],
            "facets": facets,
            "definitions": definitions,
        }
    return page(request, user_email, context)


@router.get("/audit")
def issues_page(request: Request, issue: str = "", user_email: str = Depends(get_current_user)):
    admin_only(user_email)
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
    # Why: like a medal table, the issue with the most CRITIQUE findings comes first, GRAVE breaks ties, and so on.
    issues.sort(key=lambda issue: ([-issue["counts"].get(severity, 0) for severity in SEVERITIES], issue["id"]))
    return page(request, user_email, {"view": "issues", "issues": issues, "opened": issue})


@router.get("/audit/runs")
def runs_page(request: Request, user_email: str = Depends(get_current_user)):
    admin_only(user_email)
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
