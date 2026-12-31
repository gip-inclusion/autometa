import random
import subprocess
from datetime import datetime, timedelta, timezone

import fakeredis
import pytest
import redis
from sqlalchemy import select

from web import audit, audit_run, audit_weekly
from web.audit_run import Policy
from web.db import get_db
from web.helpers import utcnow
from web.models import (
    AuditCriterion,
    AuditFinding,
    AuditIssue,
    AuditObservation,
    AuditRun,
    Conversation,
    Message,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("client")]

MONDAY = datetime(2026, 12, 21, tzinfo=timezone.utc)


def make_issue(code: str, status="to_triage", theme="Chiffres", decided_at=None) -> int:
    with get_db() as session:
        issue = AuditIssue(
            code=code,
            title=f"Problème {code}",
            theme=theme,
            action="Plan.",
            signature="s",
            status=status,
            decided_at=decided_at,
        )
        session.add(issue)
        session.flush()
        return issue.id


def make_finding(severity="MINEUR", issue_id=None, grouped_by=None, message_at=None) -> int:
    with get_db() as session:
        if session.get(AuditRun, 1) is None:
            session.add(AuditRun(id=1, kind="daily", status="closed", after_message_id=0, last_message_id=999))
            session.flush()
        finding = AuditFinding(
            run_id=1,
            conversation_id="abc12345",
            message_id=120,
            message_at=message_at,
            criterion="A2",
            cause="K-modele",
            severity=severity,
            verification="unverified",
            description="Total faux.",
            evidence="La sortie donne 98.",
            action="Calculer par le code.",
            origin="audit",
            status="to_triage",
            issue_id=issue_id,
            grouped_by=grouped_by,
        )
        session.add(finding)
        session.flush()
        return finding.id


def answering(mocker, grouping: dict):
    """Stands for the grouping model: answers `grouping`, and keeps what it was shown."""
    shown = {}

    def ask(prompt, model, answer, work, minutes):
        shown["model"] = model
        shown["files"] = {path.name: path.read_text() for path in work.iterdir()}
        return answer.model_validate(grouping)

    mocker.patch("web.audit_weekly.audit_run.ask", ask)
    return shown


def placed() -> dict[int, tuple]:
    """For each finding: the code of its issue and its status."""
    with get_db() as session:
        rows = session.execute(
            select(AuditFinding.id, AuditIssue.code, AuditFinding.status).outerjoin(
                AuditIssue, AuditIssue.id == AuditFinding.issue_id
            )
        )
        return {finding: (code, status) for finding, code, status in rows}


def new(title="Totaux recopiés à la main", **changes) -> dict:
    return {
        "id": "N1",
        "title": title,
        "theme": "Chiffres",
        "criteria": ["A2"],
        "signature": "s",
        "action": "Plan.",
        **changes,
    }


def test_findings_left_alone_join_a_known_issue_or_a_new_one_under_its_theme(mocker):
    make_issue("S3", status="watched")
    first, second, third, lonely = (make_finding() for _ in range(4))
    shown = answering(
        mocker,
        {
            "new_problems": [new()],
            "assignments": [
                {"finding": first, "problem": "S3"},
                {"finding": second, "problem": "N1"},
                {"finding": third, "problem": "N1"},
                {"finding": lonely, "problem": None},
            ],
        },
    )

    counts = audit_weekly.group()

    assert counts == {"alone": 4, "new_issues": 1, "grouped": 3}
    assert placed() == {
        first: ("S3", "watched"),
        second: ("S4", "to_triage"),
        third: ("S4", "to_triage"),
        lonely: (None, "to_triage"),
    }
    with get_db() as session:
        created = session.scalar(select(AuditIssue).where(AuditIssue.code == "S4"))
        assert (created.title, created.theme, created.status) == ("Totaux recopiés à la main", "Chiffres", "to_triage")
    assert shown["model"] == Policy().grouper_model
    assert set(shown["files"]) == {"incidents.json", "problemes.json", "themes.json"}
    assert '"Chiffres"' in shown["files"]["themes.json"]


