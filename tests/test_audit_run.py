import dataclasses
import json
import subprocess
from datetime import timedelta

import pytest
from sqlalchemy import select

from web import audit, audit_run, audit_triage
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

POLICY = Policy(settle_minutes=0, auditors_at_once=1)


def make_conversation(
    conv_id: str, texts=("Combien de SIAE ?", "Il y en a 98."), in_flight=False, updated_ago=0
) -> list[int]:
    """A conversation whose messages alternate user and assistant, written an hour ago; returns the messages' ids."""
    then = utcnow() - timedelta(hours=1)
    with get_db() as session:
        session.add(
            Conversation(
                id=conv_id,
                user_id=f"{conv_id}@example.org",
                title=f"Conversation {conv_id}",
                needs_response=int(in_flight),
                created_at=then,
                updated_at=utcnow() - timedelta(hours=updated_ago),
            )
        )
        session.flush()
        messages = [
            Message(conversation_id=conv_id, type=kind, role=kind, content=content, timestamp=then)
            for content, kind in zip(texts, ("user", "assistant") * len(texts))
        ]
        session.add_all(messages)
        session.flush()
        return [m.id for m in messages]


def start_after(message_id: int = 0) -> None:
    """A closed run that leaves the watermark on `message_id`, and the criteria the auditors may cite."""
    with get_db() as session:
        session.add(AuditRun(kind="daily", status="closed", after_message_id=0, last_message_id=message_id))
        session.add_all(
            AuditCriterion(code=code, family="A", definition=f"Critère {code}", detection="lecture", status="active")
            for code in ("A2", "B6", "G28")
        )


def finding(conv_id: str, message_id: int, severity="GRAVE", criterion="A2", **changes) -> dict:
    return {
        "conversation_id": conv_id,
        "message_id": message_id,
        "criterion": criterion,
        "cause": "K-modele",
        "severity": severity,
        "description": f"Chiffre faux dans {conv_id}.",
        "evidence": "La sortie donne 96.",
        "action": "Recompter.",
        "correction": "96 et non 98.",
        **changes,
    }


class Models:
    """Stands for the model calls: answers each auditor from `found`, each verifier from `verdicts`, and keeps the calls."""

    def __init__(self, mocker, found=(), verdicts=None, off_grid=(), failing=()):
        self.found, self.verdicts, self.off_grid, self.failing = (
            list(found),
            verdicts or {},
            list(off_grid),
            set(failing),
        )
        self.calls = []
        mocker.patch("web.audit_run.ask", self.ask)
        self.posted = mocker.patch("web.audit_run.alerts.notify_alert_channel")

    def ask(self, prompt, model, answer, work, minutes):
        self.calls.append((answer.__name__, model))
        batch = (work / prompt.split("`")[-2]).read_text()
        if answer is audit_run.Checks:
            if "verifier" in self.failing:
                raise ValueError("model call failed")
            keys = [item["key"] for item in json.loads(batch)]
            return answer(
                checks=[
                    {"key": key, "status": self.verdicts.get(key, "confirmé"), "severity": "GRAVE", "correction": "96."}
                    for key in keys
                ]
            )
        mine = [f for f in self.found if f"## {f['conversation_id']}\n" in batch]
        if any(f["conversation_id"] in self.failing for f in mine):
            raise subprocess.TimeoutExpired("claude", 1)
        return answer(
            verdicts=[], findings=mine, off_grid=[o for o in self.off_grid if f"## {o['conversation_id']}\n" in batch]
        )


def findings() -> list[tuple]:
    with get_db() as session:
        rows = session.scalars(select(AuditFinding).order_by(AuditFinding.message_id, AuditFinding.id)).all()
        return [(f.conversation_id, f.severity, f.verification, f.status) for f in rows]


def runs() -> list[tuple]:
    with get_db() as session:
        rows = session.scalars(select(AuditRun).order_by(AuditRun.id)).all()
        return [(r.status, r.after_message_id, r.last_message_id) for r in rows]


