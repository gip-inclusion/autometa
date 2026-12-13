"""Accepting an issue of the audit: one ticket in the Backlog for the whole issue, never one per finding."""

from collections import Counter

import httpx
from fastapi import HTTPException
from sqlalchemy import select, update

from lib import backlog, backlog_creation
from web import audit, audit_notify, audit_triage, config
from web.db import get_db
from web.models import AuditCriterion, AuditFinding, AuditIssue

# Why: a ticket lists what justifies it, not everything; the page holds the rest.
LISTED = 20


def draft(code: str) -> dict:
    """The ticket an issue would become, for an admin to read and reword before it is created."""
    with get_db() as session:
        issue = audit_triage.issue_named(session, code)
        findings = session.scalars(
            select(AuditFinding).where(AuditFinding.issue_id == issue.id).order_by(AuditFinding.message_at.desc())
        ).all()
        definitions = dict(session.execute(select(AuditCriterion.code, AuditCriterion.definition)).all())
        personal = audit_notify.personal_data(session)
        counts = Counter(f.severity for f in findings)
        ranked = sorted(findings, key=lambda f: audit.SEVERITIES.index(f.severity))
        dates = sorted(f.message_at for f in findings if f.message_at)
        lines = [
            f"Problème {issue.code} relevé par l'audit des conversations : {config.PROD_URL}/audit?issue={issue.code}",
            "",
            f"{len(findings)} incidents ("
            + ", ".join(f"{counts[s]} {s}" for s in audit.SEVERITIES if counts[s])
            + ")"
            + (f", du {dates[0]:%d/%m/%Y} au {dates[-1]:%d/%m/%Y}." if dates else "."),
            "",
            "## Mécanisme et plan",
            "",
            issue.action,
            "",
            "## Incidents",
            "",
            *(
                # Why: the description of a personal-data finding tends to quote the data; the ticket names its kind only,
                # by the head of the criterion's definition, which would otherwise be repeated in full on every line.
                f"- {f.severity} {f.criterion} : "
                f"{definitions.get(f.criterion, f.criterion).split(' : ')[0][:120] if f.criterion in personal else f.description[:300]}"
                f" ({config.PROD_URL}/c/{f.conversation_id})"
                for f in ranked[:LISTED]
            ),
        ]
        lines += ["", f"Les {len(findings)} incidents sont sur la page d'audit."] if len(findings) > LISTED else []
        lines += ["", "## Critère de fin", "", issue.signature] if issue.signature else []
        return {"title": f"[Audit] {issue.title}", "body": "\n".join(lines), "types": ["Bug", "Sécurité", "Technique"]}


def accept(code: str, title: str, body: str, kind: str, admin: str) -> dict:
    """Creates the issue's ticket, then marks the issue and its findings accepted."""
    # Why: only production writes to the team's Backlog; elsewhere a click must not create a ticket.
    if not config.ENV.audits_conversations:
        raise HTTPException(status_code=409, detail="hors production : aucun ticket n'est créé")
    with get_db() as session:
        audit_triage.issue_named(session, code)
        # Why: claimed before Notion is called, so a second accept, now or after a status change, finds the issue taken.
        claimed = session.scalar(
            update(AuditIssue)
            .where(AuditIssue.code == code, AuditIssue.notion_page_id.is_(None))
            .values(notion_page_id="")
            .returning(AuditIssue.id)
        )
    if claimed is None:
        raise HTTPException(status_code=409, detail="ce problème a déjà son ticket")
    page_id = None
    try:
        teams = {backlog.title(team): team["id"] for team in backlog.active_teams(backlog.backlog_schema()["teams"])}
        team = teams[config.AUDIT_TICKET_TEAM]
        page_id, url = backlog_creation.create_ticket(
            backlog_creation.Ticket(
                title=title,
                body=body,
                teams=[team],
                status=config.AUDIT_TICKET_STATUS,
                types=[kind],
                names={team: config.AUDIT_TICKET_TEAM},
            )
        )
    except (ValueError, KeyError) as error:
        raise HTTPException(status_code=409, detail=f"ticket refusé : {error}") from error
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Notion n'a pas répondu : aucun ticket n'est créé") from error
    finally:
        with get_db() as session:
            session.execute(update(AuditIssue).where(AuditIssue.code == code).values(notion_page_id=page_id))
    audit_triage.decide(code, "accepted", admin)
    return {"code": code, "url": url}