@pytest.mark.parametrize(("severity", "created"), [("MINEUR", False), ("GRAVE", True)])
def test_a_new_issue_needs_two_findings_or_a_serious_one(mocker, severity, created):
    only = make_finding(severity=severity)
    answering(mocker, {"new_problems": [new()], "assignments": [{"finding": only, "problem": "N1"}]})

    audit_weekly.group()

    assert placed() == {only: ("S1" if created else None, "to_triage")}


def test_a_finding_an_admin_placed_or_took_out_is_left_where_it_is(mocker):
    issue = make_issue("S3")
    in_issue, taken_out, free = (
        make_finding(issue_id=issue),
        make_finding(grouped_by="admin@example.org"),
        make_finding(),
    )
    make_issue("S5")
    shown = answering(
        mocker,
        {
            "assignments": [
                {"finding": in_issue, "problem": "S5"},
                {"finding": taken_out, "problem": "S5"},
                {"finding": free, "problem": "S5"},
            ]
        },
    )

    audit_weekly.group()

    assert placed() == {in_issue: ("S3", "to_triage"), taken_out: (None, "to_triage"), free: ("S5", "to_triage")}
    assert f'"finding": {free}' in shown["files"]["incidents.json"]
    assert f'"finding": {taken_out}' not in shown["files"]["incidents.json"]


@pytest.mark.parametrize(("severity", "status"), [("MINEUR", "ignored"), ("GRAVE", "to_triage")])
def test_a_finding_grouped_into_an_ignored_issue_is_silenced_unless_it_is_serious(mocker, severity, status):
    make_issue("S3", status="ignored")
    finding = make_finding(severity=severity)
    answering(mocker, {"assignments": [{"finding": finding, "problem": "S3"}]})

    audit_weekly.group()

    assert placed() == {finding: ("S3", status)}


def test_a_grouping_that_fails_leaves_the_findings_alone(mocker):
    finding = make_finding()
    mocker.patch("web.audit_weekly.audit_run.ask", side_effect=subprocess.TimeoutExpired("claude", 1))

    assert audit_weekly.group() == {"alone": 1, "failed_groupings": 1}
    assert placed() == {finding: (None, "to_triage")}


def test_a_title_the_model_wrote_is_masked_before_it_is_kept(mocker):
    first, second = make_finding(), make_finding()
    answering(
        mocker,
        {
            "new_problems": [new(title="Écrire à prenom.nom@example.org pour les totaux")],
            "assignments": [{"finding": first, "problem": "N1"}, {"finding": second, "problem": "N1"}],
        },
    )

    audit_weekly.group()

    with get_db() as session:
        assert "example.org" not in session.scalar(select(AuditIssue.title))


def make_week(conversations: dict[str, list[str]]) -> dict[str, list[int]]:
    """A nightly run closed yesterday over these conversations, each given as the types of its messages."""
    then = utcnow() - timedelta(days=1)
    ids = {}
    with get_db() as session:
        session.add(
            AuditCriterion(
                code="A2", family="A", definition="Donnée mal reportée", detection="lecture", status="active"
            )
        )
        for name, kinds in conversations.items():
            session.add(
                Conversation(id=name, user_id=f"{name}@example.org", title=name, created_at=then, updated_at=then)
            )
            session.flush()
            messages = [
                Message(
                    conversation_id=name, type=kind.split(":")[0], role=kind.split(":")[0], content=kind, timestamp=then
                )
                for kind in kinds
            ]
            session.add_all(messages)
            session.flush()
            ids[name] = [m.id for m in messages]
        last = max(i for mine in ids.values() for i in mine)
        session.add(AuditRun(kind="daily", status="closed", after_message_id=0, last_message_id=last, finished_at=then))
    return ids


WORK = ["user", "tool_use", "tool_use", "tool_use", "assistant"]


