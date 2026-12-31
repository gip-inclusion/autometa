"""The nightly audit of reports: each version shown is read once, figure by figure, against its source conversation."""

import collections
import json
import logging
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from lib import prompts
from web import alerts, audit, audit_run, config, engine_limits
from web.audit_run import Policy
from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import (
    AuditCriterion,
    AuditFinding,
    AuditFindingReport,
    AuditObservation,
    AuditReportRead,
    AuditRun,
    Conversation,
    Message,
    Report,
)

# Why: a figure is checked against the output it comes from, which the other audits cut much shorter.
CONVERSATION_SQL = (
    "select id, conversation_id, type, timestamp, length(content) as len, left(content, 200000) as content "
    "from messages where conversation_id = {{conv}} and id > {{after}} and id <= {{last}} order by id limit 1000"
)

# Why: a page read or a search may quote the call; it counts where a command starts, up to its end, quotes included.
UPDATE_CALL = re.compile(
    r"""(?:^|[;&|(])[ \t]*(?:[\w=./$-]+[ \t]+)*?[\w./-]*python[\d.]*[ \t]+(?:-m[ \t]+)?[\w./-]*\bsave_report(?:\.py)?[ \t]"""
    r"""(?:"[^"]*"|'[^']*'|[^;&|\n"'])*?(?<=\s)(?:--report-id|-r)[ \t=]*["']?(\d+|\$)""",
    re.MULTILINE,
)

logger = logging.getLogger(__name__)


class ReportFinding(audit.Finding):
    """An error an auditor found in one or several reports of its batch, perhaps one the audit already knows."""

    report_ids: list[int] = Field(min_length=1)
    known: int | None = None
    number: SkipJsonSchema[int] = 0
    # Whether the finding it recognises was already confirmed; the verifier is not told.
    confirmed: SkipJsonSchema[bool] = Field(False, exclude=True)
    # Whether it only attaches that finding to the report, as it is stored.
    settled: SkipJsonSchema[bool] = False

    @property
    def key(self) -> str:
        # Why: one message writes a whole report; its errors share a message and often a criterion.
        return f"{super().key}:{self.number}"


class Untraced(BaseModel):
    """The figures of a report that no tool output gives or contradicts, quoted from the report."""

    report_id: int
    quotes: list[str]


class ReportOutput(BaseModel):
    """What an auditor answers: the reports it read whole, and what it found or could not trace in them."""

    read: list[int]
    findings: list[ReportFinding]
    untraced: list[Untraced]
    off_grid: list[audit.OffGrid] = []


@dataclass(frozen=True)
class Material:
    """What a night reads: the reports and the messages by id, and the conversations of each report."""

    reports: dict
    messages: dict[int, dict]
    # The conversations that wrote each report, its source first, then those they were forked from.
    written_in: dict[int, list[str]]
    forked_from: dict[int, list[str]]


def attempts_allowed(policy: Policy) -> int:
    return policy.attempts_per_batch * policy.nights_per_batch


def due(session, policy: Policy) -> list:
    """The reports whose shown version nobody has read yet, those that failed last, the newest first."""
    now = utcnow()
    attempts = func.coalesce(AuditReportRead.attempts, 0)
    return session.execute(
        select(Report.id, Report.source_conversation_id, attempts.label("attempts"))
        .outerjoin(
            AuditReportRead,
            and_(AuditReportRead.report_id == Report.id, AuditReportRead.report_version == Report.version),
        )
        .where(
            or_(Report.archived == 0, Report.archived.is_(None)),
            Report.updated_at > now - timedelta(days=policy.report_days),
            # Why: a report just saved is often rewritten in the same turn, whose messages are still being written.
            Report.updated_at < now - timedelta(minutes=policy.settle_minutes),
            exists().where(Message.conversation_id == Report.source_conversation_id),
            AuditReportRead.read_at.is_(None),
            attempts < attempts_allowed(policy),
        )
        # Why: reports that keep failing must not take the place of those nobody has tried.
        .order_by(attempts > 0, Report.updated_at.desc(), Report.id.desc())
        .limit(policy.reports_per_night)
    ).all()


