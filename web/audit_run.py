"""The nightly audit of conversations: the messages since the last run are read by models, and what holds is recorded."""

import collections
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import Row, func, select, text, update

from lib import prompts
from web import alerts, audit, config, engine_limits
from web.agents.cli import usage_limit_reset
from web.audit import VERIFICATION
from web.db import get_db
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditObservation, AuditRun

logger = logging.getLogger(__name__)

# The first message of the oldest turn still being answered since the watermark, 0 when no turn is in flight.
IN_FLIGHT_SQL = (
    "select coalesce(min(turn), 0) as id from (select max(m.id) as turn from messages m "
    "join conversations c on c.id = m.conversation_id where c.needs_response = 1 and m.id > {{after}} "
    "and c.updated_at > {{since}}::timestamptz and m.type = 'user' group by m.conversation_id) turns"
)
# The first message of the first conversation beyond the night's cap, conversations taken oldest first.
BEYOND_SQL = (
    "select min(id) as id from messages where id > {{after}} and id <= {{last}} "
    "group by conversation_id order by 1 offset {{skip}} limit 1"
)


@dataclass(frozen=True)
class Policy:
    """What the run decides, apart from how it works."""

    auditor_model: str = config.AUDIT_AUDITOR_MODEL
    # Why: a check by the model that made the finding would share its blind spots.
    verifier_model: str = config.AUDIT_VERIFIER_MODEL
    conversations_per_batch: int = 12
    # Why: a backlog is spread over the following nights instead of making one night endless.
    batches_per_night: int = config.AUDIT_BATCHES_PER_NIGHT
    auditors_at_once: int = 2
    attempts_per_batch: int = 2
    # Why: a conversation that always defeats the auditor must not stop the audit; it is named as unaudited instead.
    nights_per_batch: int = 2
    # Why: a run killed from outside writes nothing about its batches; it is given up after as many nights.
    nights_per_run: int = 2
    auditor_minutes: int = 40
    verifier_minutes: int = 20
    # Why: inserts commit out of order; a few minutes let the ones in progress land below the watermark.
    settle_minutes: int = 10
    # Why: a conversation stuck on a turn must not hold the audit back forever.
    stuck_turn_hours: int = 2
    # Why: a run says nothing during an attempt, up to auditor_minutes + verifier_minutes; silent for twice as long,
    # it has died and the next one picks its batches up.
    silent_run_minutes: int = 120
    grouper_model: str = config.AUDIT_GROUPER_MODEL
    # Why: a grouping call reads every finding it ranges; past this many it loses track of them.
    findings_per_grouping: int = 150
    grouper_minutes: int = 30
    # Why: one batch a week is enough to see a miss rate build up over two months without doubling the consumption.
    second_look_conversations: int = 12
    report_days: int = 90
    # Why: the reports written before the audit read any are caught up over a few nights, within the shared usage.
    reports_per_night: int = 15
    # Why: a report is checked figure by figure; a batch holds few of them so that each gets its share of the reading.
    reports_per_batch: int = 3
    # Why: few reports may still make many batches, and the time limit of the task covers this many.
    report_batches_per_night: int = 5
    report_auditor_minutes: int = 20
    report_verifier_minutes: int = 10
    source: str = "database"


class Checks(BaseModel):
    """What a verifier answers."""

    checks: list[audit.Verification]


Previous = collections.namedtuple("Previous", "key severity description")


def database_rows(sql: str, **params) -> list[dict]:
    """The same queries the local tool sends to Metabase, read straight from the application database."""
    # Why: Metabase writes a parameter {{name}} and casts it with ::type; a bound parameter is :name inside cast().
    bound = re.sub(r"\{\{(\w+)\}\}::(\w+)", r"cast(:\1 as \2)", sql)
    with get_db() as session:
        return [dict(row) for row in session.execute(text(re.sub(r"\{\{(\w+)\}\}", r":\1", bound)), params).mappings()]


def reader(policy: Policy):
    return audit.prod_rows if policy.source == "metabase" else database_rows