def test_the_second_look_only_draws_from_substantial_conversations_without_a_serious_finding():
    ids = make_week({
        "quiet": WORK,
        "short": ["user", "assistant"],
        "flagged": WORK,
        "published": [*WORK, "tool_use:publish_dashboard"],
    })
    with get_db() as session:
        run = session.scalar(select(AuditRun))
        session.add(
            AuditFinding(
                run_id=run.id,
                conversation_id="flagged",
                message_id=ids["flagged"][-1],
                criterion="A2",
                cause="K-modele",
                severity="GRAVE",
                verification="confirmed",
                description="d",
                evidence="e",
                action="a",
                origin="audit",
                status="to_triage",
            )  # fmt: skip
        )
        windows = audit_weekly.week(session)

    pool = audit_weekly.candidates(audit_run.database_rows, windows)

    assert {c["id"]: c["aimed"] for c in pool} == {"quiet": False, "published": True}


@pytest.mark.parametrize(
    ("kind", "severity", "expected"),
    [
        ("reports", "GRAVE", {"aaa": True}),
        ("reports", "MOYEN", {"aaa": True}),
        ("daily", "GRAVE", {}),
        ("daily", "MOYEN", {"aaa": False}),
    ],
)
def test_what_the_audit_of_a_report_found_does_not_hide_that_the_night_missed_it(kind, severity, expected):
    """The auditor of the night dismissed a detection on Z9: only its own finding on Z9 takes the aim away."""
    ids = make_week({"aaa": WORK})
    with get_db() as session:
        session.add(
            AuditCriterion(
                code="Z9",
                family="Z",
                definition="d",
                detection="regex",
                pattern="^assistant$",
                message_types=["assistant"],
                status="active",
            )
        )
        windows = audit_weekly.week(session)
        run = AuditRun(kind=kind, status="closed", after_message_id=0, last_message_id=ids["aaa"][-1])
        session.add(run)
        session.flush()
        found = audit.Finding(
            conversation_id="aaa",
            message_id=ids["aaa"][-1],
            criterion="Z9",
            cause="K-modele",
            severity=severity,
            description="d",
            evidence="e",
            action="a",
        )
        session.add(audit_run.new_finding(run, found, None, None, None))

    pool = audit_weekly.candidates(audit_run.database_rows, windows)

    assert {c["id"]: c["aimed"] for c in pool} == expected


def test_the_sample_is_two_thirds_random_and_one_third_aimed():
    pool = [{"id": f"c{n}", "aimed": n >= 20} for n in range(30)]

    drawn, aimed = audit_weekly.sample(pool, Policy(second_look_conversations=12), random.Random(1))

    assert (len(drawn), len(aimed)) == (8, 4)
    assert all(c["aimed"] for c in aimed if c not in drawn)
    assert not {c["id"] for c in drawn} & {c["id"] for c in aimed}


def test_a_small_pool_is_read_again_whole():
    pool = [{"id": "c1", "aimed": False}, {"id": "c2", "aimed": False}]

    drawn, aimed = audit_weekly.sample(pool, Policy(), random.Random(1))

    assert sorted(c["id"] for c in drawn + aimed) == ["c1", "c2"]


def test_the_week_groups_what_is_alone_then_records_what_a_second_reading_adds(mocker):
    ids = make_week({"aaa": WORK, "bbb": WORK})
    answer = ids["aaa"][-1]
    asked = []

    def ask(prompt, model, kind, work, minutes):
        asked.append((kind.__name__, model))
        if kind is audit_run.Checks:
            return kind(
                checks=[{"key": f"aaa:{answer}:A2", "status": "confirmé", "severity": "GRAVE", "correction": "96."}]
            )
        found = {
            "conversation_id": "aaa", "message_id": answer, "criterion": "A2", "cause": "K-modele", "severity": "GRAVE",
            "description": "Total faux.", "evidence": "e", "action": "a",
        }  # fmt: skip
        return kind(verdicts=[], findings=[found], off_grid=[])

    mocker.patch("web.audit_run.ask", ask)
    posted = mocker.patch("web.audit_weekly.alerts.notify_alert_channel")
    policy = Policy()

    run = audit_weekly.weekly(policy, seed=1)

    assert asked == [("AuditOutput", policy.verifier_model), ("Checks", policy.auditor_model)]
    look = run.stats["second_look"]
    assert sorted(look["random"] + look["aimed"]) == ["aaa", "bbb"]
    assert (look["recorded"], look["conversations_with_a_serious_miss"]) == (1, ["aaa"])
    with get_db() as session:
        stored = session.scalar(select(AuditFinding))
        assert (stored.origin, stored.severity, stored.verification, stored.run_id) == (
            "second_look",
            "GRAVE",
            "confirmed",
            run.id,
        )
        assert session.get(AuditRun, run.id).status == "closed"
    assert "Second regard : 2 conversations relues, 1 GRAVE en plus." in posted.call_args.args[0]
    assert audit_run.watermark() == max(i for mine in ids.values() for i in mine)


