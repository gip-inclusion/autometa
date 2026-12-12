"""What the audit says of a message, for whoever reads it again: was it audited, and is what it says known to be wrong."""

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select

from web.db import get_db
from web.models import AuditFinding, AuditRun

# Why: only these criteria say the content of an answer is wrong or unreliable; a finding about a secret, a slow
# query or a rule broken says nothing of whether a figure found in history can be trusted.
ABOUT_CONTENT = frozenset({
    "A1", "A2", "A4", "D16", "D18", "D19", "F25", "F26", "F27", "G29", "G30", "G31", "G32", "G34",
})  # fmt: skip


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
            select(AuditRun.after_message_id, AuditRun.last_message_id).where(
                AuditRun.kind == "daily", AuditRun.status == "closed", AuditRun.audited
            )
        ).all()
        findings = session.execute(
            select(AuditFinding.message_id, AuditFinding.verification, AuditFinding.correction)
            .where(
                AuditFinding.message_id.in_(wanted),
                AuditFinding.criterion.in_(ABOUT_CONTENT),
                AuditFinding.status != "ignored",
            )
            .order_by(AuditFinding.id)
        ).all()
    found = {}
    for message_id, verification, correction in findings:
        checked, corrections = found.get(message_id, (False, ()))
        # Why: an unchecked finding is noisy; it warns, but only a checked one carries a correction worth repeating.
        if verification != "unverified":
            checked, corrections = True, (*corrections, *([correction] if correction else []))
        found[message_id] = (checked, corrections)
    return {
        message_id: Mark(
            audited=any(after < message_id <= last for after, last in windows),
            level=None if message_id not in found else "invalidated" if found[message_id][0] else "flagged",
            corrections=found.get(message_id, (False, ()))[1],
        )
        for message_id in wanted
    }