def watermark() -> int | None:
    """The last message any closed run covered, audited or not."""
    with get_db() as session:
        return session.scalar(
            select(func.max(AuditRun.last_message_id)).where(AuditRun.kind == "daily", AuditRun.status == "closed")
        )


def upper_bound(read, policy: Policy, after: int) -> int:
    """Where tonight's window stops: settled messages only, below any turn in flight, within the night's cap."""
    now = utcnow()
    last = read(audit.BOUND_SQL, at=(now - timedelta(minutes=policy.settle_minutes)).isoformat())[0]["id"]
    turn = read(IN_FLIGHT_SQL, after=after, since=(now - timedelta(hours=policy.stuck_turn_hours)).isoformat())[0]["id"]
    if turn:
        last = min(last, turn - 1)
    skip = policy.conversations_per_batch * policy.batches_per_night
    beyond = read(BEYOND_SQL, after=after, last=last, skip=skip)
    return beyond[0]["id"] - 1 if beyond else last


def unfinished_run(policy: Policy) -> AuditRun | None:
    """A run that stopped before its last batch; one still speaking belongs to another process."""
    with get_db() as session:
        run = session.scalar(
            select(AuditRun).where(AuditRun.kind == "daily", AuditRun.status.in_(("running", "incomplete")))
        )
        if run is None:
            return None
        speaking = run.heartbeat_at and run.heartbeat_at > utcnow() - timedelta(minutes=policy.silent_run_minutes)
        if run.status == "running" and speaking:
            raise RuntimeError(f"audit run {run.id} is still running")
        session.expunge(run)
        return run


def open_run(read, policy: Policy, after: int | None, last: int | None, audited: bool = True) -> AuditRun | None:
    """A run over the messages since the watermark, or None when nothing new has settled."""
    after = watermark() if after is None else after
    if after is None:
        raise RuntimeError("no closed run to start from: give the message to start after")
    last = upper_bound(read, policy, after) if last is None else last
    if last <= after:
        return None
    with get_db() as session:
        run = AuditRun(
            kind="daily",
            status="running" if audited else "closed",
            audited=audited,
            after_message_id=after,
            last_message_id=last,
            heartbeat_at=utcnow(),
            finished_at=None if audited else utcnow(),
        )
        session.add(run)
        session.flush()
        session.expunge(run)
        return run


def write_material(read, run: AuditRun, work: Path, policy: Policy) -> tuple[list[dict], dict, dict]:
    """Everything an auditor reads about a run's window, written under `work`; returns the index, authors and dates."""
    convs, messages, context = audit.window_material(run.after_message_id, run.last_message_id, read=read)
    with get_db() as session:
        previous = collections.defaultdict(list)
        earlier = session.scalars(select(AuditFinding).where(AuditFinding.conversation_id.in_(list(convs))))
        for f in earlier:
            key = f"{f.conversation_id}:{f.message_id}:{f.criterion}"
            previous[f.conversation_id].append(Previous(key, f.severity, f.description))
    return lay_out(work, convs, messages, context, previous)


def active_criteria(session) -> list[audit.Criterion]:
    return [
        audit.Criterion(
            code=c.code,
            family=c.family,
            definition=c.definition,
            detection=c.detection,
            on=c.message_types,
            pattern=c.pattern,
            status="actif",
        )
        for c in session.scalars(select(AuditCriterion).where(AuditCriterion.status == "active"))
    ]


def lay_out(work: Path, convs: dict, messages: list[dict], context: list[dict], previous: dict) -> tuple:
    """Writes the transcripts, the full messages, the grid and the known issues; returns the index, authors and dates."""
    with get_db() as session:
        criteria = active_criteria(session)
        issues = session.execute(select(AuditIssue.code, AuditIssue.title).order_by(AuditIssue.id)).all()
    index, _ = audit.write_transcripts(work, convs, messages, context, previous, criteria)
    (work / "msg").mkdir()
    for m in context + messages:
        (work / "msg" / f"{m['id']}.txt").write_text(audit.scrub(m["content"]))
    (work / "grille.md").write_text("\n".join(f"- **{c.code}** : {c.definition}" for c in criteria))
    (work / "problemes.md").write_text("\n".join(f"- **{code}** : {title}" for code, title in issues))
    (work / "consignes_auditeur.md").write_text(prompts.text("audit_auditor"))
    authors = {conv_id: conv["user_id"] for conv_id, conv in convs.items()}
    dates = {m["id"]: audit.aware(m["timestamp"]) for m in messages}
    return index, authors, dates