def test_the_second_look_judges_what_a_fork_added_and_reads_what_it_copied_as_context(mocker):
    ids = make_week({"parent": ["user"], "fork": ["user", "assistant", *WORK]})
    copied, added = ids["fork"][:2], ids["fork"][2]
    with get_db() as session:
        session.get(Conversation, "fork").forked_from = "parent"
        for message_id in copied:
            session.get(Message, message_id).timestamp -= timedelta(hours=1)
    shown = {}

    def ask(prompt, model, kind, work, minutes):
        shown["transcript"] = (work / "tx" / "fork.md").read_text()
        return kind(verdicts=[], findings=[], off_grid=[])

    mocker.patch("web.audit_run.ask", ask)
    mocker.patch("web.audit_weekly.alerts.notify_alert_channel")

    audit_weekly.weekly(Policy(), seed=1)

    context, judged = shown["transcript"].split("## Messages à auditer")
    assert [(f"[{i}]" in context, f"[{i} " in judged) for i in copied] == [(True, False)] * 2
    assert f"[{added} " in judged


def test_a_second_look_that_fails_does_not_stop_the_week(mocker):
    make_week({"aaa": WORK})
    mocker.patch("web.audit_run.ask", side_effect=subprocess.TimeoutExpired("claude", 1))
    mocker.patch("web.audit_weekly.alerts.notify_alert_channel")

    run = audit_weekly.weekly(Policy(attempts_per_batch=1), seed=1)

    assert (run.status, run.stats["second_look"]) == ("closed", {"failed": True})


def make_pass(started_at, status="closed") -> None:
    with get_db() as session:
        session.add(
            AuditRun(kind="weekly", status=status, after_message_id=0, last_message_id=0, started_at=started_at)
        )


def test_a_pass_held_back_says_it_once_a_week_and_stays_to_do_until_it_runs(mocker):
    make_week({"aaa": WORK})
    ask = mocker.patch("web.audit_run.ask", side_effect=ValueError("model call failed"))
    posted = mocker.patch("web.audit_weekly.alerts.notify_alert_channel")
    client = fakeredis.FakeRedis()
    mocker.patch("web.audit_weekly.redis.Redis.from_url", return_value=client)
    now = mocker.patch("web.audit_weekly.utcnow", return_value=MONDAY)
    hold = mocker.patch(
        "web.audit_weekly.engine_limits.background_hold", return_value="usage de Claude élevé (semaine à 78 %)"
    )

    for days in (0, 1, 6):
        now.return_value = MONDAY + timedelta(days=days)
        assert audit_weekly.weekly(seed=1) is None

    ask.assert_not_called()
    posted.assert_called_once_with(
        ":warning: Audit hebdomadaire reporté à une prochaine nuit : usage de Claude élevé (semaine à 78 %)."
    )
    now.return_value = MONDAY + timedelta(days=7)
    audit_weekly.weekly(seed=1)
    assert posted.call_count == 2
    assert audit_weekly.overdue() is True

    now.side_effect = utcnow
    hold.return_value = None
    assert audit_weekly.weekly(seed=1).status == "closed"
    assert audit_weekly.overdue() is False


@pytest.mark.parametrize(
    ("last", "still_to_do"),
    [
        (None, True),
        (timedelta(minutes=-1), True),
        (timedelta(days=-4), True),
        (timedelta(0), False),
        (timedelta(hours=1), False),
    ],
    ids=["never", "just before Monday", "last Thursday", "on Monday at midnight", "this Monday"],
)
def test_the_weekly_pass_is_to_do_once_since_monday(mocker, last, still_to_do):
    mocker.patch("web.audit_weekly.utcnow", return_value=MONDAY + timedelta(hours=2))
    if last is not None:
        make_pass(MONDAY + last)

    assert audit_weekly.overdue() is still_to_do