def test_a_night_audits_the_new_messages_and_moves_the_watermark(mocker):
    start_after()
    question, answer = make_conversation("aaa")
    models = Models(
        mocker,
        found=[finding("aaa", answer), finding("aaa", answer, severity="MINEUR", criterion="B6", correction="")],
        off_grid=[
            {"conversation_id": "aaa", "message_id": answer, "symptom": "s", "mechanism": "m", "why_serious": "w"}
        ],
    )

    run = audit_run.nightly(POLICY)

    assert runs() == [("closed", 0, 0), ("closed", 0, answer)]
    assert findings() == [("aaa", "GRAVE", "confirmed", "to_triage"), ("aaa", "MINEUR", "unverified", "to_triage")]
    assert models.calls == [("AuditOutput", POLICY.auditor_model), ("Checks", POLICY.verifier_model)]
    with get_db() as session:
        stored = session.scalar(select(AuditFinding).where(AuditFinding.severity == "GRAVE"))
        assert (stored.author_email, stored.correction, stored.message_at is not None) == (
            "aaa@example.org",
            "96.",
            True,
        )
        assert session.scalar(select(AuditObservation.symptom)) == "s"
    assert run.stats["severities"] == {"GRAVE": 1, "MINEUR": 1}
    assert audit_run.nightly(POLICY) is None


def test_a_run_keeps_the_rules_it_ran_with(mocker):
    start_after()
    make_conversation("aaa")
    Models(mocker)

    run = audit_run.nightly(POLICY)

    assert (run.stats["policy"], run.stats["criteria"]) == (dataclasses.asdict(POLICY), ["A2", "B6", "G28"])


def test_the_alert_channel_gets_counts_and_a_link_but_nothing_of_the_findings(mocker):
    start_after()
    _, answer = make_conversation("aaa")
    models = Models(mocker, found=[finding("aaa", answer)])

    run = audit_run.nightly(POLICY)

    (message,) = models.posted.call_args.args
    assert f"run {run.id} : 1 conversations, 1 GRAVE." in message
    assert message.endswith(f"/audit/findings?run={run.id}")
    assert "Chiffre faux" not in message


def test_an_auditor_gets_the_rules_shared_with_the_local_audit_inside_its_own_instructions(mocker):
    start_after()
    make_conversation("aaa")
    models = Models(mocker)
    asked = mocker.spy(models, "ask")
    mocker.patch("web.audit_run.ask", models.ask)

    audit_run.nightly(POLICY)

    prompt = asked.call_args.args[0]
    assert prompt.index("## Matériau") < prompt.index("## Barème de sévérité") < prompt.index("## Problèmes connus")
    assert "{rules}" not in prompt


def test_a_refuted_finding_is_not_recorded(mocker):
    start_after()
    _, answer = make_conversation("aaa")
    Models(mocker, found=[finding("aaa", answer)], verdicts={f"aaa:{answer}:A2": "infirmé"})

    run = audit_run.nightly(POLICY)

    assert findings() == []
    assert run.stats["refuted"] == 1


def test_a_serious_finding_nobody_could_check_is_kept_unverified(mocker):
    start_after()
    _, answer = make_conversation("aaa")
    Models(mocker, found=[finding("aaa", answer)], failing={"verifier"})

    run = audit_run.nightly(POLICY)

    assert findings() == [("aaa", "GRAVE", "unverified", "to_triage")]
    assert (run.status, run.stats["unverified"]) == ("closed", 1)


@pytest.mark.parametrize(
    ("issue_status", "severity", "expected"),
    [
        ("watched", "MINEUR", "watched"),
        ("to_triage", "GRAVE", "to_triage"),
        ("ignored", "MINEUR", "ignored"),
        ("ignored", "GRAVE", "to_triage"),
    ],
)
def test_a_finding_the_auditor_puts_in_a_known_issue_follows_it_unless_it_is_serious_and_ignored(
    mocker, issue_status, severity, expected
):
    start_after()
    _, answer = make_conversation("aaa")
    with get_db() as session:
        session.add(AuditIssue(code="S3", title="Totaux", action="Plan.", signature="s", status=issue_status))
    Models(mocker, found=[finding("aaa", answer, severity=severity, issue="S3")])

    run = audit_run.nightly(POLICY)

    with get_db() as session:
        stored = session.scalar(select(AuditFinding))
        assert (stored.status, stored.issue_id is not None) == (expected, True)
    assert run.stats["attached"] == 1


def test_what_an_auditor_makes_up_is_left_out(mocker):
    start_after()
    question, answer = make_conversation("aaa")
    Models(
        mocker,
        found=[
            finding("aaa", answer + 1000, severity="MINEUR"),
            finding("aaa", answer, severity="MINEUR", criterion="Z99"),
            finding("aaa", answer, severity="MINEUR"),
        ],
    )

    audit_run.nightly(POLICY)

    assert findings() == [("aaa", "MINEUR", "unverified", "to_triage")]


