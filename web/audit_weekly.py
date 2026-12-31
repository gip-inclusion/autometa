"""The weekly pass of the audit: findings left alone are grouped into issues, and a sample of conversations is read again."""

import collections
import dataclasses
import json
import logging
import random
import re
import subprocess
from datetime import datetime, timedelta

import redis
from pydantic import BaseModel
from sqlalchemy import func, select

from lib import prompts
from web import alerts, audit, audit_run, config, engine_limits, redis_conn
from web.audit import next_code
from web.audit_run import Policy
from web.db import get_db
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditObservation, AuditRun

# Every message of one conversation up to the watermark, the oldest first.
CONVERSATION_SQL = (
    "select id, conversation_id, type, timestamp, length(content) as len, left(content, 40000) as content "
    "from messages where conversation_id = {{conv}} and id > {{after}} and id <= {{last}} order by id limit 1000"
)
# What an answer does when it leaves the conversation: a miss costs most there.
LEFT_THE_CONVERSATION = re.compile(r"notion|publish_dashboard|save_report|create_dashboard", re.I)
# Why: a conversation that called few tools delivered no figure worth reading twice.
SUBSTANTIAL_TOOL_CALLS = 3

logger = logging.getLogger(__name__)


class NewIssue(BaseModel):
    id: str
    title: str
    theme: str = ""
    criteria: list[str] = []
    signature: str = ""
    action: str


class Assignment(BaseModel):
    finding: int
    problem: str | None = None


class Grouping(BaseModel):
    """What a grouping call answers."""

    new_problems: list[NewIssue] = []
    assignments: list[Assignment]


class Candidate(BaseModel):
    family: str
    definition: str
    detection: str = "lecture"
    pattern: str | None = None
    observations: list[int] = []


class Candidates(BaseModel):
    """What the call that proposes criteria answers."""

    candidates: list[Candidate] = []


class Refutation(BaseModel):
    candidate: int
    refuted: bool
    reason: str = ""


class Refutations(BaseModel):
    """What a refuter answers."""

    verdicts: list[Refutation] = []


# What each refuter is asked, and by which model: one on substance, the other on the grid.
REFUTERS = (
    (
        "verifier_model",
        "Ce défaut est-il réel et coûteux ? Relis les observations : décrivent-elles vraiment le même défaut, et vaut-il la peine d'être cherché à chaque audit ?",
    ),
    (
        "auditor_model",
        "Ce critère est-il distinct des critères existants, et un auditeur peut-il trancher par oui ou non sur un message ?",
    ),
)


def alone(session) -> list[AuditFinding]:
    """The findings no issue holds and no admin took out of one: those are left where the admin put them."""
    return session.scalars(
        select(AuditFinding)
        .where(AuditFinding.issue_id.is_(None), AuditFinding.grouped_by.is_(None))
        .order_by(AuditFinding.criterion, AuditFinding.id)
    ).all()


def worth_an_issue(findings: list[AuditFinding]) -> bool:
    """A new issue needs a mechanism seen twice, or once in a serious finding."""
    return len(findings) >= 2 or any(f.severity in audit.SERIOUS for f in findings)


def apply(grouping: Grouping, offered: set[int]) -> collections.Counter:
    """Puts each finding where the grouping says, creating the new issues that deserve to exist."""
    counts = collections.Counter()
    with get_db() as session:
        issues = {issue.code: issue for issue in session.scalars(select(AuditIssue))}
        findings = {f.id: f for f in session.scalars(select(AuditFinding).where(AuditFinding.id.in_(offered)))}
        members = collections.defaultdict(list)
        for assignment in grouping.assignments:
            # Why: a grouping may only place the findings it was given, and only those still alone.
            finding = findings.get(assignment.finding)
            if finding is not None and finding.issue_id is None and assignment.problem:
                members[assignment.problem].append(finding)
        for new in grouping.new_problems:
            if new.id in issues or not worth_an_issue(members.get(new.id, [])):
                continue
            issue = AuditIssue(
                code=f"S{next_code(issues)}",
                title=audit.mask(new.title),
                theme=audit.mask(new.theme),
                action=audit.mask(new.action),
                criteria=new.criteria,
                signature=audit.mask(new.signature),
                status="to_triage",
            )
            session.add(issue)
            session.flush()
            issues[new.id] = issues[issue.code] = issue
            counts["new_issues"] += 1
        joined = set()
        for target, placed in members.items():
            issue = issues.get(target)
            for finding in placed if issue else []:
                finding.issue_id = issue.id
                settled = audit_run.settled_by(issue, finding.message_at)
                finding.status = audit_run.status_in(issue.status, finding.severity, settled)
                joined |= set() if settled else {issue.id}
                counts["grouped"] += 1
        audit_run.reopen(session, joined)
    return counts