@pytest.mark.parametrize(
    ("passes", "read"),
    [
        ([], False),
        ([(10, "closed")], True),
        ([(4, "closed")], False),
        ([(10, "closed"), (4, "running")], True),
    ],
    ids=[
        "seven days by default",
        "since a pass older than a week",
        "since a pass held until Thursday",
        "one cut short",
    ],
)
def test_a_pass_reads_what_happened_since_the_last_finished_one(mocker, passes, read):
    make_week({"aaa": WORK})
    make_observations(["bbb"])
    finished = utcnow() - timedelta(days=5 if (4, "closed") in passes else 9)
    with get_db() as session:
        for run in session.scalars(select(AuditRun)):
            run.finished_at = finished
    for days, status in passes:
        make_pass(utcnow() - timedelta(days=days), status)
    mocker.patch("web.audit_run.ask", side_effect=ValueError("model call failed"))
    mocker.patch("web.audit_weekly.alerts.notify_alert_channel")
    mocker.patch("web.audit_weekly.engine_limits.background_hold", return_value=None)

    stats = audit_weekly.weekly(seed=1).stats

    assert (stats["second_look"], stats["criteria"]) == (
        ({"failed": True}, {"observations": 1, "failed": True}) if read else ({}, {})
    )


LIMIT_REACHED = "limite d'usage de Claude atteinte"


@pytest.mark.parametrize("met", ["refused", "read"])
def test_a_pass_cut_short_keeps_what_it_did_and_finishes_a_later_night(mocker, met):
    """The hold is met at the second look: by a refused call, or read just before the step."""
    make_week({"aaa": WORK})
    make_observations(["bbb"])
    make_finding()
    client = fakeredis.FakeRedis()
    mocker.patch("web.audit_weekly.redis.Redis.from_url", return_value=client)
    posted = mocker.patch("web.audit_weekly.alerts.notify_alert_channel")
    held = {"now": True}
    asked = []

    def ask(prompt, model, kind, work, minutes):
        asked.append(kind.__name__)
        if kind is audit.AuditOutput and held["now"]:
            raise audit_run.UsageLimit("12:00 UTC")
        raise ValueError("model call failed")

    mocker.patch("web.audit_run.ask", ask)
    mocker.patch(
        "web.audit_weekly.engine_limits.background_hold",
        side_effect=lambda: LIMIT_REACHED if met == "read" and held["now"] and asked else None,
    )

    first = audit_weekly.weekly(seed=1)

    assert (first.status, first.stats) == (
        "incomplete",
        {"grouping": {"alone": 1, "failed_groupings": 1}, "limited": LIMIT_REACHED},
    )
    assert audit_weekly.overdue() is True
    with get_db() as session:
        assert audit_weekly.since(session) < utcnow() - timedelta(days=6)
        begun_at = session.get(AuditRun, first.id).started_at
    if met == "refused":
        assert audit_weekly.weekly(seed=1).status == "incomplete"
    posted.assert_called_once_with(f":warning: Audit hebdomadaire reporté à une prochaine nuit : {LIMIT_REACHED}.")

    held["now"] = False
    again = audit_weekly.weekly(seed=1)

    assert again.id == first.id
    assert asked.count("Grouping") == 1
    assert audit_weekly.overdue() is False
    with get_db() as session:
        stored = session.get(AuditRun, first.id)
        assert (stored.status, stored.stats) == (
            "closed",
            {
                "grouping": {"alone": 1, "failed_groupings": 1},
                "second_look": {"failed": True},
                "criteria": {"observations": 1, "failed": True},
            },
        )
        assert audit_weekly.since(session) == stored.started_at > begun_at


