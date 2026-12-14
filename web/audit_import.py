"""One-off import of the audit runs kept as JSON files by the local tool into the audit tables."""

import argparse
import json
import logging
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select, update

from web.audit import GRID, VERIFICATION, Criterion, Finding, Issue, Run, read_json
from web.db import get_db
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditRun, Conversation

logger = logging.getLogger(__name__)

CRITERION_STATUS = {"proposé": "proposed", "actif": "active", "retiré": "retired"}
# Why: a delivered fix is watched for a return, a resolved issue is settled; a regression asks again.
ISSUE_STATUS = {"ouvert": "to_triage", "régression": "to_triage", "livré": "watched", "résolu": "resolved"}


def moment(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def flagged(session, entries: list[dict], flag: str) -> set[str]:
    """The criteria that carry the flag in a file or already in the table: an import never takes a flag off."""
    stored = session.scalars(select(AuditCriterion.code).where(getattr(AuditCriterion, flag)))
    return {c["code"] for c in entries if c.get(flag)} | set(stored)


def import_criteria(session, folder: Path) -> int:
    """The versioned grid shipped with the application, then the folder's criteria that amend it."""
    entries = json.loads(GRID.read_text()) + read_json(folder / "criteria.json", [])
    personal, about = flagged(session, entries, "personal_data"), flagged(session, entries, "about_content")
    criteria = {c["code"]: c for c in entries}
    for criterion in map(Criterion.model_validate, criteria.values()):
        session.merge(
            AuditCriterion(
                code=criterion.code,
                family=criterion.family,
                definition=criterion.definition,
                detection=criterion.detection,
                message_types=criterion.on,
                pattern=criterion.pattern,
                status=CRITERION_STATUS[criterion.status],
                personal_data=criterion.code in personal,
                about_content=criterion.code in about,
                added_at=criterion.added_at,
                added_by=criterion.added_by,
            )
        )
    return len(criteria)


def import_issues(session, folder: Path) -> int:
    known = set(session.scalars(select(AuditIssue.code)))
    themes = read_json(folder / "themes.json", {})
    issues = [i for i in map(Issue.model_validate, read_json(folder / "issues.json", [])) if i.code not in known]
    session.add_all(
        AuditIssue(
            code=issue.code,
            title=issue.title,
            theme=themes.get(issue.code, ""),
            action=issue.action,
            criteria=issue.criteria,
            signature=issue.signature,
            status="accepted" if issue.notion_page_id else ISSUE_STATUS[issue.status],
            notion_page_id=issue.notion_page_id,
            created_at=moment(issue.created_at) or func.now(),
        )
        for issue in issues
    )
    return len(issues)


def import_folder(folder: Path, unaudited: set[int] = frozenset()) -> dict[str, int]:
    """Runs not yet in the tables, with their findings; an open run comes in closed but unaudited, an abandoned one stays out."""
    with get_db() as session:
        counts = {"criteria": import_criteria(session, folder), "issues": import_issues(session, folder)}
        session.flush()
        issues = {
            code: (issue_id, status)
            for code, issue_id, status in session.execute(select(AuditIssue.code, AuditIssue.id, AuditIssue.status))
        }
        known = set(session.scalars(select(AuditRun.id)))
        runs = [Run.model_validate_json(path.read_text()) for path in folder.glob("runs/*/run.json")]
        runs = [run for run in runs if run.id not in known and run.status != "abandonné"]
        findings = 0
        for run in runs:
            session.add(
                AuditRun(
                    id=run.id,
                    kind=run.kind,
                    status="closed",
                    audited=run.status == "clos" and run.id not in unaudited,
                    after_message_id=run.after_message_id,
                    last_message_id=run.last_message_id,
                    stats=run.stats,
                    summary=run.summary,
                    started_at=moment(run.started_at),
                    finished_at=moment(run.finished_at),
                )
            )
            # Why: no ORM relationship orders the inserts; the run must exist before its findings.
            session.flush()
            run_folder = folder / "runs" / str(run.id)
            authors = read_json(run_folder / "authors.json", {})
            for finding in map(Finding.model_validate, read_json(run_folder / "findings.json", [])):
                findings += 1
                issue_id, status = issues.get(finding.issue, (None, "to_triage"))
                session.add(
                    AuditFinding(
                        run_id=run.id,
                        conversation_id=finding.conversation_id,
                        message_id=finding.message_id,
                        message_at=moment(finding.timestamp),
                        author_email=authors.get(finding.conversation_id),
                        criterion=finding.criterion,
                        cause=finding.cause,
                        severity=finding.severity,
                        verification=VERIFICATION[finding.verification],
                        description=finding.description,
                        evidence=finding.evidence,
                        action=finding.action,
                        correction=finding.correction,
                        origin=finding.origin,
                        status=status,
                        issue_id=issue_id,
                    )
                )
        session.flush()
        # Why: the oldest runs kept no list of authors; where the conversation is in this database, it names its own.
        session.execute(
            update(AuditFinding)
            .where(AuditFinding.author_email.is_(None), AuditFinding.conversation_id == Conversation.id)
            .values(author_email=Conversation.user_id)
        )
        # Why: the imported runs keep their numbers; the sequence must start after them.
        session.execute(select(func.setval(func.pg_get_serial_sequence("audit_runs", "id"), func.max(AuditRun.id))))
        return {**counts, "runs": len(runs), "findings": findings}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="le dossier data/audit de l'outil local")
    parser.add_argument("--unaudited", type=int, nargs="*", default=[], help="runs clos sans audit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logger.info("importé : %s", import_folder(args.folder, set(args.unaudited)))


if __name__ == "__main__":
    main()