def group(policy: Policy = Policy()) -> dict:
    """Has a model range the findings left alone, a few at a time, each call seeing the issues the previous one made."""
    counts = collections.Counter()
    with get_db() as session:
        waiting = [
            {
                "finding": f.id,
                "criterion": f.criterion,
                "severity": f.severity,
                "cause": f.cause,
                "description": f.description[:450],
                "action": f.action[:250],
            }
            for f in alone(session)
        ]
    for start in range(0, len(waiting), policy.findings_per_grouping):
        chunk = waiting[start : start + policy.findings_per_grouping]
        with get_db() as session:
            known = session.execute(
                select(AuditIssue.code, AuditIssue.title, AuditIssue.theme).order_by(AuditIssue.id)
            ).all()
        with audit_run.workspace("grouping") as work:
            (work / "incidents.json").write_text(json.dumps(chunk, ensure_ascii=False, indent=1))
            (work / "problemes.json").write_text(
                json.dumps([{"code": c, "title": t, "theme": th} for c, t, th in known], ensure_ascii=False, indent=1)
            )
            (work / "themes.json").write_text(json.dumps(sorted({th for _, _, th in known if th}), ensure_ascii=False))
            try:
                grouping = audit_run.ask(
                    prompts.text("audit_grouper"), policy.grouper_model, Grouping, work, policy.grouper_minutes
                )
            except (subprocess.TimeoutExpired, OSError, ValueError) as error:
                # Why: findings a failed call leaves alone are still alone next week; nothing is lost.
                logger.warning("audit: grouping failed: %s", type(error).__name__)
                counts["failed_groupings"] += 1
                continue
        counts += apply(grouping, {item["finding"] for item in chunk})
    return {"alone": len(waiting), **counts}


def propose_criteria(policy: Policy = Policy()) -> dict:
    """Turns what the week's auditors saw outside the grid into criteria an admin may activate; each survives two refuters."""
    with get_db() as session:
        observations = [
            {
                "observation": o.id,
                "conversation": o.conversation_id,
                "symptom": o.symptom,
                "mechanism": o.mechanism,
                "why_serious": o.why_serious,
                "detection": o.detection,
            }
            for o in session.scalars(
                select(AuditObservation)
                .join(AuditRun, AuditRun.id == AuditObservation.run_id)
                .where(AuditRun.finished_at > since(session))
                .order_by(AuditObservation.id)
            )
        ]
        grid = [
            {"code": c.code, "family": c.family, "definition": c.definition}
            for c in session.scalars(select(AuditCriterion).order_by(AuditCriterion.code))
        ]
    if not observations:
        return {}
    conversation_of = {o["observation"]: o["conversation"] for o in observations}
    try:
        with audit_run.workspace("criteria") as work:
            (work / "observations.json").write_text(json.dumps(observations, ensure_ascii=False, indent=1))
            (work / "grille.json").write_text(json.dumps(grid, ensure_ascii=False, indent=1))
            proposed = audit_run.ask(
                prompts.text("audit_criteria"), policy.grouper_model, Candidates, work, policy.grouper_minutes
            ).candidates
            # Why: a defect seen in one conversation is an anecdote; a criterion costs a look at every audit.
            candidates = [c for c in proposed if len({conversation_of.get(o) for o in c.observations} - {None}) >= 2]
            listed = [{"candidate": n, **c.model_dump()} for n, c in enumerate(candidates)]
            (work / "candidats.json").write_text(json.dumps(listed, ensure_ascii=False, indent=1))
            refuted = set()
            for model, focus in REFUTERS if candidates else ():
                verdicts = audit_run.ask(
                    prompts.prompt("audit_criteria_refuter", focus=focus),
                    getattr(policy, model),
                    Refutations,
                    work,
                    policy.grouper_minutes,
                ).verdicts
                answered = {v.candidate for v in verdicts}
                # Why: in doubt, refuted; a candidate a refuter said nothing about is in doubt.
                refuted |= {v.candidate for v in verdicts if v.refuted} | (set(range(len(candidates))) - answered)
    except (subprocess.TimeoutExpired, OSError, ValueError) as error:
        logger.warning("audit: criteria proposal failed: %s", type(error).__name__)
        return {"observations": len(observations), "failed": True}
    kept = [c for n, c in enumerate(candidates) if n not in refuted]
    with get_db() as session:
        families = {c.code[0]: c.family for c in session.scalars(select(AuditCriterion))}
        number = next_code(session.scalars(select(AuditCriterion.code)))
        for candidate in kept:
            letter = candidate.family.strip()[:1].upper()
            pattern = candidate.pattern if candidate.detection == "regex" and compiles(candidate.pattern) else None
            session.add(
                AuditCriterion(
                    code=f"{letter if letter in families else 'G'}{number}",
                    family=families.get(letter, families.get("G", "")),
                    definition=audit.mask(candidate.definition),
                    detection="regex" if pattern else "lecture",
                    message_types=["assistant", "tool_use", "tool_result"] if pattern else [],
                    pattern=pattern,
                    status="proposed",
                    # Why: what a new criterion catches is not known yet; in doubt, it is told to no one.
                    personal_data=True,
                    added_at=utcnow().date().isoformat(),
                    added_by="audit hebdomadaire",
                )
            )
            number += 1
    return {"observations": len(observations), "candidates": len(candidates), "proposed": len(kept)}