def plan_batches(index: list[dict], policy: Policy, work: Path) -> list[dict]:
    """Batches of comparable size, each naming its conversations so a later night can rebuild it."""
    if not index:
        return []
    (work / "plan").mkdir()
    plan = audit.write_batches(index, math.ceil(len(index) / policy.conversations_per_batch), work / "plan")
    return [{"id": batch["id"], "conversations": batch["ids"], "status": "pending", "attempts": 0} for batch in plan]


def secret_findings(index: list[dict]) -> list[audit.Finding]:
    """Secrets of an unmistakable shape are facts the extraction establishes, with no model involved."""
    secrets = [
        {"conversation_id": item["id"], "message_id": message_id, "kinds": kinds}
        for item in index
        for message_id, kinds in item["hits"].get("G28", [])
    ]
    return audit.secret_findings(secrets)


def confined_env(home: Path) -> dict:
    """What a model process inherits: where to find programs and how to reach the model, no other secret."""
    # Why: an auditor reads text written by anyone; with the database address or a token in its environment, one
    # planted instruction could carry them into its answer. On a developer's machine the login lives in the real home.
    inherited = {name: value for name, value in os.environ.items() if name in ("PATH", "HOME")}  # noqa: TID251
    if not config.CLAUDE_CODE_OAUTH_TOKEN:
        return inherited
    home.mkdir(exist_ok=True)
    return {**inherited, "HOME": str(home), "CLAUDE_CODE_OAUTH_TOKEN": config.CLAUDE_CODE_OAUTH_TOKEN}


class UsageLimit(RuntimeError):
    """The subscription refused a call at its usage limit; nothing more can be asked before it resets."""


def stream_events(output: str) -> list[dict]:
    """The events of a model call's output, one JSON object a line; any other line is skipped."""
    events = []
    # Why: `splitlines` also cuts on separators such as U+2028, which the JSON of a tool result holds as they are.
    for line in output.split("\n"):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            logger.debug("audit: a line of the model's output is not an event")
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def recorded_events(output: str) -> list[dict]:
    """The events of a model call's output, the usage they announce being recorded."""
    events = stream_events(output)
    for event in events:
        # Why: at night nobody chats; without the audit's own readings, nothing would say how much it has used.
        if event.get("type") == "rate_limit_event":
            engine_limits.record_usage(event)
    return events


def ask(prompt: str, model: str, answer: type[BaseModel], work: Path, minutes: int):
    """One model call that can only read under `work`, and answers in the shape of `answer`."""
    try:
        result = subprocess.run(
            [
                config.CLAUDE_CLI,
                "-p",
                prompt,
                "--model",
                model,
                "--tools",
                "Read,Grep,Glob",
                "--strict-mcp-config",
                # Why: reads outside `work` must stay refused whatever settings file or CLI default comes along.
                "--setting-sources",
                "",
                "--permission-mode",
                "dontAsk",
                "--output-format",
                "stream-json",
                "--verbose",
                "--json-schema",
                json.dumps(answer.model_json_schema()),
            ],  # fmt: skip
            capture_output=True,
            text=True,
            timeout=minutes * 60,
            cwd=work,
            env=confined_env(work.parent / "home"),
        )
    except subprocess.TimeoutExpired as error:
        # Why: what a timed-out process wrote comes as bytes, whatever `text` says, and may stop inside a character.
        recorded_events((error.stdout or b"").decode(errors="replace"))
        raise
    events = recorded_events(result.stdout)
    reply = next((event for event in events if event.get("type") == "result"), {"is_error": True})
    if reply.get("is_error") and (reset := usage_limit_reset(reply.get("result") or "")):
        raise UsageLimit(reset.strftime("%H:%M UTC"))
    if reply.get("is_error") or not reply.get("structured_output"):
        # Why: the reply's text may quote a conversation; the log gets how the call ended, not what it said.
        logger.warning("audit: model call failed: %s, %s", reply.get("subtype"), reply.get("terminal_reason"))
        raise ValueError("model call failed")
    return answer.model_validate(reply["structured_output"])