def plan(rows: list, policy: Policy) -> list[dict]:
    """The night's batches of a few reports, those of one conversation side by side; those that failed go alone, last."""
    batches = []
    by_conversation = {}
    for row in rows:
        if not row.attempts:
            by_conversation.setdefault(row.source_conversation_id, []).append(row.id)
    filling = []
    size = policy.reports_per_batch
    for ids in by_conversation.values():
        for part in (ids[start : start + size] for start in range(0, len(ids), size)):
            if filling and len(filling) + len(part) > size:
                batches.append(filling)
                filling = []
            filling = filling + part
    batches += [filling] if filling else []
    # Why: a report that defeats the auditor must not take the others down with it night after night.
    batches += [[row.id] for row in rows if row.attempts]
    return [
        {"id": f"{k:02d}", "reports": ids, "status": "pending"}
        for k, ids in enumerate(batches[: policy.report_batches_per_night])
    ]


def close_killed(policy: Policy) -> None:
    """Closes a run a killed night left open; one still speaking belongs to another process."""
    with get_db() as session:
        run = session.scalar(
            select(AuditRun).where(AuditRun.kind == "reports", AuditRun.status == "running").with_for_update()
        )
        if run is None:
            return
        if run.heartbeat_at > utcnow() - timedelta(minutes=policy.silent_run_minutes):
            raise RuntimeError(f"audit run {run.id} is still running")
        run.status, run.error, run.finished_at = "closed", "interrompu", utcnow()
        run_id = run.id
    alerts.notify_alert_channel(
        f":warning: Audit des rapports : la nuit précédente n'a pas terminé le run {run_id}, "
        "ses rapports non lus sont repris."
    )


def open_run(policy: Policy) -> AuditRun | None:
    """A run over the reports due tonight, or None when there is none."""
    with get_db() as session:
        batches = plan(due(session, policy), policy)
        if not batches:
            return None
        last = session.scalar(select(func.max(Message.id)))
        run = AuditRun(
            kind="reports",
            status="running",
            # Why: a run of reports covers no window of messages; both ends say how far the conversations were read.
            after_message_id=last,
            last_message_id=last,
            batches=batches,
            stats={"policy": asdict(policy)},
            heartbeat_at=utcnow(),
        )
        session.add(run)
        session.flush()
        session.expunge(run)
        return run


def updates(call: str, report_id: str) -> bool:
    """Whether a tool call runs save_report to update this report, or one a shell variable names."""
    try:
        command = json.loads(call)["input"]["command"].replace("\\\n", " ")
    except json.JSONDecodeError, KeyError, TypeError, AttributeError:
        logger.debug("audit: a tool call holds no command")
        return False
    return bool({report_id, "$"} & set(UPDATE_CALL.findall(command)))


def updated_in(session, since: datetime, last: int) -> dict[int, list[str]]:
    """The conversations that updated a report between a date and a message, by report; a fork's copy does not count."""
    updated = func.regexp_matches(Message.content, r"Updated report (\d{1,9}) to version \d", "g")
    rows = session.execute(
        select(Message.conversation_id, Message.id, func.left(Message.content, 200), updated)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Message.type == "tool_result",
            Message.timestamp >= since,
            Message.id <= last,
            or_(Conversation.forked_from.is_(None), Message.timestamp >= Conversation.created_at),
            Message.content.like("%Updated report %"),
        )
        .order_by(Message.id)
    ).all()
    calls = collections.defaultdict(list)
    for conversation_id, id_, call in session.execute(
        select(Message.conversation_id, Message.id, Message.content)
        .where(
            Message.conversation_id.in_({row.conversation_id for row in rows}),
            Message.type == "tool_use",
            Message.content.like("%save_report%"),
        )
        .order_by(Message.id)
    ):
        calls[conversation_id].append((id_, call))
    found = collections.defaultdict(list)
    for conversation_id, id_, start, (report_id,) in rows:
        named = re.search(r'"tool_use_id": "([^"]+)"', start)
        # Why: an output written without the name of its call answers the last one of the skill before it.
        answered = [
            call
            for call_id, call in calls[conversation_id]
            if call_id < id_ and (not named or f'"id": "{named[1]}"' in call[:200])
        ]
        if answered and updates(answered[-1], report_id):
            found[int(report_id)].append(conversation_id)
    return found