def compiles(pattern: str | None) -> bool:
    """A pattern a model wrote is used only if it is one."""
    try:
        re.compile(pattern or "(")
    except re.error:
        return False
    return True


def since(session) -> datetime:
    """Where the week starts: at what the last finished pass read, seven days ago when there is none."""
    last = session.scalar(
        select(func.max(AuditRun.started_at)).where(AuditRun.kind == "weekly", AuditRun.status == "closed")
    )
    return last or utcnow() - timedelta(days=7)


def this_monday() -> datetime:
    now = utcnow()
    return now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday())


def overdue() -> bool:
    """No weekly pass has started or been taken up since Monday, or the one that was got cut short by a hold."""
    with get_db() as session:
        last = session.scalar(
            select(func.max(func.coalesce(AuditRun.heartbeat_at, AuditRun.started_at))).where(
                AuditRun.kind == "weekly", AuditRun.status != "incomplete"
            )
        )
    return last is None or last < this_monday()


def say_held(hold: str) -> None:
    """Says in the channel that the weekly pass is put off, once a week."""
    try:
        with redis.Redis.from_url(config.REDIS_URL, socket_timeout=redis_conn.SOCKET_TIMEOUT) as client:
            first = client.set(f"autometa:audit:weekly-held:{this_monday():%Y-%m-%d}", "1", nx=True, ex=7 * 24 * 3600)
    except redis.RedisError as error:
        # Why: without Redis nothing tells whether the channel already knows; silence beats a message every night.
        logger.warning("audit: the held weekly pass is not announced: %s", error)
        return
    if first:
        alerts.notify_alert_channel(f":warning: Audit hebdomadaire reporté à une prochaine nuit : {hold}.")


def week(session) -> list[tuple[int, int]]:
    """The message windows of the audited nightly runs closed since the week started: what the second look reads again."""
    return [
        tuple(window)
        for window in session.execute(
            select(AuditRun.after_message_id, AuditRun.last_message_id)
            .where(
                AuditRun.kind == "daily",
                AuditRun.status == "closed",
                AuditRun.audited,
                AuditRun.finished_at > since(session),
            )
            .order_by(AuditRun.id)
        )
    ]