def audited(batch: dict, index: list[dict], work: Path, policy: Policy) -> audit.AuditOutput:
    """What an auditor finds in one batch of conversations."""
    members = [item for item in index if item["id"] in batch["conversations"]]
    if not members:
        # Why: a batch planned on an earlier night may have lost every conversation, deleted since.
        return audit.AuditOutput(verdicts=[], findings=[])
    (work / "lots" / batch["id"]).mkdir(parents=True, exist_ok=True)
    file = audit.write_batches(members, 1, work / "lots" / batch["id"])[0]["file"]
    instructions = prompts.prompt("audit_auditor_run", rules=prompts.text("audit_auditor"))
    prompt = f"{instructions}\n\nTon lot : `{Path(file).relative_to(work)}`."
    return ask(prompt, policy.auditor_model, audit.AuditOutput, work, policy.auditor_minutes)


def verified(batch: dict, output: audit.AuditOutput, work: Path, policy: Policy) -> tuple[list, list, list]:
    """The auditor's findings once another model has tried to refute the serious ones."""
    serious = [{"key": f.key, **f.model_dump()} for f in output.findings if f.severity in audit.SERIOUS]
    if not serious:
        return audit.checked(output.findings, {})
    file = work / "lots" / batch["id"] / "verify.json"
    file.write_text(json.dumps(serious, ensure_ascii=False, indent=1))
    prompt = f"{prompts.text('audit_verifier')}\n\nIncidents à vérifier : `{file.relative_to(work)}`."
    try:
        checks = ask(prompt, policy.verifier_model, Checks, work, policy.verifier_minutes).checks
    except (subprocess.TimeoutExpired, OSError, ValueError) as error:
        # Why: an unchecked serious finding is still worth an admin's look; it is recorded as unverified.
        logger.warning("audit: verification of batch %s failed: %s", batch["id"], type(error).__name__)
        checks = []
    return audit.checked(output.findings, {check.key: check for check in checks})


def issues_by_code(session) -> dict[str, Row]:
    columns = (AuditIssue.code, AuditIssue.id, AuditIssue.status, AuditIssue.decided_at)
    return {issue.code: issue for issue in session.execute(select(*columns))}


def new_finding(
    run: AuditRun,
    finding: audit.Finding,
    issue: Row | None,
    author: str | None,
    said_at,
    origin: str = "audit",
    settled: bool = False,
) -> AuditFinding:
    """The row of a finding nobody had recorded, in the known issue its auditor put it in, if any."""
    return AuditFinding(
        run_id=run.id,
        conversation_id=finding.conversation_id,
        message_id=finding.message_id,
        message_at=said_at,
        author_email=author,
        criterion=finding.criterion,
        cause=finding.cause,
        severity=finding.severity,
        verification=VERIFICATION[finding.verification],
        description=finding.description,
        evidence=finding.evidence,
        action=finding.action,
        correction=finding.correction,
        origin=origin,
        status=status_in(issue.status if issue else None, finding.severity, settled),
        issue_id=issue.id if issue else None,
    )