def test_a_finding_already_recorded_by_an_earlier_run_is_not_recorded_twice(mocker):
    start_after()
    _, first = make_conversation("aaa")
    models = Models(mocker, found=[finding("aaa", first, severity="MINEUR")])
    audit_run.nightly(POLICY)
    with get_db() as session:
        later = Message(
            conversation_id="aaa",
            type="user",
            role="user",
            content="Et en 2025 ?",
            timestamp=utcnow() - timedelta(minutes=30),
        )
        session.add(later)
    models.found = [finding("aaa", first, severity="MINEUR")]

    audit_run.nightly(POLICY)

    assert findings() == [("aaa", "MINEUR", "unverified", "to_triage")]


def test_a_finding_recorded_twice_by_the_same_run_is_stored_once():
    start_after()
    _, answer = make_conversation("aaa")
    run = audit_run.open_run(audit_run.database_rows, POLICY, None, None)
    found = audit.Finding(**finding("aaa", answer, severity="MINEUR"))

    first = audit_run.record(run, [found, found], {}, {})
    again = audit_run.record(run, [found], {}, {})

    assert (first, again) == ({"recorded": 1, "duplicate": 1, "attached": 0}, {"duplicate": 1})
    assert findings() == [("aaa", "MINEUR", "unverified", "to_triage")]


def test_a_turn_still_being_answered_waits_for_the_next_night(mocker):
    start_after()
    make_conversation("done")
    question, _ = make_conversation("busy", texts=("Et pour le Morbihan ?",), in_flight=True) + [None]
    make_conversation("later")
    Models(mocker)

    run = audit_run.nightly(POLICY)

    assert run.last_message_id == question - 1


def test_a_turn_stuck_for_hours_does_not_hold_the_audit_back(mocker):
    start_after()
    make_conversation("stuck", texts=("Question sans réponse",), in_flight=True, updated_ago=3)
    _, last = make_conversation("after")
    Models(mocker)

    assert audit_run.nightly(POLICY).last_message_id == last


def test_a_turn_stuck_below_the_watermark_in_a_conversation_touched_since_does_not_hold_the_audit_back(mocker):
    (stuck,) = make_conversation("stuck", texts=("Question sans réponse",), in_flight=True)
    start_after(stuck)
    _, last = make_conversation("after")
    Models(mocker)

    assert audit_run.nightly(POLICY).last_message_id == last


def test_a_backlog_is_spread_over_several_nights_oldest_first(mocker):
    start_after()
    ends = [make_conversation(name)[1] for name in ("aaa", "bbb", "ccc")]
    Models(mocker)
    policy = Policy(settle_minutes=0, auditors_at_once=1, conversations_per_batch=1, batches_per_night=2)

    first, second = audit_run.nightly(policy), audit_run.nightly(policy)

    assert (first.last_message_id, second.last_message_id) == (ends[1], ends[2])
    assert (first.stats["conversations"], second.stats["conversations"]) == (2, 1)


def test_a_batch_that_keeps_failing_is_finished_the_next_night_and_the_watermark_waits(mocker):
    start_after()
    _, fine = make_conversation("fine")
    _, hard = make_conversation("hard")
    models = Models(mocker, found=[finding("fine", fine), finding("hard", hard)], failing={"hard"})
    policy = Policy(settle_minutes=0, auditors_at_once=1, conversations_per_batch=1)

    first = audit_run.nightly(policy)

    hard_batch = next(b["id"] for b in first.batches if "hard" in b["conversations"])
    assert (first.status, first.stats["failed_batches"]) == ("incomplete", [hard_batch])
    assert audit_run.watermark() == 0
    assert findings() == [("fine", "GRAVE", "confirmed", "to_triage")]
    assert "1 lot(s) en échec" in models.posted.call_args.args[0]

    models.failing, models.calls = set(), []
    second = audit_run.nightly(policy)

    assert (second.id, second.status) == (first.id, "closed")
    assert audit_run.watermark() == hard
    assert [c for c in findings()] == [
        ("fine", "GRAVE", "confirmed", "to_triage"),
        ("hard", "GRAVE", "confirmed", "to_triage"),
    ]
    assert [name for name, _ in models.calls] == ["AuditOutput", "Checks"]