def ancestors(session, conversation_ids: list[str]) -> list[str]:
    """The conversations these were forked from, and so on up."""
    seen, wave = [], conversation_ids
    while wave:
        parents = session.scalars(
            select(Conversation.forked_from).where(Conversation.id.in_(wave), Conversation.forked_from.is_not(None))
        )
        wave = [id_ for id_ in dict.fromkeys(parents) if id_ not in seen and id_ not in conversation_ids]
        seen += wave
    return seen


def write_material(run: AuditRun, work: Path) -> Material:
    """The reports, whole, and the conversations that wrote them with every tool output, under `work`."""
    reports = {id_: report for b in run.batches for id_ in b["reports"] if (report := store.get_report(id_))}
    with get_db() as session:
        since = min((report.created_at for report in reports.values()), default=utcnow())
        updated = updated_in(session, since, run.last_message_id)
        written_in = {
            id_: list(dict.fromkeys([report.source_conversation_id, *updated[id_]])) for id_, report in reports.items()
        }
        forked_from = {id_: ancestors(session, conversations) for id_, conversations in written_in.items()}
        convs = {
            c.id: {
                "id": c.id,
                "user_id": c.user_id,
                "title": audit.scrub(c.title or ""),
                "forked_from": c.forked_from,
                "created_at": c.created_at,
            }
            for c in session.scalars(
                select(Conversation).where(Conversation.id.in_({c for ids in written_in.values() for c in ids}))
            )
        }
    messages = [
        audit.without_cut_word(m)
        for conv_id in convs
        for m in audit.fetch_pages(CONVERSATION_SQL, 0, audit_run.database_rows, conv=conv_id, last=run.last_message_id)
    ]
    audit_run.lay_out(work, convs, messages, [], collections.defaultdict(list))
    (work / "rapports").mkdir()
    for report in reports.values():
        (work / "rapports" / f"{report.id}.md").write_text(audit.scrub(report.content or ""))
    return Material(reports, {m["id"]: m for m in messages}, written_in, forked_from)


def known_findings(reports: list, material: Material) -> dict[int, list[AuditFinding]]:
    """What the audit already knows of the conversations of each report and of those they were forked from."""
    places = {r.id: material.written_in[r.id] + material.forked_from[r.id] for r in reports}
    with get_db() as session:
        rows = session.scalars(
            select(AuditFinding)
            .where(AuditFinding.conversation_id.in_({c for ids in places.values() for c in ids}))
            .order_by(AuditFinding.message_id, AuditFinding.id)
        ).all()
        session.expunge_all()
    return {id_: [f for f in rows if f.conversation_id in conversations] for id_, conversations in places.items()}


def write_batch(
    batch: dict, reports: list, known: dict[int, list[AuditFinding]], material: Material, work: Path
) -> Path:
    """The file that names an auditor's reports, and what the audit already knows of their conversations."""
    lines = [f"# Lot {batch['id']} : {len(reports)} rapport(s)"]
    for report in reports:
        title = " ".join(audit.scrub(report.title).split())
        source, *others = material.written_in[report.id]
        lines += [
            f"\n## Rapport {report.id}",
            f"- titre : {title}",
            f"- texte : rapports/{report.id}.md",
            f"- conversation : tx/{source}.md",
            *(f"- mis à jour depuis : tx/{id_}.md" for id_ in others),
            "- incidents déjà relevés dans ces conversations :",
        ]
        for f in known[report.id]:
            # Why: the auditor has no transcript of the origin of a fork, so it is given no message to name there.
            forked = f.conversation_id in material.forked_from[report.id]
            place = "dans la conversation d'origine" if forked else f"message {f.message_id}"
            text = " ".join(audit.scrub(f.description).split())[:400]
            lines.append(f"  - {f.id} : {place}, {f.criterion} {f.severity}, {text}")
        lines += [] if known[report.id] else ["  - aucun"]
    folder = work / "lots" / batch["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rapports.md").write_text("\n".join(lines))
    return (folder / "rapports.md").relative_to(work)


def graver(finding: ReportFinding, stored: AuditFinding) -> bool:
    return audit.SEVERITIES.index(finding.severity) < audit.SEVERITIES.index(stored.severity)