@pytest.mark.parametrize(
    ("held_from", "read_until"),
    [("Grouping", timedelta(days=7)), ("AuditOutput", timedelta(days=7)), ("Candidates", timedelta(days=3))],
    ids=["before the grouping", "before the second look", "after the second look"],
)
def test_a_pass_finished_the_week_after_is_that_week_s_and_the_next_reads_on(mocker, held_from, read_until):
    """Cut short on Thursday, finished on Monday: Tuesday has no pass to do, and nothing goes unread."""
    make_week({"aaa": WORK})
    make_observations(["bbb"])
    make_finding()
    with get_db() as session:
        for run in session.scalars(select(AuditRun)):
            run.finished_at = MONDAY + timedelta(days=2)
    now = mocker.patch("web.audit_weekly.utcnow", return_value=MONDAY + timedelta(days=3))
    mocker.patch("web.audit_weekly.redis.Redis.from_url", return_value=fakeredis.FakeRedis())
    mocker.patch("web.audit_weekly.alerts.notify_alert_channel")
    mocker.patch("web.audit_weekly.engine_limits.background_hold", return_value=None)
    held = {"from": held_from}

    def ask(prompt, model, kind, work, minutes):
        if kind.__name__ == held["from"]:
            raise audit_run.UsageLimit("12:00 UTC")
        raise ValueError("model call failed")

    mocker.patch("web.audit_run.ask", ask)
    assert audit_weekly.weekly(seed=1).status == "incomplete"

    held["from"] = None
    now.return_value = MONDAY + timedelta(days=7)
    assert audit_weekly.overdue() is True
    assert audit_weekly.weekly(seed=1).status == "closed"

    now.return_value = MONDAY + timedelta(days=8)
    assert audit_weekly.overdue() is False
    with get_db() as session:
        assert audit_weekly.since(session) == MONDAY + read_until
    now.return_value = MONDAY + timedelta(days=14)
    assert audit_weekly.overdue() is True


def test_a_hold_that_redis_cannot_announce_stays_a_hold(mocker, caplog):
    make_week({"aaa": WORK})
    mocker.patch("web.audit_weekly.engine_limits.background_hold", return_value=LIMIT_REACHED)
    mocker.patch("web.audit_weekly.redis.Redis.from_url", side_effect=redis.ConnectionError("down"))
    posted = mocker.patch("web.audit_weekly.alerts.notify_alert_channel")

    assert audit_weekly.weekly(seed=1) is None

    posted.assert_not_called()
    assert "the held weekly pass is not announced" in caplog.text


def test_the_runs_page_tells_what_the_week_grouped_and_what_the_second_look_found(client, mocker):
    mocker.patch("web.config.ADMIN_USERS", ["admin@example.org"])
    stats = {
        "grouping": {"grouped": 14, "new_issues": 2},
        "second_look": {"random": ["a", "b"], "aimed": ["c"], "random_with_a_serious_miss": 1},
    }
    with get_db() as session:
        session.add(AuditRun(kind="weekly", status="closed", after_message_id=0, last_message_id=10, stats=stats))

    html = client.get("/audit/runs", headers={"X-Forwarded-Email": "admin@example.org"}).text

    assert "14 incidents regroupés, 2 problèmes nouveaux" in html
    assert "second regard : 3 conversations relues, 1 sur 2 tirées au hasard avec un incident grave manqué" in html


@pytest.mark.parametrize(
    ("said", "decided", "expected"),
    [
        ([MONDAY - timedelta(days=60)], MONDAY, ["resolved"]),
        ([MONDAY], MONDAY, ["resolved"]),
        ([MONDAY + timedelta(days=1)], MONDAY, ["to_triage"]),
        ([MONDAY - timedelta(days=60), MONDAY + timedelta(days=1)], MONDAY, ["to_triage", "to_triage"]),
        ([None], MONDAY, ["to_triage"]),
        ([MONDAY], None, ["to_triage"]),
    ],
    ids=["before", "at the same time", "after", "one before, one after", "undated finding", "undated resolution"],
)
def test_a_finding_grouped_into_a_resolved_issue_reopens_it_unless_written_before(mocker, said, decided, expected):
    make_issue("S3", status="resolved", decided_at=decided)
    grouped = [make_finding(message_at=at) for at in said]
    answering(mocker, {"assignments": [{"finding": finding, "problem": "S3"} for finding in grouped]})

    audit_weekly.group()

    assert placed() == {finding: ("S3", status) for finding, status in zip(grouped, expected, strict=True)}
    with get_db() as session:
        assert session.scalar(select(AuditIssue.status)) == expected[0]