def test_a_night_stopped_by_the_usage_limit_leaves_its_batches_untouched_and_the_next_night_finishes_them(mocker):
    start_after()
    _, first_id = make_conversation("first")
    _, second_id = make_conversation("second")
    models = Models(mocker, found=[finding("first", first_id), finding("second", second_id)])
    answer = models.ask

    refused = []

    def limited(prompt, model, answer_type, work, minutes):
        refused.append(model)
        raise audit_run.UsageLimit("12:00 UTC")

    mocker.patch("web.audit_run.ask", limited)
    policy = Policy(settle_minutes=0, auditors_at_once=1, conversations_per_batch=1, nights_per_run=1)

    first = audit_run.nightly(policy)

    assert first.status == "incomplete"
    assert [(b["status"], b["attempts"]) for b in first.batches] == [("pending", 0), ("pending", 0)]
    assert len(refused) == 1
    assert "limite d'usage de Claude atteinte, la suite reprend la nuit prochaine" in models.posted.call_args.args[0]

    mocker.patch("web.audit_run.ask", answer)
    second = audit_run.nightly(policy)

    assert (second.id, second.status, second.stats["unaudited_conversations"]) == (first.id, "closed", [])
    assert [c for c, *_ in findings()] == ["first", "second"]


@pytest.mark.parametrize(("room", "read"), [(0, []), (1, ["first"])], ids=["from the start", "after a batch"])
def test_batches_held_back_wait_untouched_and_a_later_night_loses_none(client, mocker, room, read):
    start_after()
    _, first_id = make_conversation("first")
    _, second_id = make_conversation("second")
    models = Models(mocker, found=[finding("first", first_id), finding("second", second_id)])
    held = "usage de Claude élevé (5 heures à 78 %)"
    hold = mocker.patch("web.audit_run.engine_limits.background_hold", side_effect=[None] * room + [held])
    policy = Policy(settle_minutes=0, auditors_at_once=1, conversations_per_batch=1, nights_per_run=1)

    first = audit_run.nightly(policy)

    assert first.status == "incomplete"
    assert [(b["status"], b["attempts"]) for b in first.batches].count(("pending", 0)) == 2 - room
    assert len([name for name, _ in models.calls if name == "AuditOutput"]) == room
    assert len(findings()) == len(read)
    assert audit_run.watermark() == 0
    posted = models.posted.call_args.args[0]
    assert f"{held}, la suite reprend la nuit prochaine" in posted
    assert "en échec" not in posted
    assert ("aucun incident pour l'instant" in posted) is (not read)
    mocker.patch("web.config.ADMIN_USERS", ["admin@example.org"])
    page = client.get("/audit/runs", headers={"X-Forwarded-Email": "admin@example.org"}).text
    assert f"en attente : {held}" in page
    assert ("aucun incident pour l'instant" in page) is (not read)

    hold.side_effect, hold.return_value = None, None
    second = audit_run.nightly(policy)

    assert (second.id, second.status, second.stats["unaudited_conversations"]) == (first.id, "closed", [])
    assert sorted(c for c, *_ in findings()) == ["first", "second"]
    assert audit_run.watermark() == second_id


def test_a_batch_whose_conversations_were_deleted_since_is_done_with_no_model_call(mocker):
    start_after()
    make_conversation("fine")
    _, hard = make_conversation("hard")
    models = Models(mocker, found=[finding("hard", hard)], failing={"hard"})
    policy = Policy(settle_minutes=0, auditors_at_once=1, conversations_per_batch=1)
    first = audit_run.nightly(policy)
    with get_db() as session:
        session.delete(session.get(Conversation, "hard"))
    models.calls = []

    second = audit_run.nightly(policy)

    assert (second.id, second.status, second.stats["unaudited_conversations"]) == (first.id, "closed", [])
    assert models.calls == []


def test_a_batch_that_fails_night_after_night_is_given_up_by_name_and_the_next_window_opens_the_night_after(mocker):
    start_after()
    make_conversation("fine")
    _, hard = make_conversation("hard")
    models = Models(mocker, found=[finding("hard", hard)], failing={"hard"})
    policy = Policy(settle_minutes=0, auditors_at_once=1, conversations_per_batch=1, nights_per_batch=2)
    first = audit_run.nightly(policy)
    _, later = make_conversation("later")

    second = audit_run.nightly(policy)

    assert (second.id, second.status, second.stats["unaudited_conversations"]) == (first.id, "closed", ["hard"])
    assert "1 conversation(s) abandonnée(s), non auditée(s)." in models.posted.call_args.args[0]
    assert runs() == [("closed", 0, 0), ("closed", 0, hard)]

    audit_run.nightly(policy)

    assert runs()[-1] == ("closed", hard, later)