def recognise(findings: list[ReportFinding], known: dict[int, list[AuditFinding]]) -> None:
    """Keeps the known finding a new one names only when it may be the same defect; one is recognised once."""
    taken = set()
    for finding in findings:
        same = next(
            (
                f
                for f in known[finding.report_ids[0]]
                if f.id == finding.known
                and f.criterion == finding.criterion
                and f.id not in taken
                and all(f in known[id_] for id_ in finding.report_ids)
            ),
            None,
        )
        finding.known = same.id if same else None
        finding.confirmed = bool(same) and same.verification != "unverified"
        finding.settled = finding.confirmed and not graver(finding, same)
        taken.add(finding.known)


def audited(batch: dict, reports: list, material: Material, work: Path, policy: Policy) -> ReportOutput:
    """What an auditor finds in the reports of one batch; an answer that points nowhere is no answer."""
    known = known_findings(reports, material)
    file = write_batch(batch, reports, known, material, work)
    instructions = prompts.prompt("audit_auditor_report", rules=prompts.text("audit_auditor"))
    output = audit_run.ask(
        f"{instructions}\n\nTon lot : `{file}`.", policy.auditor_model, ReportOutput, work, policy.auditor_minutes
    )
    with get_db() as session:
        criteria = set(session.scalars(select(AuditCriterion.code)))
    for number, finding in enumerate(output.findings):
        message = material.messages.get(finding.message_id, {})
        finding.number, finding.conversation_id = number, message.get("conversation_id")
        # Why: an error left out would show its report as clean; the reading is done again instead.
        if finding.criterion not in criteria or any(
            id_ not in known or finding.conversation_id not in material.written_in[id_] for id_ in finding.report_ids
        ):
            raise ValueError("a finding names no report, message or criterion of the batch")
    if any(untraced.report_id not in known for untraced in output.untraced):
        raise ValueError("a figure is quoted from no report of the batch")
    recognise(output.findings, known)
    return output


def verified(batch: dict, output: ReportOutput, work: Path, policy: Policy) -> tuple[list, list, list]:
    """The findings once the verifier has read the serious ones, apart from those confirmed as grave on an earlier night."""
    fresh = output.model_copy(update={"findings": [f for f in output.findings if not f.settled]})
    kept, refuted, unverified = audit_run.verified(batch, fresh, work, policy)
    # Why: a doubt on a second look must not erase an error already confirmed; nor does the auditor's word raise one.
    settled = [
        f.model_copy(update={"verification": "non vérifié", "settled": True})
        for f in output.findings
        if f.settled or (f.confirmed and f.key in refuted)
    ]
    return settled + kept, refuted, unverified