def record(run: AuditRun, findings: list[audit.Finding], authors: dict, dates: dict, origin: str = "audit") -> dict:
    """Writes the findings that are new, in the window and on a known criterion; one already known may only be raised."""
    counts, attached = collections.Counter(), set()
    with get_db() as session:
        criteria = set(session.scalars(select(AuditCriterion.code)))
        issues = issues_by_code(session)
        # Why: a run of reports puts several errors on one message and criterion, which this key would confuse.
        known = {
            f"{f.conversation_id}:{f.message_id}:{f.criterion}": f
            for f in session.scalars(
                select(AuditFinding)
                .join(AuditRun, AuditRun.id == AuditFinding.run_id)
                .where(
                    AuditFinding.conversation_id.in_({f.conversation_id for f in findings}), AuditRun.kind != "reports"
                )
            )
        }
        for finding in map(audit.masked, findings):
            in_window = run.after_message_id < finding.message_id <= run.last_message_id
            if finding.key in known:
                counts["raised" if raised(known[finding.key], finding) else "duplicate"] += 1
                continue
            if not in_window or finding.criterion not in criteria:
                counts["rejected"] += 1
                continue
            known[finding.key] = new_finding(
                run,
                finding,
                issues.get(finding.issue),
                authors.get(finding.conversation_id),
                dates.get(finding.message_id),
                origin,
            )
            issue_id = known[finding.key].issue_id
            session.add(known[finding.key])
            counts["recorded"] += 1
            counts["attached"] += issue_id is not None
            attached |= {issue_id} if issue_id else set()
        reopen(session, attached)
    return dict(counts)


def raised(stored: AuditFinding, again: audit.Finding) -> bool:
    """A second reading that judges a known finding more serious, once checked, raises it; it never lowers one."""
    # Why: severity is noisy from one reading to the next; only a checked reading may move it, and only upward,
    # so that a serious finding nobody rated as such still reaches an admin.
    checked = VERIFICATION[again.verification] != "unverified"
    graver = audit.SEVERITIES.index(again.severity) < audit.SEVERITIES.index(stored.severity)
    if not (checked and (graver or stored.verification == "unverified")):
        return False
    if graver:
        if stored.status == "ignored" and stored.severity not in audit.SERIOUS and again.severity in audit.SERIOUS:
            stored.status = "to_triage"
        stored.severity = again.severity
    stored.verification = VERIFICATION[again.verification]
    stored.correction = again.correction or stored.correction
    return True


def settled_by(issue: AuditIssue | Row, message_at: datetime | None) -> bool:
    """The issue was resolved after the message was written: a finding on it is no regression."""
    # Why: without both dates nothing says the error is older; an admin looks.
    return issue.status == "resolved" and None not in (issue.decided_at, message_at) and message_at <= issue.decided_at


def status_in(issue_status: str | None, severity: str, settled: bool = False) -> str:
    """The status a finding takes when it joins an issue, or stays alone; `settled` when the issue was resolved since."""
    if settled:
        return "resolved"
    # Why: an ignored issue silences its minor recurrences; a serious one always comes back to an admin.
    if issue_status == "ignored":
        return "to_triage" if severity in audit.SERIOUS else "ignored"
    # Why: a finding that joins a resolved issue says it is not resolved; it comes back to an admin.
    return "to_triage" if issue_status in (None, "resolved") else issue_status


def reopen(session, issue_ids: set[int]) -> None:
    """A resolved issue that gets a new finding is back to triage with all its findings: that is a regression."""
    reopened = session.scalars(
        update(AuditIssue)
        .where(AuditIssue.id.in_(issue_ids), AuditIssue.status == "resolved")
        .values(status="to_triage")
        .returning(AuditIssue.id)
    ).all()
    session.execute(update(AuditFinding).where(AuditFinding.issue_id.in_(reopened)).values(status="to_triage"))


def settle_batch(run_id: int, batch_id: str, **changes) -> None:
    """Writes the new state of one batch and says the run is alive; two auditors never overwrite each other."""
    with get_db() as session:
        run = session.get(AuditRun, run_id, with_for_update=True)
        run.batches = [{**b, **changes} if b["id"] == batch_id else b for b in run.batches]
        run.heartbeat_at = utcnow()