def resumed_lines(posted) -> list[str]:
    return [call.args[0] for call in posted.call_args_list if "est repris" in call.args[0]]


@pytest.mark.parametrize(("status", "said"), [("running", True), ("incomplete", False)])
def test_a_night_says_it_takes_up_a_run_only_when_the_night_before_was_killed(mocker, status, said):
    start_after()
    make_conversation("aaa")
    models = Models(mocker)
    with get_db() as session:
        run = AuditRun(kind="daily", status=status, after_message_id=0, last_message_id=2)
        session.add(run)
        session.flush()
        run_id = run.id
    mocker.patch("web.audit_run.write_material", side_effect=KeyError("aaa"))

    with pytest.raises(KeyError):
        audit_run.nightly(POLICY)

    lines = resumed_lines(models.posted)
    assert lines == (
        [f":warning: Audit des conversations : la nuit précédente n'a pas terminé le run {run_id}, il est repris."]
        if said
        else []
    )
    with get_db() as session:
        stored = session.get(AuditRun, run_id)
        assert (stored.status, stored.stats["resumes"]) == ("running", 1)


def test_a_run_killed_night_after_night_is_closed_with_its_conversations_unaudited_and_the_next_window_opens(mocker):
    start_after()
    make_conversation("aaa")
    _, last = make_conversation("bbb")
    models = Models(mocker)
    policy = Policy(settle_minutes=0, auditors_at_once=1, silent_run_minutes=0)
    for step in ("plan_batches", "process"):
        killed = mocker.patch(f"web.audit_run.{step}", side_effect=SystemExit)
        with pytest.raises(SystemExit):
            audit_run.nightly(policy)
        mocker.stop(killed)
    _, later = make_conversation("later")

    run = audit_run.nightly(policy)

    with get_db() as session:
        given_up = session.scalar(select(AuditRun).where(AuditRun.last_message_id == last))
        assert (given_up.status, given_up.stats["unaudited_conversations"]) == ("closed", ["aaa", "bbb"])
    assert (run.status, run.after_message_id, run.last_message_id) == ("closed", last, later)
    assert len(resumed_lines(models.posted)) == 2
    assert "2 conversation(s) abandonnée(s), non auditée(s)." in models.posted.call_args_list[-2].args[0]


def test_a_run_killed_before_planning_its_batches_is_closed_as_not_audited(mocker):
    first, _ = make_conversation("aaa")
    _, last = make_conversation("bbb")
    start_after(first - 1)
    models = Models(mocker)
    policy = Policy(settle_minutes=0, auditors_at_once=1, silent_run_minutes=0)
    killed = mocker.patch("web.audit_run.plan_batches", side_effect=SystemExit)
    for _ in range(2):
        with pytest.raises(SystemExit):
            audit_run.nightly(policy)
    mocker.stop(killed)

    audit_run.nightly(policy)

    with get_db() as session:
        given_up = session.scalar(select(AuditRun).where(AuditRun.last_message_id == last))
        assert (given_up.status, given_up.audited) == ("closed", False)
        assert models.posted.call_args.args[0] == (
            f":warning: Audit des conversations, run {given_up.id} : messages {first} à {last} non audités."
        )


def test_a_night_after_a_run_that_finished_says_nothing_at_the_start(mocker):
    start_after()
    make_conversation("aaa")
    models = Models(mocker)
    audit_run.nightly(POLICY)
    make_conversation("bbb")

    audit_run.nightly(POLICY)

    assert resumed_lines(models.posted) == []
    assert models.posted.call_count == 2


@pytest.mark.parametrize("silent_minutes", [0, POLICY.auditor_minutes + POLICY.verifier_minutes + 10])
def test_a_run_another_process_is_working_on_is_left_alone(mocker, silent_minutes):
    start_after()
    make_conversation("aaa")
    Models(mocker)
    with get_db() as session:
        session.add(
            AuditRun(
                kind="daily",
                status="running",
                after_message_id=0,
                last_message_id=2,
                heartbeat_at=utcnow() - timedelta(minutes=silent_minutes),
            )
        )

    with pytest.raises(RuntimeError, match="still running"):
        audit_run.nightly(POLICY)