def unmarked(text: str) -> str:
    """A text on one line, without its links, its table bars and its marks of emphasis."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return " ".join(re.sub(r"[*`\\]|\b_|_\b", "", text.replace("|", " ")).split())


def compared(text: str) -> str:
    """An unmarked text as two are compared: whatever the case, the underscores and the kind of apostrophe."""
    return re.sub("[\u2018\u2019\u02bc]", "'", text.replace("_", "")).casefold()


def quoted_from(content: str, quotes: list[str]) -> list[str | None]:
    """The quotes of a report, once each; None for one the report does not hold, which still counts."""
    text = compared(unmarked(audit.scrub(content)))
    wanted = {compared(quote): quote for quote in map(unmarked, quotes)}
    return [
        audit.mask(quote) if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", text) else None
        for key, quote in wanted.items()
        if key
    ]


def still_there(session, reports: list) -> list:
    """The reports nobody deleted since the run started, kept from deletion until the session ends."""
    ids = select(Report.id).where(Report.id.in_([r.id for r in reports])).with_for_update(read=True, key_share=True)
    kept = set(session.scalars(ids))
    return [report for report in reports if report.id in kept]


def count_attempt(run: AuditRun, reports: list, by: int) -> list:
    """Counts a reading before it starts, so that one killed from outside counts too; returns the reports still there."""
    with get_db() as session:
        reports = still_there(session, reports)
        for report in reports:
            session.execute(
                insert(AuditReportRead)
                .values(report_id=report.id, report_version=report.version, run_id=run.id, attempts=by)
                .on_conflict_do_update(
                    index_elements=["report_id", "report_version"],
                    set_={"attempts": AuditReportRead.attempts + by, "run_id": run.id},
                )
            )
    return reports


def record(run: AuditRun, reports: list, output: ReportOutput, kept: list[ReportFinding], material: Material) -> dict:
    """Writes in one go what was found in the reports read and that they were read; returns the counts."""
    counts, joined = collections.Counter(), set()
    with get_db() as session:
        read = {r.id: r for r in still_there(session, reports) if r.id in output.read}
        issues = audit_run.issues_by_code(session)
        authors = dict(
            session.execute(
                select(Conversation.id, Conversation.user_id).where(
                    Conversation.id.in_({f.conversation_id for f in kept})
                )
            ).all()
        )
        for finding in map(audit.masked, kept):
            named = [read[id_] for id_ in dict.fromkeys(finding.report_ids) if id_ in read]
            if not named:
                continue
            stored = session.get(AuditFinding, finding.known) if finding.known else None
            unchecked = finding.verification == "non vérifié" and not finding.settled
            serious = finding.severity in audit.SERIOUS and stored and stored.severity not in audit.SERIOUS
            # Why: a serious error nobody could check cannot raise the lesser one it recognises, which would hide it.
            if stored and not (unchecked and serious):
                counts["raised"] += audit_run.raised(stored, finding)
                counts["known"] += 1
            else:
                author = authors.get(finding.conversation_id)
                said_at = audit.aware(material.messages[finding.message_id]["timestamp"])
                issue = issues.get(finding.issue)
                # Why: a report may be months old; an error older than the resolution is no regression.
                settled = issue is not None and audit_run.settled_by(issue, said_at)
                stored = audit_run.new_finding(run, finding, issue, author, said_at, settled=settled)
                session.add(stored)
                session.flush()
                joined |= {issue.id} if issue and not settled else set()
                counts["recorded"] += 1
            for report in named:
                session.merge(
                    AuditFindingReport(finding_id=stored.id, report_id=report.id, report_version=report.version)
                )
        audit_run.reopen(session, joined)
        session.add_all(AuditObservation(run_id=run.id, **audit.masked(o).model_dump()) for o in output.off_grid)
        for report in read.values():
            reading = session.get(AuditReportRead, (report.id, report.version))
            reading.read_at = utcnow()
            quotes = [quote for u in output.untraced if u.report_id == report.id for quote in u.quotes]
            reading.untraced = quoted_from(report.content or "", quotes)
    counts["read"] = len(read)
    return dict(counts)


def process(run: AuditRun, batch: dict, material: Material, work: Path, policy: Policy, limit: dict) -> None:
    """One batch from reading to record; the reports it could not read stay due."""
    left = [material.reports[id_] for id_ in batch["reports"] if id_ in material.reports]
    totals = collections.Counter()
    for _ in range(policy.attempts_per_batch):
        if not limit and (hold := engine_limits.background_hold()):
            logger.warning("audit: %s; batch %s of reports waits", hold, batch["id"])
            limit["reason"] = hold
        if limit:
            return
        left = count_attempt(run, left, 1)
        if not left:
            break
        try:
            output = audited(batch, left, material, work, policy)
            kept, refuted, unverified = verified(batch, output, work, policy)
            counts = record(run, left, output, kept, material)
        except audit_run.UsageLimit as error:
            # Why: a refusal of the subscription says nothing of the reports; it does not count as an attempt.
            logger.warning("audit: usage limit reached, resets at %s; batch %s of reports waits", error, batch["id"])
            count_attempt(run, left, -1)
            limit["reason"] = "limite d'usage de Claude atteinte"
            return
        except (subprocess.TimeoutExpired, OSError, ValueError, SQLAlchemyError) as error:
            logger.warning("audit: batch %s of reports failed: %s", batch["id"], type(error).__name__)
            audit_run.settle_batch(run.id, batch["id"], status="failed")
            continue
        totals.update(counts, refuted=len(refuted), unverified=len(unverified))
        left = [report for report in left if report.id not in output.read]
        audit_run.settle_batch(run.id, batch["id"], status="failed" if left else "done", **totals)
        if not left:
            return
    audit_run.settle_batch(run.id, batch["id"], status="failed" if left else "done")


def chains(batches: list[dict], material: Material) -> list[list[dict]]:
    """The batches grouped so that two that share a conversation, even through a third, are in the same chain."""
    found = []
    for batch in batches:
        places = {
            id_
            for report in batch["reports"]
            for id_ in material.written_in.get(report, []) + material.forked_from.get(report, [])
        }
        linked = [chain for chain in found if chain[1] & places]
        found = [chain for chain in found if chain not in linked]
        found.append(([b for chain in linked for b in chain[0]] + [batch], places.union(*(c[1] for c in linked))))
    return [chain for chain, _ in found]


def close(run: AuditRun, policy: Policy, limit: dict) -> AuditRun:
    """Closes the run whatever is left: a report not read is due again by itself."""
    with get_db() as session:
        stored = session.get(AuditRun, run.id)
        planned = [id_ for b in stored.batches for id_ in b["reports"]]
        given_up = session.scalar(
            select(func.count())
            .select_from(AuditReportRead)
            .join(
                Report, and_(Report.id == AuditReportRead.report_id, Report.version == AuditReportRead.report_version)
            )
            .where(
                AuditReportRead.report_id.in_(planned),
                AuditReportRead.read_at.is_(None),
                AuditReportRead.attempts >= attempts_allowed(policy),
            )
        )
        severities = dict(
            session.execute(
                select(AuditFinding.severity, func.count())
                .where(AuditFinding.run_id == run.id)
                .group_by(AuditFinding.severity)
            ).all()
        )
        totals = {key: sum(b.get(key, 0) for b in stored.batches) for key in ("read", "known", "refuted", "unverified")}
        failed = sum(len(b["reports"]) - b.get("read", 0) for b in stored.batches if b["status"] == "failed")
        stored.stats = {
            **stored.stats,
            **totals,
            "severities": severities,
            "reports": len(planned),
            "given_up": given_up,
            "failed": failed - given_up,
            **({"limited": limit["reason"]} if limit else {}),
        }
        stored.status, stored.finished_at = "closed", utcnow()
        session.flush()
        session.expunge(stored)
        return stored


def announce(run: AuditRun) -> None:
    """One message of counts in the alert channel, with the link to the page; no finding content, no report title."""
    stats = run.stats
    counts = ", ".join(f"{stats['severities'][s]} {s}" for s in audit.SEVERITIES if stats["severities"].get(s))
    lines = [
        f":clipboard: Audit des rapports, run {run.id} : {stats['read']} rapport(s) lu(s) sur {stats['reports']}, "
        f"{counts or 'aucun incident nouveau'}."
    ]
    lines += [f"{stats['known']} incident(s) déjà connu(s), rattaché(s)."] if stats["known"] else []
    lines += [f"{stats['unverified']} incidents graves non vérifiés."] if stats["unverified"] else []
    lines += [f":warning: {stats['limited']}, la suite reprend la nuit prochaine."] if stats.get("limited") else []
    lines += [f":warning: {stats['failed']} rapport(s) en échec, repris la nuit prochaine."] if stats["failed"] else []
    lines += [f":warning: {stats['given_up']} rapport(s) abandonné(s), non audité(s)."] if stats["given_up"] else []
    alerts.notify_alert_channel(" ".join(lines) + f" {config.PROD_URL}/audit/findings?run={run.id}")


def nightly(policy: Policy = Policy()) -> AuditRun | None:
    """Reads the reports due tonight, as many as the policy and the usage of Claude allow."""
    # Why: read from another database, the conversations would not be those of the reports known here.
    if policy.source != "database":
        return None
    close_killed(policy)
    if hold := engine_limits.background_hold():
        logger.warning("audit: %s; the reports wait", hold)
        return None
    run = open_run(policy)
    if run is None:
        logger.info("audit: no report to read")
        return None
    reading = replace(
        policy, auditor_minutes=policy.report_auditor_minutes, verifier_minutes=policy.report_verifier_minutes
    )
    limit = {}
    with audit_run.workspace(str(run.id)) as work:
        material = write_material(run, work)
        with ThreadPoolExecutor(policy.auditors_at_once) as pool:
            # Why: a batch is shown what the ones before found in its conversations, so as not to record it again.
            list(
                pool.map(
                    lambda chain: [process(run, b, material, work, reading, limit) for b in chain],
                    chains(run.batches, material),
                )
            )
    run = close(run, policy, limit)
    announce(run)
    return run