def process(
    run: AuditRun, batch: dict, index: list[dict], authors: dict, dates: dict, work: Path, policy: Policy, limit: dict
):
    """One batch from audit to record; a batch that keeps failing waits for the next night, then is given up."""
    for attempt in range(1, policy.attempts_per_batch + 1):
        # Why: read before each batch, not only at the start of the night: the batches themselves fill the window.
        if not limit and (hold := engine_limits.background_hold()):
            logger.warning("audit: %s; batch %s waits", hold, batch["id"])
            limit["reason"] = hold
        if limit:
            return
        try:
            output = audited(batch, index, work, policy)
            kept, refuted, unverified = verified(batch, output, work, policy)
        except UsageLimit as error:
            # Why: a refusal of the subscription says nothing of the batch; it waits for the next night untouched.
            logger.warning("audit: usage limit reached, resets at %s; batch %s waits", error, batch["id"])
            limit["reason"] = "limite d'usage de Claude atteinte"
            return
        except (subprocess.TimeoutExpired, OSError, ValueError) as error:
            logger.warning("audit: batch %s, attempt %s failed: %s", batch["id"], attempt, type(error).__name__)
            settle_batch(run.id, batch["id"], status="failed", attempts=batch["attempts"] + attempt)
            continue
        counts = record(run, kept, authors, dates)
        with get_db() as session:
            session.add_all(AuditObservation(run_id=run.id, **audit.masked(o).model_dump()) for o in output.off_grid)
        settle_batch(run.id, batch["id"], status="done", refuted=len(refuted), unverified=len(unverified), **counts)
        return
    if batch["attempts"] + policy.attempts_per_batch >= policy.attempts_per_batch * policy.nights_per_batch:
        settle_batch(run.id, batch["id"], status="abandoned")


def left(run: AuditRun) -> list[dict]:
    """The batches still to audit: neither done nor given up."""
    return [b for b in run.batches if b["status"] not in ("done", "abandoned")]


def close(run_id: int) -> AuditRun:
    """A run whose batches are all done or given up is closed and moves the watermark; otherwise it waits."""
    with get_db() as session:
        run = session.get(AuditRun, run_id)
        failed = [b["id"] for b in left(run)]
        severities = dict(
            session.execute(
                select(AuditFinding.severity, func.count())
                .where(AuditFinding.run_id == run_id)
                .group_by(AuditFinding.severity)
            ).all()
        )
        run.stats = {
            **run.stats,
            "severities": severities,
            "failed_batches": failed,
            "unaudited_conversations": sorted(
                c for b in run.batches if b["status"] == "abandoned" for c in b["conversations"]
            ),
            **{key: sum(b.get(key, 0) for b in run.batches) for key in ("attached", "refuted", "unverified")},
        }
        run.status = "incomplete" if failed else "closed"
        run.error = f"batches left: {', '.join(failed)}" if failed else None
        run.finished_at = None if failed else utcnow()
        session.flush()
        session.expunge(run)
        return run


def resume(run: AuditRun, policy: Policy) -> AuditRun:
    """Takes a run up again, saying so when the night before was killed; past the nights allowed, its batches left are given up."""
    # Why: a run left incomplete already said which batch failed; only a killed night has said nothing.
    if run.status == "running":
        alerts.notify_alert_channel(
            f":warning: Audit des conversations : la nuit précédente n'a pas terminé le run {run.id}, il est repris."
        )
    with get_db() as session:
        stored = session.get(AuditRun, run.id, with_for_update=True)
        # Why: if this night is killed in turn, the next one must find the run still running.
        stored.status, stored.heartbeat_at = "running", utcnow()
        # Why: a night held back or stopped by the usage limit did not fail; it does not count against the nights a run is allowed.
        limited = stored.stats.get("limited")
        stats = {k: v for k, v in stored.stats.items() if k != "limited"}
        stored.stats = {**stats, "resumes": stats.get("resumes", 0) + (0 if limited else 1)}
        if stored.stats["resumes"] < policy.nights_per_run:
            session.flush()
            session.expunge(stored)
            return stored
        # Why: a run killed before planning its batches names no conversation; its whole window goes unaudited.
        stored.audited = bool(stored.batches)
        given_up = left(stored)
        stored.batches = [{**b, "status": "abandoned"} if b in given_up else b for b in stored.batches]
    run = close(run.id)
    announce(run)
    return run