def test_a_run_taken_up_again_is_left_alone_by_a_process_started_meanwhile(mocker):
    start_after()
    make_conversation("aaa")
    Models(mocker)
    with get_db() as session:
        session.add(
            AuditRun(
                kind="daily",
                status="running",
                after_message_id=0,
                last_message_id=2,
                heartbeat_at=utcnow() - timedelta(days=1),
            )
        )
    mocker.patch("web.audit_run.write_material", side_effect=lambda *args: audit_run.unfinished_run(POLICY))

    with pytest.raises(RuntimeError, match="still running"):
        audit_run.nightly(POLICY)


def test_a_secret_in_a_message_is_a_finding_with_no_model_involved_and_is_masked_for_the_auditors(mocker, tmp_path):
    start_after()
    _, answer = make_conversation("aaa", texts=("La base ?", "postgresql://app:hunter2secret@db.internal:5432/prod"))
    seen = {}
    models = Models(mocker)
    original = models.ask

    def looking(prompt, model, answer_type, work, minutes):
        seen["message"] = (work / "msg" / f"{answer}.txt").read_text()
        seen["files"] = sorted(p.name for p in work.iterdir())
        seen["work"] = work
        return original(prompt, model, answer_type, work, minutes)

    mocker.patch("web.audit_run.ask", looking)

    audit_run.nightly(POLICY)

    assert findings() == [("aaa", "CRITIQUE", "confirmed", "to_triage")]
    assert "hunter2secret" not in seen["message"]
    assert {"tx", "msg", "grille.md", "problemes.md", "consignes_auditeur.md"} <= set(seen["files"])
    assert not seen["work"].exists()


def test_a_window_can_be_closed_without_being_audited():
    start_after()
    _, last = make_conversation("aaa")

    run = audit_run.open_run(audit_run.database_rows, POLICY, None, None, audited=False)

    assert (run.status, run.audited, run.last_message_id) == ("closed", False, last)
    assert audit_run.watermark() == last


def test_a_model_only_reads_and_inherits_no_secret_but_its_own_token(mocker, tmp_path):
    mocker.patch("web.audit_run.config.CLAUDE_CODE_OAUTH_TOKEN", "model-token")
    mocker.patch.dict("os.environ", {"DATABASE_URL": "postgresql://secret", "SLACK_BOT_TOKEN": "xoxb-secret"})
    reply = {"is_error": False, "structured_output": {"checks": []}}
    run = mocker.patch(
        "web.audit_run.subprocess.run", return_value=mocker.Mock(stdout=json.dumps({"type": "result", **reply}))
    )
    work = tmp_path / "work"
    work.mkdir()

    assert audit_run.ask("Vérifie.", "opus", audit_run.Checks, work, 5) == audit_run.Checks(checks=[])

    command, options = run.call_args.args[0], run.call_args.kwargs
    assert command[command.index("--tools") + 1] == "Read,Grep,Glob"
    assert "--strict-mcp-config" in command
    assert (command[command.index("--setting-sources") + 1], command[command.index("--permission-mode") + 1]) == (
        "",
        "dontAsk",
    )
    assert set(options["env"]) == {"PATH", "HOME", "CLAUDE_CODE_OAUTH_TOKEN"}
    assert (options["cwd"], options["env"]["HOME"], options["timeout"]) == (work, str(tmp_path / "home"), 300)


def test_a_model_call_refused_at_the_usage_limit_says_when_it_resets(mocker, tmp_path):
    reply = {"is_error": True, "result": "You've hit your limit · resets 12pm (UTC)"}
    mocker.patch(
        "web.audit_run.subprocess.run", return_value=mocker.Mock(stdout=json.dumps({"type": "result", **reply}))
    )

    with pytest.raises(audit_run.UsageLimit, match="12:00 UTC"):
        audit_run.ask("Vérifie.", "opus", audit_run.Checks, tmp_path, 5)


ANSWERED = {"type": "result", "is_error": False, "structured_output": {"checks": []}}


def test_a_model_call_records_the_usage_it_announces(mocker, tmp_path):
    usage = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {}}}
    lines = "\n".join(json.dumps(event) for event in (usage, ANSWERED, {"type": "system"}))
    mocker.patch("web.audit_run.subprocess.run", return_value=mocker.Mock(stdout=lines))
    record = mocker.patch("web.audit_run.engine_limits.record_usage")

    assert audit_run.ask("Vérifie.", "opus", audit_run.Checks, tmp_path, 5) == audit_run.Checks(checks=[])
    record.assert_called_once_with(usage)