def candidates(read, windows: list[tuple[int, int]]) -> list[dict]:
    """The week's conversations nobody looks at: no serious finding, and real work done; each says if it is worth aiming at."""
    with get_db() as session:
        found = collections.defaultdict(set)
        for conv, criterion, severity in session.execute(
            select(AuditFinding.conversation_id, AuditFinding.criterion, AuditFinding.severity)
            .join(AuditRun, AuditRun.id == AuditFinding.run_id)
            # Why: the second look measures what the nights missed; what only a report's audit found is a miss.
            .where(AuditRun.kind != "reports")
        ):
            found[conv].add(criterion)
            found[conv] |= {"serious"} if severity in audit.SERIOUS else set()
        criteria = audit_run.active_criteria(session)
    rules = [(c.code, set(c.on), re.compile(c.pattern)) for c in criteria if c.pattern]
    pool = {}
    for after, last in windows:
        convs, messages, _ = audit.window_material(after, last, read=read)
        by_conv = collections.defaultdict(list)
        for m in messages:
            by_conv[m["conversation_id"]].append(m)
        for conv_id, mine in by_conv.items():
            calls = [m for m in mine if m["type"] == "tool_use"]
            if "serious" in found[conv_id] or len(calls) < SUBSTANTIAL_TOOL_CALLS:
                continue
            left = any(LEFT_THE_CONVERSATION.search(m["content"]) for m in calls)
            # Why: a detection the auditor dismissed is mostly a false positive, and where a miss would hide.
            dismissed = bool(set(audit.detect(mine, rules)) - found[conv_id])
            pool[conv_id] = {"id": conv_id, "conv": convs[conv_id], "aimed": left or dismissed}
    return list(pool.values())