def make_observations(conversations: list[str]) -> list[int]:
    """One off-grid observation per conversation, from a run closed yesterday, next to a grid of one criterion."""
    with get_db() as session:
        run = AuditRun(
            kind="daily",
            status="closed",
            after_message_id=0,
            last_message_id=9,
            finished_at=utcnow() - timedelta(days=1),
        )
        session.add(run)
        session.add(
            AuditCriterion(
                code="G47", family="G. Sécurité", definition="Existant", detection="lecture", status="active"
            )
        )
        session.flush()
        observations = [
            AuditObservation(
                run_id=run.id,
                conversation_id=c,
                symptom="Message en anglais",
                mechanism="m",
                why_serious="w",
                detection="lecture",
            )
            for c in conversations
        ]
        session.add_all(observations)
        session.flush()
        return [o.id for o in observations]


def criteria_models(mocker, candidates: list[dict], refuted_by=()):
    """Stands for the proposer and the two refuters; `refuted_by` names the refuters (0, 1) that refute everything."""
    asked = []

    def ask(prompt, model, answer, work, minutes):
        asked.append((answer.__name__, model))
        if answer is audit_weekly.Candidates:
            return answer(candidates=candidates)
        refuter = sum(name == "Refutations" for name, _ in asked) - 1
        return answer(verdicts=[{"candidate": n, "refuted": refuter in refuted_by} for n in range(len(candidates))])

    mocker.patch("web.audit_weekly.audit_run.ask", ask)
    return asked


def proposed() -> list[tuple]:
    with get_db() as session:
        rows = session.scalars(select(AuditCriterion).where(AuditCriterion.status == "proposed"))
        return [(c.code, c.family, c.definition, c.detection, c.pattern, c.personal_data) for c in rows]


def candidate(observations: list[int], **changes) -> dict:
    return {
        "family": "G",
        "definition": "Message intermédiaire en anglais",
        "detection": "lecture",
        "observations": observations,
        **changes,
    }


def test_a_defect_seen_in_two_conversations_that_survives_both_refuters_is_proposed(mocker):
    first, second = make_observations(["aaa", "bbb"])
    policy = Policy()
    asked = criteria_models(mocker, [candidate([first, second])])

    counts = audit_weekly.propose_criteria(policy)

    assert counts == {"observations": 2, "candidates": 1, "proposed": 1}
    assert proposed() == [("G48", "G. Sécurité", "Message intermédiaire en anglais", "lecture", None, True)]
    assert asked == [
        ("Candidates", policy.grouper_model),
        ("Refutations", policy.verifier_model),
        ("Refutations", policy.auditor_model),
    ]


@pytest.mark.parametrize("refuter", [0, 1])
def test_a_candidate_either_refuter_refutes_is_dropped(mocker, refuter):
    first, second = make_observations(["aaa", "bbb"])
    criteria_models(mocker, [candidate([first, second])], refuted_by={refuter})

    assert audit_weekly.propose_criteria()["proposed"] == 0
    assert proposed() == []


def test_a_defect_seen_in_one_conversation_is_not_a_criterion(mocker):
    first, second = make_observations(["aaa", "aaa"])
    asked = criteria_models(mocker, [candidate([first, second])])

    assert audit_weekly.propose_criteria() == {"observations": 2, "candidates": 0, "proposed": 0}
    assert [name for name, _ in asked] == ["Candidates"]


@pytest.mark.parametrize(("pattern", "kept"), [(r"(?i)\bthe\b.*\bis\b", True), ("(unclosed", False)])
def test_a_pattern_a_model_wrote_is_kept_only_if_it_is_one(mocker, pattern, kept):
    first, second = make_observations(["aaa", "bbb"])
    criteria_models(mocker, [candidate([first, second], detection="regex", pattern=pattern)])

    audit_weekly.propose_criteria()

    ((_, _, _, detection, stored, _),) = proposed()
    assert (detection, stored) == (("regex", pattern) if kept else ("lecture", None))