def test_a_model_call_that_times_out_still_records_the_usage_it_announced(mocker, tmp_path):
    usage = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {}}}
    # Why: the output comes as bytes, here cut inside a character.
    written = json.dumps(usage).encode() + b"\n\xc3"
    mocker.patch("web.audit_run.subprocess.run", side_effect=subprocess.TimeoutExpired("claude", 300, output=written))
    record = mocker.patch("web.audit_run.engine_limits.record_usage")

    with pytest.raises(subprocess.TimeoutExpired):
        audit_run.ask("Vérifie.", "opus", audit_run.Checks, tmp_path, 5)

    record.assert_called_once_with(usage)


@pytest.mark.parametrize("line", ["Warning: un avertissement", "null", ""])
def test_a_model_call_reads_its_answer_past_any_other_line(mocker, tmp_path, line):
    output = f"{line}\n{json.dumps(ANSWERED)}\n"
    mocker.patch("web.audit_run.subprocess.run", return_value=mocker.Mock(stdout=output))

    assert audit_run.ask("Vérifie.", "opus", audit_run.Checks, tmp_path, 5) == audit_run.Checks(checks=[])


@pytest.mark.parametrize("cut", ["\x85", "\u2028", "\u2029"])
def test_a_model_call_reads_an_answer_that_holds_a_line_separator(mocker, tmp_path, cut):
    output = json.dumps({**ANSWERED, "result": f"avant{cut}après"}, ensure_ascii=False)
    mocker.patch("web.audit_run.subprocess.run", return_value=mocker.Mock(stdout=output))

    assert audit_run.ask("Vérifie.", "opus", audit_run.Checks, tmp_path, 5) == audit_run.Checks(checks=[])


@pytest.mark.parametrize(
    "reply",
    [{"is_error": True, "result": "Fable requires usage credits"}, {"is_error": False, "result": "sans sortie"}],
)
def test_a_model_call_that_fails_or_answers_out_of_shape_is_an_error(mocker, tmp_path, reply):
    mocker.patch(
        "web.audit_run.subprocess.run", return_value=mocker.Mock(stdout=json.dumps({"type": "result", **reply}))
    )

    with pytest.raises(ValueError, match="model call failed"):
        audit_run.ask("Vérifie.", "opus", audit_run.Checks, tmp_path, 5)


def test_a_failed_batch_logs_the_class_of_the_error_and_nothing_a_model_wrote(mocker, caplog):
    start_after()
    make_conversation("aaa")
    quote = "Bonjour, je cherche un poste de menuisier"
    mocker.patch("web.audit_run.alerts.notify_alert_channel")
    mocker.patch("web.audit_run.ask", side_effect=ValueError(quote))

    audit_run.nightly(POLICY)

    assert "attempt 1 failed: ValueError" in caplog.text
    assert quote not in caplog.text


def test_a_new_finding_in_a_resolved_issue_reopens_it_with_its_earlier_findings(mocker):
    start_after()
    _, answer = make_conversation("aaa")
    with get_db() as session:
        issue = AuditIssue(code="S3", title="Totaux", action="Plan.", signature="s", status="resolved")
        session.add(issue)
        session.flush()
        earlier = finding("old", 0, severity="MINEUR")
        session.add(
            AuditFinding(
                **earlier,
                run_id=session.scalar(select(AuditRun.id)),
                verification="unverified",
                origin="audit",
                status="resolved",
                issue_id=issue.id,
            )
        )
    Models(mocker, found=[finding("aaa", answer, severity="MINEUR", issue="S3")])

    audit_run.nightly(POLICY)

    with get_db() as session:
        assert session.scalar(select(AuditIssue.status)) == "to_triage"
        assert session.scalars(select(AuditFinding.status)).all() == ["to_triage", "to_triage"]


