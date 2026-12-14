"""Triage of the audit: what an admin decides on an issue, and which issue a finding belongs to."""

from fastapi import HTTPException
from sqlalchemy import select, update

from web.audit import next_code
from web.db import get_db
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditIssue


def issue_named(session, code: str) -> AuditIssue:
    issue = session.scalar(select(AuditIssue).where(AuditIssue.code == code))
    if issue is None:
        raise HTTPException(status_code=404, detail="problème introuvable")
    return issue


def without_ticket(issue: AuditIssue) -> AuditIssue:
    """The issue, if it has no ticket: whatever its status, an issue with one keeps the findings the ticket describes."""
    if issue.notion_page_id is not None:
        raise HTTPException(status_code=409, detail="ce problème a un ticket : ses incidents y restent")
    return issue


def decide(code: str, status: str, admin: str) -> None:
    """The issue decides for its findings: they all take its status."""
    with get_db() as session:
        issue = issue_named(session, code)
        issue.status, issue.decided_by, issue.decided_at = status, admin, utcnow()
        session.execute(update(AuditFinding).where(AuditFinding.issue_id == issue.id).values(status=status))


def rename(code: str, title: str) -> None:
    with get_db() as session:
        issue_named(session, code).title = title


def file_under(code: str, theme: str) -> None:
    with get_db() as session:
        issue_named(session, code).theme = theme


def merge(code: str, into: str, admin: str) -> None:
    """The findings of one issue join another, and the emptied issue goes away."""
    if code == into:
        raise HTTPException(status_code=409, detail="un problème ne fusionne pas avec lui-même")
    with get_db() as session:
        source, target = without_ticket(issue_named(session, code)), issue_named(session, into)
        session.execute(
            update(AuditFinding)
            .where(AuditFinding.issue_id == source.id)
            .values(issue_id=target.id, status=target.status, grouped_by=admin)
        )
        session.delete(source)


def regroup(finding_id: int, admin: str, code: str = "", title: str = "") -> str | None:
    """Puts a finding in the issue `code`, in a new issue called `title`, or in none; returns the issue's code."""
    with get_db() as session:
        finding = session.get(AuditFinding, finding_id)
        if finding is None:
            raise HTTPException(status_code=404, detail="incident introuvable")
        left = finding.issue_id and without_ticket(session.get(AuditIssue, finding.issue_id))
        issue = None
        if title:
            issue = AuditIssue(
                code=f"S{next_code(session.scalars(select(AuditIssue.code)))}",
                title=title,
                action=finding.action,
                criteria=[finding.criterion],
                signature="",
                status="to_triage",
            )
            session.add(issue)
            session.flush()
        elif code:
            issue = issue_named(session, code)
        finding.issue_id = issue.id if issue else None
        # Why: a finding has no status of its own inside an issue, and starts over when it leaves one.
        finding.status = issue.status if issue else "to_triage"
        finding.grouped_by = admin
        # Why: like a merged one, an issue that no finding is left in goes away.
        if left and session.scalar(select(AuditFinding.id).where(AuditFinding.issue_id == left.id).limit(1)) is None:
            session.delete(left)
        return issue.code if issue else None


def set_criterion(code: str, status: str) -> None:
    """An admin activates a proposed criterion, refuses it, or retires one the audit no longer needs."""
    with get_db() as session:
        criterion = session.get(AuditCriterion, code)
        if criterion is None:
            raise HTTPException(status_code=404, detail="critère introuvable")
        criterion.status = status