def announce(run: AuditRun) -> None:
    """One message of counts in the alert channel, with the link to the page; no finding content."""
    if not run.audited:
        alerts.notify_alert_channel(
            f":warning: Audit des conversations, run {run.id} : "
            f"messages {run.after_message_id + 1} à {run.last_message_id} non audités."
        )
        return
    stats = run.stats
    counts = ", ".join(f"{stats['severities'][s]} {s}" for s in audit.SEVERITIES if stats["severities"].get(s))
    lines = [
        f":clipboard: Audit des conversations, run {run.id} : {stats.get('conversations', 0)} conversations, "
        f"{counts or ("aucun incident pour l'instant" if stats.get('limited') else 'aucun incident')}."
    ]
    lines += [f"{stats['attached']} rattachés à des problèmes connus."] if stats["attached"] else []
    lines += [f"{stats['unverified']} incidents graves non vérifiés."] if stats["unverified"] else []
    lines += [f":warning: {stats['limited']}, la suite reprend la nuit prochaine."] if stats.get("limited") else []
    # Why: a batch that waits for the usage to reset is left too, but it did not fail.
    failed = [b for b in run.batches if b["status"] == "failed"]
    lines += [f":warning: {len(failed)} lot(s) en échec, repris la nuit prochaine."] if failed else []
    lines += (
        [f":warning: {len(stats['unaudited_conversations'])} conversation(s) abandonnée(s), non auditée(s)."]
        if stats["unaudited_conversations"]
        else []
    )
    alerts.notify_alert_channel(" ".join(lines) + f" {config.PROD_URL}/audit/findings?run={run.id}")


@contextmanager
def workspace(name: str):
    """A folder the models read in, with a home of their own beside it; neither outlives the work."""
    root = Path(tempfile.mkdtemp(prefix=f"audit-{name}-"))
    (root / "work").mkdir()
    try:
        yield root / "work"
    finally:
        # Why: the transcripts hold everyone's conversations; they do not outlive the run.
        shutil.rmtree(root)


def nightly(policy: Policy = Policy(), after: int | None = None, last: int | None = None) -> AuditRun | None:
    """Finishes the run a previous night left, or audits the messages since the watermark: one run audited a night."""
    read = reader(policy)
    resumed = unfinished_run(policy)
    if resumed is not None:
        resumed = resume(resumed, policy)
        if resumed.status != "closed":
            # Why: the time limit of the task covers one night's batches and the weekly pass, not a second run.
            return audit_window(read, resumed, policy)
    run = open_run(read, policy, after, last)
    if run is None:
        logger.info("audit: nothing new since the last run")
        return resumed
    return audit_window(read, run, policy)


def audit_window(read, run: AuditRun, policy: Policy) -> AuditRun:
    """Audits the batches of one run still to do, closes it if it can and says so in the channel."""
    with workspace(str(run.id)) as work:
        index, authors, dates = write_material(read, run, work, policy)
        if not run.batches:
            batches = plan_batches(index, policy, work)
            record(run, secret_findings(index), authors, dates, origin="extraction")
            with get_db() as session:
                stored = session.get(AuditRun, run.id)
                stored.batches, stored.status = batches, "running"
                stored.stats = {
                    **stored.stats,
                    "conversations": len(index),
                    "messages": len(dates),
                    "policy": asdict(policy),
                    "criteria": sorted(c.code for c in active_criteria(session)),
                }
            run.batches = batches
        limit = {}
        with ThreadPoolExecutor(policy.auditors_at_once) as pool:
            list(pool.map(lambda batch: process(run, batch, index, authors, dates, work, policy, limit), left(run)))
    if limit:
        with get_db() as session:
            stored = session.get(AuditRun, run.id)
            stored.stats = {**stored.stats, "limited": limit["reason"]}
    run = close(run.id)
    announce(run)
    return run