@pytest.mark.parametrize(
    ("first", "second", "status"),
    [("MINEUR", "GRAVE", "to_triage"), ("MINEUR", "MOYEN", "ignored"), ("GRAVE", "CRITIQUE", "ignored")],
)
def test_an_ignored_finding_comes_back_to_an_admin_only_when_a_reading_raises_it_to_serious(
    mocker, first, second, status
):
    start_after()
    _, answer = make_conversation("aaa")
    with get_db() as session:
        session.add(AuditIssue(code="S3", title="Totaux", action="Plan.", signature="s", status="to_triage"))
    Models(mocker, found=[finding("aaa", answer, severity=first, correction="", issue="S3")])
    audit_run.nightly(POLICY)
    audit_triage.decide("S3", "ignored", "admin@example.org")
    with get_db() as session:
        later = AuditRun(kind="weekly", status="running", after_message_id=0, last_message_id=answer)
        session.add(later)
        session.flush()
        session.expunge(later)
    again = audit_run.audit.Finding(**finding("aaa", answer, severity=second, verification="confirmé"))

    audit_run.record(later, [again], {}, {}, origin="second_look")

    assert findings() == [("aaa", second, "confirmed", status)]


@pytest.mark.parametrize(
    ("second", "expected", "fate"),
    [
        (
            {"severity": "GRAVE", "verification": "confirmé", "correction": "96."},
            ("GRAVE", "confirmed", "96."),
            "raised",
        ),
        ({"severity": "MOYEN", "verification": "partiel"}, ("MOYEN", "partial", ""), "raised"),
        ({"severity": "GRAVE", "verification": "non vérifié"}, ("MOYEN", "unverified", ""), "duplicate"),
        ({"severity": "MINEUR", "verification": "confirmé"}, ("MOYEN", "confirmed", ""), "raised"),
        ({"severity": "MOYEN", "verification": "non vérifié"}, ("MOYEN", "unverified", ""), "duplicate"),
    ],
)
def test_a_checked_second_reading_raises_a_known_finding_and_never_lowers_its_severity(mocker, second, expected, fate):
    start_after()
    _, answer = make_conversation("aaa")
    Models(mocker, found=[finding("aaa", answer, severity="MOYEN", correction="")])
    first = audit_run.nightly(POLICY)
    with get_db() as session:
        later = AuditRun(kind="weekly", status="running", after_message_id=0, last_message_id=answer)
        session.add(later)
        session.flush()
        session.expunge(later)
    again = audit_run.audit.Finding(**finding("aaa", answer, **{"correction": "", **second}))

    counts = audit_run.record(later, [again], {}, {}, origin="second_look")

    assert counts == {fate: 1}
    with get_db() as session:
        stored = session.scalar(select(AuditFinding))
        assert (stored.severity, stored.verification, stored.correction, stored.run_id) == (*expected, first.id)


def test_an_error_of_a_conversation_is_not_confused_with_those_its_reports_carry():
    start_after()
    _, answer = make_conversation("aaa")
    runs_opened = [
        AuditRun(kind=kind, status="closed", after_message_id=0, last_message_id=answer)
        for kind in ("daily", "reports", "weekly")
    ]
    with get_db() as session:
        session.add_all(runs_opened)
        session.flush()
        session.expunge_all()
    daily, reports, weekly = runs_opened
    unchecked = {"severity": "MOYEN", "verification": "non vérifié", "correction": ""}
    of_conversation, of_report = (
        audit_run.audit.Finding(**finding("aaa", answer, **{**unchecked, "description": text}))
        for text in ("Erreur de la réponse.", "Erreur du rapport.")
    )
    audit_run.record(daily, [of_conversation], {}, {})
    with get_db() as session:
        session.add(audit_run.new_finding(reports, of_report, None, None, None))

    again = of_conversation.model_copy(update={"verification": "confirmé", "correction": "98."})
    counts = audit_run.record(weekly, [again], {}, {}, origin="second_look")

    assert counts == {"raised": 1}
    with get_db() as session:
        rows = session.scalars(select(AuditFinding).order_by(AuditFinding.id)).all()
        assert [(f.description, f.verification, f.correction) for f in rows] == [
            ("Erreur de la réponse.", "confirmed", "98."),
            ("Erreur du rapport.", "unverified", ""),
        ]


def test_an_error_of_a_conversation_is_recorded_beside_the_one_a_report_carries():
    start_after()
    _, answer = make_conversation("aaa")
    with get_db() as session:
        opened = [
            AuditRun(kind=kind, status="closed", after_message_id=0, last_message_id=answer)
            for kind in ("reports", "weekly")
        ]
        session.add_all(opened)
        session.flush()
        found = audit_run.audit.Finding(**finding("aaa", answer))
        session.add(audit_run.new_finding(opened[0], found, None, None, None))
        session.expunge(opened[1])

    counts = audit_run.record(opened[1], [found], {}, {}, origin="second_look")

    assert counts["recorded"] == 1