def sample(pool: list[dict], policy: Policy, rng: random.Random) -> tuple[list[dict], list[dict]]:
    """Two thirds drawn at random, for an unbiased miss rate; one third aimed, to catch more misses per reading."""
    size = min(policy.second_look_conversations, len(pool))
    drawn = rng.sample(pool, size - size // 3)
    rest = [c for c in pool if c not in drawn]
    aimed = [c for c in rest if c["aimed"]]
    picked = rng.sample(aimed, min(size // 3, len(aimed)))
    return drawn, picked + rng.sample([c for c in rest if c not in picked], size - len(drawn) - len(picked))


def second_look(read, run: AuditRun, policy: Policy, rng: random.Random) -> dict:
    """Has the other model audit a sample of the week again, whole and blind; what it adds is what the nights missed."""
    with get_db() as session:
        windows = week(session)
    pool = candidates(read, windows) if windows else []
    if not pool:
        return {}
    drawn, aimed = sample(pool, policy, rng)
    chosen = drawn + aimed
    convs = {c["id"]: c["conv"] for c in chosen}
    whole = [
        audit.without_cut_word(m)
        for c in chosen
        for m in audit.fetch_pages(CONVERSATION_SQL, 0, read, conv=c["id"], last=run.last_message_id)
    ]
    # Why: the conversation is read whole, but only the week's messages are judged, less the copies a fork made of
    # messages its origin was audited on; the rest explains them.
    judged = {
        m["id"]
        for m in whole
        if m["id"] > run.after_message_id and not audit.is_fork_copy(m, convs[m["conversation_id"]])
    }
    messages = [m for m in whole if m["id"] in judged]
    context = [m for m in whole if m["id"] not in judged and m["type"] in ("user", "assistant")]
    # Why: the second auditor is the model that did not audit at night, checked in turn by the one that did.
    swapped = dataclasses.replace(policy, auditor_model=policy.verifier_model, verifier_model=policy.auditor_model)
    batch = {"id": "second-look", "conversations": [c["id"] for c in chosen], "attempts": 0}
    with audit_run.workspace("second-look") as work:
        # Why: blind, with no earlier finding shown, or the second reading would measure nothing.
        index, authors, dates = audit_run.lay_out(work, convs, messages, context, collections.defaultdict(list))
        try:
            output = audit_run.audited(batch, index, work, swapped)
            kept, _, _ = audit_run.verified(batch, output, work, swapped)
        except (subprocess.TimeoutExpired, OSError, ValueError) as error:
            logger.warning("audit: second look failed: %s", type(error).__name__)
            return {"failed": True}
    counts = audit_run.record(run, kept, authors, dates, origin="second_look")
    with get_db() as session:
        missed = set(
            session.scalars(
                select(AuditFinding.conversation_id).where(
                    AuditFinding.run_id == run.id, AuditFinding.severity.in_(audit.SERIOUS)
                )
            )
        )
    random_ids = [c["id"] for c in drawn]
    return {
        "pool": len(pool),
        "random": random_ids,
        "aimed": [c["id"] for c in aimed],
        "recorded": counts.get("recorded", 0),
        # Why: a known finding the second reading judged more serious, once checked; the night had under-rated it.
        "raised": counts.get("raised", 0),
        "conversations_with_a_serious_miss": sorted(missed),
        # Why: only the random part says how often the nights miss; the aimed part is chosen to find misses.
        "random_with_a_serious_miss": len(missed & set(random_ids)),
    }


def start(last: int) -> AuditRun:
    """The pass a hold cut short, taken up with the steps it finished, or a new one."""
    with get_db() as session:
        after = min((after for after, _ in week(session)), default=last)
        run = session.scalar(
            select(AuditRun)
            .where(AuditRun.kind == "weekly", AuditRun.status == "incomplete")
            .order_by(AuditRun.id.desc())
            .limit(1)
        ) or AuditRun(kind="weekly", stats={})
        run.status, run.after_message_id, run.last_message_id = "running", after, last
        run.stats = {step: done for step, done in run.stats.items() if step != "limited"}
        run.heartbeat_at = utcnow()
        # Why: the next pass reads from here; a second look already done read nothing after the first start.
        if "second_look" not in run.stats:
            run.started_at = run.heartbeat_at
        session.add(run)
        session.flush()
        session.expunge(run)
    return run


def cut_short(run: AuditRun, stats: dict, hold: str) -> AuditRun:
    """Keeps what the pass has done and leaves the rest to a later night."""
    logger.warning("audit: %s; the rest of the weekly pass waits", hold)
    run.stats, run.status = {**stats, "limited": hold}, "incomplete"
    with get_db() as session:
        stored = session.get(AuditRun, run.id)
        stored.status, stored.stats = run.status, run.stats
    say_held(hold)
    return run


def weekly(policy: Policy = Policy(), seed: int | None = None) -> AuditRun | None:
    """Groups what the nights left alone, then reads a sample of the week again; one message of counts at the end."""
    read = audit_run.reader(policy)
    last = audit_run.watermark()
    if last is None:
        return None
    if hold := engine_limits.background_hold():
        logger.warning("audit: %s; the weekly pass waits", hold)
        say_held(hold)
        return None
    run = start(last)
    steps = {
        "grouping": lambda: group(policy),
        "second_look": lambda: second_look(read, run, policy, random.Random(seed or run.id)),
        "criteria": lambda: propose_criteria(policy),
    }
    stats = run.stats
    for name in [name for name in steps if name not in stats]:
        # Why: read before each step, not only at the start: the pass itself fills the window.
        if hold := engine_limits.background_hold():
            return cut_short(run, stats, hold)
        try:
            stats = {**stats, name: steps[name]()}
        except audit_run.UsageLimit:
            return cut_short(run, stats, "limite d'usage de Claude atteinte")
    with get_db() as session:
        stored = session.get(AuditRun, run.id)
        stored.status, stored.stats, stored.finished_at = "closed", stats, utcnow()
        severities = dict(
            session.execute(
                select(AuditFinding.severity, func.count())
                .where(AuditFinding.run_id == run.id)
                .group_by(AuditFinding.severity)
            ).all()
        )
    look, grouping = stats["second_look"], stats["grouping"]
    lines = [f":bar_chart: Audit hebdomadaire, run {run.id} :"]
    lines += [f"{grouping.get('grouped', 0)} incidents regroupés, {grouping.get('new_issues', 0)} problèmes nouveaux."]
    if look and not look.get("failed"):
        read_again = len(look["random"]) + len(look["aimed"])
        misses = ", ".join(f"{severities[s]} {s}" for s in audit.SEVERITIES if severities.get(s)) or "aucun incident"
        lines += [f"Second regard : {read_again} conversations relues, {misses} en plus."]
    if stats["criteria"].get("proposed"):
        lines += [f"{stats['criteria']['proposed']} critères proposés."]
    alerts.notify_alert_channel(" ".join(lines) + f" {config.PROD_URL}/audit")
    run.stats, run.status = stats, "closed"
    return run
