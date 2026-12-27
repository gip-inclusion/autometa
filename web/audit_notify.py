"""Telling the author of a conversation what the audit found wrong in it: a Slack message, and a mark in the conversation."""

from collections import defaultdict
from collections.abc import Iterable

import httpx
from fastapi import HTTPException
from sqlalchemy import func, select, update

from lib import slack
from web import audit, config
from web.db import get_db
from web.models import AuditCriterion, AuditFinding, AuditFindingReport, AuditSend, Conversation, Report


def personal_data(session) -> set[str]:
    """The criteria whose findings point at personal data: never told, never quoted outside the admin page."""
    return set(session.scalars(select(AuditCriterion.code).where(AuditCriterion.personal_data)))


def correctable(finding, personal: set[str]) -> bool:
    """A finding worth telling its author: checked by a second model, with the right answer, about content not people."""
    # Why: an apology that carries an unchecked correction risks being wrong in turn; a finding about personal data
    # would point at the data.
    return (
        finding.verification in ("confirmed", "partial")
        and bool(finding.correction)
        and finding.criterion not in personal
        and finding.status != "ignored"
    )


def untold(session, conversation_id: str) -> list[AuditFinding]:
    """The findings of a conversation its author has not been told yet, in the order of its messages."""
    rows = session.scalars(
        select(AuditFinding)
        .where(AuditFinding.conversation_id == conversation_id, AuditFinding.send_id.is_(None))
        .order_by(AuditFinding.message_id, AuditFinding.id)
    )
    personal = personal_data(session)
    return [finding for finding in rows if correctable(finding, personal)]


def reports_of(session, finding_ids: Iterable[int]) -> dict[int, list]:
    """The reports each finding is in: (id, title, last version read)."""
    found = defaultdict(list)
    rows = session.execute(
        select(
            AuditFindingReport.finding_id,
            Report.id,
            Report.title,
            func.max(AuditFindingReport.report_version).label("version"),
        )
        .join(Report, Report.id == AuditFindingReport.report_id)
        .where(AuditFindingReport.finding_id.in_(list(finding_ids)))
        .group_by(AuditFindingReport.finding_id, Report.id)
        .order_by(Report.id)
    )
    for row in rows:
        found[row.finding_id].append(row)
    return found


def wording(conversation_id: str, title: str, findings: list[AuditFinding], reports: dict[int, list]) -> str:
    """Autometa says in the third person what it got wrong and what is right; never « je »."""
    lines = [f"Autometa s'est trompé dans la conversation « {title} » : {config.PROD_URL}/c/{conversation_id}", ""]
    for finding in findings:
        lines += [f"• {finding.description}", f"  Ce qui est juste : {finding.correction}"]
        lines += [f"  Dans le rapport : {config.PROD_URL}/rapports/{report.id}" for report in reports[finding.id]]
        lines += [""]
    return "\n".join([*lines, f"Pour en discuter : {config.AUDIT_DISCUSSION_CHANNEL}."])


def destination(conversation, author: str | None) -> tuple[str, str | None]:
    """Where the notice goes: the Slack thread the answer was read in, a message to its author, or the mark alone."""
    # Why: only production writes to real people; elsewhere a click must not reach anyone.
    if not (config.ENV.audits_conversations and config.SLACK_BOT_TOKEN):
        return "stamp", None
    if conversation is not None and conversation.slack_thread_ts:
        return "thread", conversation.slack_channel
    try:
        user = slack.lookup_user(config.SLACK_BOT_TOKEN, author) if author else None
    # Why: an author Slack cannot look up now is not an author Slack does not know; the mark alone would be wrong.
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(
            status_code=502, detail="Slack ne répond pas : rien n'est parti, réessayer plus tard"
        ) from error
    return ("dm", user) if user else ("stamp", None)


