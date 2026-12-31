"""What the audit says of a message, for whoever reads it again: was it audited, and is what it says known to be wrong."""

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select

from web.db import get_db
from web.models import AuditCriterion, AuditFinding, AuditRun, Message

# The findings that say something of the answer or the report they are on, apart from the place they name.
MARKING = (
    # Why: a finding on personal data is told on the audit page only, never repeated elsewhere.
    AuditFinding.criterion.in_(
        select(AuditCriterion.code).where(AuditCriterion.about_content, ~AuditCriterion.personal_data)
    ),
    AuditFinding.status != "ignored",
)


@dataclass(frozen=True)
class Mark:
    """`level` is `invalidated` (a checked finding), `flagged` (an unchecked one) or None; corrections come with the first."""

    audited: bool
    level: str | None = None
    corrections: tuple[str, ...] = ()


def marks(message_ids: Iterable[int]) -> dict[int, Mark]:
    """The mark of each message asked for; a finding an admin ignored marks nothing."""
    wanted = set(message_ids)
    with get_db() as session:
        windows = session.execute(
            select(AuditRun.after_message_id, AuditRun.last_message_id, AuditRun.stats).where(
                AuditRun.kind == "daily", AuditRun.status == "closed", AuditRun.audited
            )
        ).all()
        conversation_of = dict(
            session.execute(select(Message.id, Message.conversation_id).where(Message.id.in_(wanted))).all()
        )
        findings = session.execute(
            select(
                AuditFinding.message_id,
                AuditFinding.verification,
                AuditFinding.told_correction,
                AuditFinding.correction,
            )
            .where(AuditFinding.message_id.in_(wanted), *MARKING)
            .order_by(AuditFinding.id)
        ).all()
    found = {}
    for message_id, verification, told, correction in findings:
        checked, corrections = found.get(message_id, (False, ()))
        # Why: an unchecked finding is noisy; it warns, but only a checked one carries a correction worth repeating.
        if verification != "unverified":
            checked, corrections = True, (*corrections, *filter(None, [told or correction]))
        found[message_id] = (checked, corrections)
    return {
        message_id: Mark(
            audited=any(
                after < message_id <= last
                and conversation_of.get(message_id) not in stats.get("unaudited_conversations", [])
                for after, last, stats in windows
            ),
            level=None if message_id not in found else "invalidated" if found[message_id][0] else "flagged",
            corrections=found.get(message_id, (False, ()))[1],
        )
        for message_id in wanted
    }