def notice(conversation_id: str) -> dict:
    """What would be sent for a conversation, for an admin to read and reword before sending."""
    with get_db() as session:
        findings = untold(session, conversation_id)
        if not findings:
            raise HTTPException(
                status_code=409, detail="rien à dire : auteur déjà prévenu, ou aucun incident à corriger"
            )
        conversation = session.get(Conversation, conversation_id)
        author = conversation.user_id if conversation else findings[0].author_email
        kind, _ = destination(conversation, author)
        title = (conversation.title if conversation else None) or conversation_id
        reports = reports_of(session, [f.id for f in findings])
        return {
            "kind": kind,
            "recipient": author,
            "findings": [
                {
                    "id": f.id,
                    "description": f.description,
                    "correction": f.correction,
                    "reports": [report.id for report in reports[f.id]],
                }
                for f in findings
            ],
            "text": wording(conversation_id, title, findings, reports),
        }


def send(conversation_id: str, seen: str, text: str, corrections: dict[int, str], admin: str) -> dict:
    """Takes the findings the admin read once, then tells the author; a refusal from Slack gives them back untold."""
    with get_db() as session:
        findings = untold(session, conversation_id)
        if not findings:
            raise HTTPException(
                status_code=409, detail="rien à dire : auteur déjà prévenu, ou aucun incident à corriger"
            )
        conversation = session.get(Conversation, conversation_id)
        author = conversation.user_id if conversation else findings[0].author_email
        kind, channel = destination(conversation, author)
        if kind != seen or set(corrections) != {f.id for f in findings}:
            raise HTTPException(
                status_code=409, detail="les incidents ou le destinataire ont changé : relire le message"
            )
        thread = conversation.slack_thread_ts if kind == "thread" else None
        sent = AuditSend(
            conversation_id=conversation_id,
            kind=kind,
            recipient_email=author,
            text=text,
            slack_channel=channel,
            status="pending",
            sent_by=admin,
        )
        session.add(sent)
        session.flush()
        send_id = sent.id
        claimed = session.scalars(
            update(AuditFinding)
            .where(AuditFinding.id.in_([f.id for f in findings]), AuditFinding.send_id.is_(None))
            .values(send_id=send_id)
            .returning(AuditFinding.id)
        ).all()
        if len(claimed) != len(findings):
            raise HTTPException(status_code=409, detail="un autre envoi vient de prévenir l'auteur")
        for finding in findings:
            finding.told_correction = corrections[finding.id]
    ts = None
    if kind != "stamp":
        try:
            ts = slack.post_message(config.SLACK_BOT_TOKEN, channel, audit.slack_escape(text), thread_ts=thread)
        # Why: a gateway in front of Slack may answer an HTML page, which does not parse as JSON.
        except httpx.HTTPError, ValueError:
            ts = None
    failed = kind != "stamp" and not ts
    with get_db() as session:
        sent = session.get(AuditSend, send_id)
        sent.status, sent.slack_ts = ("failed", None) if failed else ("sent", ts)
        if failed:
            session.execute(update(AuditFinding).where(AuditFinding.send_id == send_id).values(send_id=None))
    if failed:
        raise HTTPException(status_code=502, detail="Slack a refusé le message : rien n'est parti, rien n'est marqué")
    return {"kind": kind, "recipient": author, "findings": len(findings)}


def notes(conversation_id: str) -> dict[int, list[str]]:
    """The corrections an admin approved, by message: those its author has been told, unless ignored since."""
    with get_db() as session:
        rows = session.execute(
            select(AuditFinding.message_id, AuditFinding.told_correction)
            .join(AuditSend, AuditSend.id == AuditFinding.send_id)
            .where(
                AuditFinding.conversation_id == conversation_id,
                AuditSend.status == "sent",
                AuditFinding.status != "ignored",
            )
            .order_by(AuditFinding.message_id, AuditFinding.id)
        ).all()
    found = {}
    for message_id, correction in rows:
        found.setdefault(message_id, []).append(correction)
    return found
