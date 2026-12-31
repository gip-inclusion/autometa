"""The nightly audit of reports, every model call faked."""

import json
import subprocess
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from web import audit_notify, audit_reports, audit_run, report_marks
from web.audit_run import Policy
from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import (
    AuditCriterion,
    AuditFinding,
    AuditFindingReport,
    AuditIssue,
    AuditReportRead,
    AuditRun,
    AuditSend,
    Conversation,
    Message,
    Report,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("client")]

POLICY = Policy(auditors_at_once=1, reports_per_batch=1)
PAIRS = Policy(auditors_at_once=1, reports_per_batch=2)


@pytest.fixture(autouse=True)
def grid():
    with get_db() as session:
        session.add_all(
            AuditCriterion(
                code=code, family=code[0], definition=code, detection="lecture", status="active", about_content=True
            )
            for code in ("A2", "G31")
        )


def make_conversation(*texts: str, forked_from: str | None = None) -> tuple[str, list[int]]:
    conversation = store.create_conversation(user_id="alice@example.org")
    with get_db() as session:
        messages = [
            Message(conversation_id=conversation.id, type="tool_result", role="tool", content=text, timestamp=utcnow())
            for text in texts or ("98 comptes",)
        ]
        session.add_all(messages)
        session.get(Conversation, conversation.id).forked_from = forked_from
        session.flush()
        return conversation.id, [m.id for m in messages]


def make_report(conversation_id: str | None, days_ago: float = 1, content="96 comptes.", **changes) -> int:
    report = store.create_report(title="Comptes actifs", content=content, source_conversation_id=conversation_id)
    with get_db() as session:
        stored = session.get(Report, report.id)
        stored.updated_at = utcnow() - timedelta(days=days_ago)
        for name, value in changes.items():
            setattr(stored, name, value)
    return report.id


def make_update(
    report_id: int, *before: str, version=2, command: str | list | None = None, linked=True, forked_from=None
) -> tuple[str, list[int]]:
    """A conversation that ran `command`, by default the update of a report, and got the output of an update."""
    command = command or f"python skills/save_report/scripts/save_report.py --file /tmp/a.md --report-id {report_id}"
    call = {"tool": "Bash", **({"id": "toolu_1"} if linked else {}), "input": {"command": command}}
    output = {
        **({"tool_use_id": "toolu_1"} if linked else {}),
        "output": f"Updated report {report_id} to version {version}",
    }
    conversation, messages = make_conversation(*before, json.dumps(call), json.dumps(output), forked_from=forked_from)
    with get_db() as session:
        session.get(Message, messages[-2]).type = "tool_use"
    return conversation, messages


def error(message_id: int, *report_ids: int, **changes) -> dict:
    return {
        "conversation_id": "",
        "message_id": message_id,
        "report_ids": report_ids,
        "criterion": "A2",
        "cause": "K-modele",
        "severity": "GRAVE",
        "description": "Le rapport annonce 96 comptes.",
        "evidence": "La sortie donne 98.",
        "action": "Recompter.",
        "correction": "98 et non 96.",
        **changes,
    }


class Models:
    """Stands for the model calls: answers from `found` and `untraced`, says all read but `unread`, fails on `failing`."""

    def __init__(self, mocker, found=(), status="confirmé", unread=(), failing=(), untraced=None):
        self.found, self.status, self.unread, self.failing = list(found), status, set(unread), set(failing)
        self.untraced = untraced or {}
        self.batches, self.files, self.checked = [], {}, []
        self.posted = mocker.patch("web.audit_reports.alerts.notify_alert_channel")
        mocker.patch("web.audit_run.ask", self.ask)

    def ask(self, prompt, model, answer, work, minutes):
        file = work / prompt.split("`")[-2]
        if answer is audit_run.Checks:
            if self.status is None:
                raise ValueError("model call failed")
            items = json.loads(file.read_text())
            self.checked += [item["description"] for item in items]
            return answer(
                checks=[
                    {"key": f["key"], "status": self.status, "severity": "GRAVE", "correction": f["correction"]}
                    for f in items
                ]
            )
        self.files |= {str(p.relative_to(work)): p.read_text() for p in work.rglob("*.*") if p.is_file()}
        ids = [
            int(line.split()[-1]) for line in file.read_text().splitlines() if line.startswith("## Rapport ")
        ]  # fmt: skip
        self.batches.append(ids)
        if self.failing & set(ids):
            raise subprocess.TimeoutExpired("claude", 1)
        return answer(
            read=[i for i in ids if i not in self.unread],
            findings=[f for f in self.found if set(f["report_ids"]) & set(ids)],
            untraced=[{"report_id": i, "quotes": quotes} for i, quotes in self.untraced.items()],
        )


def reads() -> dict:
    with get_db() as session:
        return {
            (r.report_id, r.report_version): (r.attempts, r.read_at is not None)
            for r in session.scalars(select(AuditReportRead))
        }


def findings(*names) -> list[tuple]:
    with get_db() as session:
        rows = session.scalars(select(AuditFinding).order_by(AuditFinding.id)).all()
        return [tuple(getattr(f, name) for name in names or ("id",)) for f in rows]


def links(*names) -> list[tuple]:
    """The reports each finding names: (report, version), after the given columns of the finding."""
    with get_db() as session:
        rows = session.execute(
            select(AuditFinding, AuditFindingReport)
            .join(AuditFindingReport, AuditFindingReport.finding_id == AuditFinding.id)
            .order_by(AuditFinding.id, AuditFindingReport.report_id, AuditFindingReport.report_version)
        ).all()
        return [(*(getattr(f, name) for name in names), link.report_id, link.report_version) for f, link in rows]


def mark(report_id: int) -> report_marks.Mark:
    return report_marks.marks([store.get_report(report_id)])[report_id]


def untraced(report_id: int, version: int = 1) -> list[str]:
    with get_db() as session:
        return session.get(AuditReportRead, (report_id, version)).untraced


def known_finding(conversation_id: str, message_id: int, **changes) -> int:
    """A finding the audit of the conversation recorded on an earlier night."""
    with get_db() as session:
        run = AuditRun(kind="daily", status="closed", after_message_id=0, last_message_id=message_id)
        session.add(run)
        session.flush()
        stored = AuditFinding(**{
            "run_id": run.id,
            "conversation_id": conversation_id,
            "message_id": message_id,
            "author_email": "alice@example.org",
            "criterion": "A2",
            "cause": "K-modele",
            "severity": "GRAVE",
            "verification": "confirmed",
            "description": "La réponse annonce 96 comptes.",
            "evidence": "La sortie donne 98.",
            "action": "Recompter.",
            "correction": "98 comptes.",
            "origin": "audit",
            "status": "to_triage",
            **changes,
        })
        session.add(stored)
        session.flush()
        return stored.id


def tell_author(conversation_id: str) -> dict:
    draft = audit_notify.notice(conversation_id)
    corrections = {f["id"]: "Il y a 98 comptes." for f in draft["findings"]}
    return draft | audit_notify.send(conversation_id, draft["kind"], draft["text"], corrections, "admin@example.org")


@pytest.mark.parametrize(
    ("reports", "batches"),
    [
        ([("a", 0)] * 5, [[0, 1, 2], [3, 4]]),
        ([("a", 0), ("b", 0), ("a", 0), ("b", 0)], [[0, 2], [1, 3]]),
        ([("a", 0), ("a", 2), ("b", 0), ("b", 1)], [[0, 2], [1], [3]]),
        ([("a", 0)] * 13 + [("a", 1)] * 3, [[0, 1, 2], [3, 4, 5], [6, 7, 8], [9, 10, 11], [12]]),
    ],
    ids=["a full conversation", "one conversation side by side", "failed ones alone and last", "too many batches"],
)
def test_a_night_plans_few_batches_of_few_reports(reports, batches):
    rows = [SimpleNamespace(id=k, source_conversation_id=c, attempts=n) for k, (c, n) in enumerate(reports)]

    assert [b["reports"] for b in audit_reports.plan(rows, Policy(reports_per_batch=3))] == batches


@pytest.mark.parametrize(
    ("places", "expected"),
    [
        ({1: "a", 2: "b", 3: "c"}, [[1], [2], [3]]),
        ({1: "a", 2: "b", 3: "a"}, [[1, 3], [2]]),
        ({1: "a", 2: "b", 3: "ab"}, [[1, 2, 3]]),
        ({1: "a", 3: "a"}, [[1, 3], [2]]),
    ],
    ids=["nothing shared", "one shared", "joined by a third", "report deleted since"],
)
@pytest.mark.parametrize("forks", [False, True], ids=["written in", "forked from"])
def test_batches_that_share_a_conversation_form_one_chain(places, expected, forks):
    shared, own = {id_: list(names) for id_, names in places.items()}, {id_: [f"own {id_}"] for id_ in places}
    material = audit_reports.Material({}, {}, *((own, shared) if forks else (shared, own)))

    chains = audit_reports.chains([{"id": f"0{id_}", "reports": [id_]} for id_ in (1, 2, 3)], material)

    assert sorted([b["reports"][0] for b in chain] for chain in chains) == expected


def test_a_batch_sees_what_the_one_before_found_in_their_conversation(mocker):
    conversation, (message,) = make_conversation()
    second, first = make_report(conversation, 2), make_report(conversation, 1)
    models = Models(mocker, found=[error(message, first)])
    answer, seen = models.ask, []

    def slow(prompt, model, kind, work, minutes):
        if kind is not audit_run.Checks:
            time.sleep(0.3)
            seen.append("aucun" not in (work / prompt.split("`")[-2]).read_text())
        return answer(prompt, model, kind, work, minutes)

    mocker.patch("web.audit_run.ask", slow)

    audit_reports.nightly(Policy(auditors_at_once=2, reports_per_batch=1))

    assert models.batches == [[first], [second]]
    assert seen == [False, True]


def test_a_night_reads_the_newest_reports_due_and_leaves_the_others_for_the_next(mocker):
    conversation, _ = make_conversation()
    oldest, middle, newest = (make_report(conversation, days) for days in (89, 5, 1))
    models = Models(mocker)
    policy = Policy(auditors_at_once=1, reports_per_batch=2, reports_per_night=2)

    first = audit_reports.nightly(policy)

    assert models.batches == [[newest, middle]]
    assert (first.kind, first.status, first.stats["read"]) == ("reports", "closed", 2)

    audit_reports.nightly(policy)

    assert models.batches == [[newest, middle], [oldest]]
    assert reads() == {(id_, 1): (1, True) for id_ in (oldest, middle, newest)}
    assert audit_reports.nightly(policy) is None


@pytest.mark.parametrize(
    "changes",
    [{"archived": 1}, {"days_ago": 91}, {"days_ago": 0}, {"source_conversation_id": "partie"}, {"source_conversation_id": None}],
    ids=["archived", "too old", "just saved", "conversation gone", "no conversation"],
)  # fmt: skip
def test_a_report_the_audit_does_not_read_costs_no_model_call(mocker, changes):
    conversation, _ = make_conversation()
    make_report(conversation, **changes)
    models = Models(mocker)

    assert audit_reports.nightly(POLICY) is None
    assert (models.batches, reads()) == ([], {})


def test_a_new_version_is_read_again(mocker):
    conversation, _ = make_conversation()
    report = make_report(conversation)
    models = Models(mocker)
    audit_reports.nightly(POLICY)
    store.update_report(report, content="98 comptes.")
    with get_db() as session:
        session.get(Report, report).updated_at = utcnow() - timedelta(hours=1)

    audit_reports.nightly(POLICY)

    assert models.batches == [[report], [report]]
    assert reads() == {(report, 1): (1, True), (report, 2): (1, True)}


def test_the_auditor_gets_the_whole_report_and_its_conversation_without_any_secret(mocker):
    long_output = "x" * 60000 + " total 98"
    conversation, (message,) = make_conversation(long_output)
    known = known_finding(conversation, message)
    report = make_report(conversation, content="ligne\n" * 9000 + "postgresql://app:hunter2secret@db/x\n96 comptes.")
    models = Models(mocker)

    audit_reports.nightly(POLICY)

    text = models.files[f"rapports/{report}.md"]
    assert text.count("ligne") == 9000
    assert text.endswith("96 comptes.")
    assert "hunter2secret" not in text
    assert models.files[f"msg/{message}.txt"].endswith("total 98")
    assert f"[{message} " in models.files[f"tx/{conversation}.md"]
    assert f"- {known} : message {message}, A2 GRAVE" in models.files["lots/00/rapports.md"]


def test_a_finding_names_the_report_and_the_version_it_was_read_in(mocker):
    conversation, (message,) = make_conversation()
    report = make_report(conversation, version=3)
    models = Models(mocker, found=[error(message, report)])

    run = audit_reports.nightly(POLICY)

    columns = ("conversation_id", "message_id", "author_email", "verification", "run_id")
    assert links(*columns) == [(conversation, message, "alice@example.org", "confirmed", run.id, report, 3)]
    (posted,) = models.posted.call_args.args
    assert "1 rapport(s) lu(s) sur 1, 1 GRAVE." in posted
    assert "96" not in posted


@pytest.mark.parametrize(
    ("status", "expected", "counted"),
    [("infirmé", [], "refuted"), (None, [("unverified",)], "unverified")],
    ids=["refuted", "nobody could check"],
)
def test_a_finding_on_a_report_goes_through_the_verifier(mocker, status, expected, counted):
    conversation, (message,) = make_conversation()
    report = make_report(conversation)
    Models(mocker, found=[error(message, report)], status=status)

    run = audit_reports.nightly(POLICY)

    assert findings("verification") == expected
    assert run.stats[counted] == 1
    assert reads() == {(report, 1): (1, True)}


def test_errors_of_one_report_on_the_same_message_are_all_kept(mocker):
    conversation, (message,) = make_conversation()
    report = make_report(conversation)
    corrections = ["98 comptes.", "12 % et non 21 %."]
    Models(mocker, found=[error(message, report, description=c, correction=c) for c in corrections])

    audit_reports.nightly(POLICY)

    assert links("correction") == [(c, report, 1) for c in corrections]


def test_an_error_the_auditor_did_not_recognise_is_recorded_beside_the_known_one(mocker):
    conversation, (message,) = make_conversation()
    known_finding(conversation, message)
    report = make_report(conversation)
    Models(mocker, found=[error(message, report, description="Le rapport annonce +21 %.")])

    run = audit_reports.nightly(POLICY)

    assert findings("description") == [("La réponse annonce 96 comptes.",), ("Le rapport annonce +21 %.",)]
    assert links("description") == [("Le rapport annonce +21 %.", report, 1)]
    assert run.stats["known"] == 0


def test_a_recognised_defect_takes_the_report_and_is_told_once(mocker):
    conversation, (message, other) = make_conversation("98 comptes", "rapport écrit")
    known = known_finding(conversation, message)
    tell_author(conversation)
    report = make_report(conversation)
    Models(mocker, found=[error(other, report, known=known)])

    run = audit_reports.nightly(POLICY)

    assert findings("id") == [(known,)]
    assert links("id") == [(known, report, 1)]
    assert run.stats["known"] == 1
    assert mark(report).corrections == ("Il y a 98 comptes.",)
    with get_db() as session:
        assert audit_notify.untold(session, conversation) == []


@pytest.mark.parametrize(
    ("known_as", "status", "expected"),
    [
        ("GRAVE", "infirmé", [("GRAVE", "confirmed", "98 comptes.")]),
        ("MOYEN", "infirmé", [("MOYEN", "confirmed", "98 comptes.")]),
        ("MOYEN", "confirmé", [("GRAVE", "confirmed", "98 et non 96.")]),
        ("GRAVE", None, [("GRAVE", "confirmed", "98 comptes.")]),
    ],
    ids=["refuted", "lesser refuted", "lesser confirmed", "nobody could check"],
)
def test_a_graver_reading_of_a_confirmed_defect_is_checked_and_never_detaches_it(mocker, known_as, status, expected):
    conversation, (message,) = make_conversation()
    known = known_finding(conversation, message, severity=known_as)
    report = make_report(conversation)
    graver = "CRITIQUE" if known_as == "GRAVE" else "GRAVE"
    models = Models(mocker, found=[error(message, report, known=known, severity=graver)], status=status)

    run = audit_reports.nightly(POLICY)

    assert models.checked == (["Le rapport annonce 96 comptes."] if status else [])
    assert findings("severity", "verification", "correction") == expected
    assert links("id") == [(known, report, 1)]
    assert run.stats["known"] == 1


def test_a_graver_reading_nobody_could_check_is_kept_beside_the_lesser_defect_it_recognises(mocker):
    conversation, (message,) = make_conversation()
    known = known_finding(conversation, message, severity="MOYEN")
    report = make_report(conversation)
    Models(mocker, found=[error(message, report, known=known)], status=None)

    audit_reports.nightly(POLICY)

    assert findings("severity", "verification") == [("MOYEN", "confirmed"), ("GRAVE", "unverified")]


def test_a_confirmed_defect_is_not_checked_again_and_a_doubt_does_not_erase_it(mocker):
    conversation, (message,) = make_conversation()
    known = known_finding(conversation, message)
    report = make_report(conversation)
    found = [
        error(message, report, known=known, verification="confirmé"),
        error(message, report, description="Le rapport annonce +21 %."),
    ]
    models = Models(mocker, found=found, status="infirmé")

    audit_reports.nightly(POLICY)

    assert models.checked == ["Le rapport annonce +21 %."]
    assert links("id") == [(known, report, 1)]
    assert findings("severity", "verification") == [("GRAVE", "confirmed")]
    assert mark(report).errors == 1


def test_only_the_first_of_two_findings_that_name_the_same_defect_takes_it(mocker):
    conversation, (message,) = make_conversation()
    known = known_finding(conversation, message)
    report = make_report(conversation)
    other = error(message, report, known=known, description="Le rapport annonce +21 %.")
    models = Models(mocker, found=[error(message, report, known=known), other])

    audit_reports.nightly(POLICY)

    assert models.checked == ["Le rapport annonce +21 %."]
    assert links("description") == [
        ("La réponse annonce 96 comptes.", report, 1),
        ("Le rapport annonce +21 %.", report, 1),
    ]


@pytest.mark.parametrize("wrong", ["criterion", "conversation", "number"])
def test_a_finding_that_recognises_what_it_may_not_is_a_new_one(mocker, wrong):
    elsewhere, (far,) = make_conversation()
    conversation, (message,) = make_conversation()
    known = known_finding(*((elsewhere, far) if wrong == "conversation" else (conversation, message)))
    report = make_report(conversation)
    changes = {"criterion": "G31"} if wrong == "criterion" else {}
    named = known + 1000 if wrong == "number" else known
    models = Models(mocker, found=[error(message, report, known=named, **changes)])

    audit_reports.nightly(POLICY)

    assert models.checked == ["Le rapport annonce 96 comptes."]
    assert links("description") == [("Le rapport annonce 96 comptes.", report, 1)]
    assert len(findings()) == 2


def test_a_defect_known_for_one_report_only_is_not_taken_for_two(mocker):
    conversation, (message,) = make_conversation()
    first, second = make_report(conversation, 2), make_report(conversation, 1)
    updated, (_, output) = make_update(first)
    known = known_finding(updated, output)
    Models(mocker, found=[error(message, first, second, known=known)])

    audit_reports.nightly(PAIRS)

    assert links("description") == [("Le rapport annonce 96 comptes.", id_, 1) for id_ in (first, second)]


def test_a_defect_copied_into_a_fork_is_shown_to_the_auditor_and_never_told_twice(mocker):
    first, (message,) = make_conversation()
    middle, _ = make_conversation(forked_from=first)
    fork, (copied,) = make_conversation(forked_from=middle)
    known = known_finding(first, message)
    report = make_report(fork)
    models = Models(mocker, found=[error(copied, report, known=known)])

    audit_reports.nightly(POLICY)

    assert f"- {known} : dans la conversation d'origine, A2 GRAVE" in models.files["lots/00/rapports.md"]
    assert links("id") == [(known, report, 1)]
    with get_db() as session:
        assert audit_notify.untold(session, fork) == []


def test_an_ignored_defect_the_auditor_recognises_marks_nothing(mocker):
    conversation, (message,) = make_conversation()
    known = known_finding(conversation, message, status="ignored")
    report = make_report(conversation)
    Models(mocker, found=[error(message, report, known=known)])

    audit_reports.nightly(POLICY)

    assert links("id", "status") == [(known, "ignored", report, 1)]
    assert (mark(report).errors, mark(report).warnings, mark(report).lesser) == (0, 0, 0)


def test_a_defect_two_reports_carry_is_one_finding_told_once_that_marks_both(mocker):
    conversation, (message,) = make_conversation()
    first, second = make_report(conversation, 2), make_report(conversation, 1)
    Models(mocker, found=[error(message, first, second)])
    audit_reports.nightly(PAIRS)

    told = tell_author(conversation)

    assert links("told_correction") == [("Il y a 98 comptes.", first, 1), ("Il y a 98 comptes.", second, 1)]
    assert len(findings()) == 1
    assert told["text"].count("98 et non 96.") == 1
    assert [f"/rapports/{id_}" in told["text"] for id_ in (first, second)] == [True, True]
    assert told["findings"] == 1
    assert audit_notify.notes(conversation) == {message: ["Il y a 98 comptes."]}


def test_a_defect_already_told_for_one_report_is_not_told_again_for_another(mocker):
    conversation, (message,) = make_conversation()
    first = make_report(conversation)
    models = Models(mocker, found=[error(message, first)])
    audit_reports.nightly(POLICY)
    tell_author(conversation)
    ((known,),) = findings("id")
    second = make_report(conversation)
    models.found = [error(message, second, known=known)]

    audit_reports.nightly(POLICY)

    assert links("id") == [(known, first, 1), (known, second, 1)]
    with get_db() as session:
        assert audit_notify.untold(session, conversation) == []
        assert len(session.scalars(select(AuditSend)).all()) == 1


def test_an_error_still_in_the_next_version_marks_both_with_no_second_finding(mocker):
    conversation, (message,) = make_conversation()
    report = make_report(conversation)
    models = Models(mocker, found=[error(message, report)])
    audit_reports.nightly(POLICY)
    ((known,),) = findings("id")
    with get_db() as session:
        session.get(Report, report).version = 2
    models.found = [error(message, report, known=known)]

    audit_reports.nightly(POLICY)

    assert links("id") == [(known, report, 1), (known, report, 2)]
    assert len(findings()) == 1


def test_deleting_a_report_leaves_its_findings_and_removes_their_links(mocker):
    conversation, (message,) = make_conversation()
    report = make_report(conversation)
    Models(mocker, found=[error(message, report)])
    audit_reports.nightly(POLICY)

    store.delete_report(report)

    assert (len(findings()), links()) == (1, [])


def test_a_report_updated_elsewhere_is_checked_against_every_conversation_that_wrote_it(mocker):
    source, _ = make_conversation()
    report = make_report(source, version=3)
    updated, (output, *_) = make_update(report, "104 comptes", version=3)
    make_update(int(f"{report}1"))
    copy, _ = make_update(report, version=3, forked_from=updated)
    with get_db() as session:
        session.get(Conversation, copy).created_at = utcnow() + timedelta(hours=1)
    models = Models(mocker, found=[error(output, report)])

    audit_reports.nightly(POLICY)

    transcripts = {name for name in models.files if name.startswith("tx/")}
    assert transcripts == {f"tx/{source}.md", f"tx/{updated}.md"}
    batch = models.files["lots/00/rapports.md"]
    assert [f"tx/{id_}.md" in batch for id_ in (source, updated)] == [True, True]
    assert links("conversation_id", "message_id") == [(updated, output, report, 3)]


SAVE = "python skills/save_report/scripts/save_report.py"


@pytest.mark.parametrize(
    ("command", "tied"),
    [
        (SAVE + " --file /tmp/a.md --report-id {id}", True),
        (SAVE + " \\\n    --title 'Comptes ; écoles & \"autres\"' \\\n    --report-id={id}", True),
        ("cd /app && .venv/bin/python -m skills.save_report.scripts.save_report -r {id} -f a.md", True),
        ("cat > a.md <<'FIN'\nL'audit d'hier\nFIN\nID={id}\n" + SAVE + " -f a.md -r $ID", True),
        (SAVE + " --show {id}", False),
        (SAVE + " --file a.md --report-id {id}1", False),
        (SAVE + " --show 4; tail -r {id}", False),
        ("python skills/search_history.py '" + SAVE + " --report-id {id}'", False),
        ("curl -s https://example.org/historique", False),
    ],
    ids=["update", "title with separators", "module", "variable", "read", "other report", "other command", "search", "page"],
)  # fmt: skip
@pytest.mark.parametrize("linked", [True, False], ids=["call named", "call before"])
def test_only_the_output_of_an_update_ties_a_conversation_to_a_report(mocker, command, tied, linked):
    report = make_report(make_conversation()[0])
    other, _ = make_update(report, command=command.replace("{id}", str(report)), linked=linked)
    models = Models(mocker)

    audit_reports.nightly(POLICY)

    assert (f"tx/{other}.md" in models.files) is tied


def test_a_call_whose_command_is_no_text_does_not_stop_the_night(mocker):
    report = make_report(make_conversation()[0])
    make_update(report, command=["save_report"])
    Models(mocker)

    assert audit_reports.nightly(POLICY).stats["read"] == 1


def test_a_page_read_beside_an_update_that_failed_ties_nothing(mocker):
    report = make_report(make_conversation()[0])
    read = json.dumps({"tool_use_id": "toolu_2", "output": f"Updated report {report} to version 2"})
    other, (_, failed) = make_update(report)
    with get_db() as session:
        session.get(Message, failed).content = json.dumps({"tool_use_id": "toolu_1", "output": "Error"})
        session.add(Message(conversation_id=other, type="tool_result", role="tool", content=read, timestamp=utcnow()))
    models = Models(mocker)

    audit_reports.nightly(POLICY)

    assert f"tx/{other}.md" not in models.files


def test_an_update_older_than_every_report_of_the_night_is_not_looked_for(mocker):
    report = make_report(make_conversation()[0])
    other, messages = make_update(report)
    with get_db() as session:
        for id_ in messages:
            session.get(Message, id_).timestamp = utcnow() - timedelta(days=1)
    models = Models(mocker)

    audit_reports.nightly(POLICY)

    assert f"tx/{other}.md" not in models.files


def test_figures_nobody_could_trace_are_kept_as_the_report_writes_them(mocker):
    conversation, _ = make_conversation()
    content = "Il y a 1\u202f234 comptes,\nsoit **45 %** du total et 196 écoles, contact a@example.org."
    report = make_report(conversation, content=content)
    quotes = [
        "1 234 comptes, soit 45 %",
        "96 écoles",
        "77 %",
        "196 écoles",
        "196  écoles",
        " ",
        "contact a@example.org",
        "77  %",
    ]
    Models(mocker, untraced={report: quotes})

    audit_reports.nightly(POLICY)

    assert untraced(report) == ["1 234 comptes, soit 45 %", None, None, "196 écoles", "contact ***"]


@pytest.mark.parametrize(
    ("content", "quote", "kept"),
    [
        ("| Écoles | 196 |\n|---|---|", "Écoles 196", "Écoles 196"),
        ("Écoles 196", "| Écoles | 196 |", "Écoles 196"),
        ("Soit [196 écoles](https://example.org/a) en mars", "196 écoles en mars", "196 écoles en mars"),
        ("Soit 196 écoles en mars", "[196 écoles](https://example.org/a) en mars", "196 écoles en mars"),
        ("Soit _196 écoles_ en mars", "196 écoles en mars", "196 écoles en mars"),
        ("Colonne nb\\_ecoles : 196", "nb_ecoles : 196", "nb_ecoles : 196"),
        ("196 jours d\u2019écart", "196 jours d'écart", "196 jours d'écart"),
        ("Total : 196 écoles", "total : 196 Écoles", "total : 196 Écoles"),
    ],
    ids=["table", "table quoted", "link", "link quoted", "italics", "column name", "apostrophe", "case"],
)
def test_a_figure_is_found_whatever_the_marks_around_it(mocker, content, quote, kept):
    report = make_report(make_conversation()[0], content=content)
    Models(mocker, untraced={report: [quote]})

    audit_reports.nightly(POLICY)

    assert untraced(report) == [kept]


def test_a_figure_quoted_otherwise_than_the_report_writes_it_is_counted_without_its_text(mocker):
    report = make_report(make_conversation()[0])
    Models(mocker, untraced={report: ["quatre-vingt-seize comptes"]})

    audit_reports.nightly(POLICY)

    assert mark(report).reading.endswith(f"{CLEAN} 1 chiffre n'a pas été retrouvé dans les données de la conversation.")


@pytest.mark.parametrize("stranger", [True, False], ids=["report outside the batch", "report not finished"])
def test_untraced_figures_are_only_those_of_a_report_that_was_read(mocker, stranger):
    report = make_report(make_conversation()[0])
    Models(mocker, untraced={0 if stranger else report: ["96"]}, unread=() if stranger else {report})

    audit_reports.nightly(POLICY)

    assert reads() == {(report, 1): (2, False)}
    assert untraced(report) == []


CLEAN = "aucune erreur relevée dans le contenu."


@pytest.mark.parametrize(
    ("severity", "status", "told"),
    [
        ("GRAVE", "confirmé", "L'audit a relevé une erreur"),
        ("CRITIQUE", None, "sans l'avoir vérifié"),
        ("MOYEN", None, "aucune erreur grave relevée. 1 point de moindre importance a été noté."),
        ("MINEUR", None, "aucune erreur grave relevée. 1 point de moindre importance a été noté."),
    ],
)
def test_a_report_with_a_finding_never_passes_for_clean(mocker, severity, status, told):
    conversation, (message,) = make_conversation()
    report = make_report(conversation)
    Models(mocker, found=[error(message, report, severity=severity)], status=status)

    audit_reports.nightly(POLICY)

    said = " ".join([mark(report).headline, mark(report).warning, mark(report).reading])
    assert told in said
    assert CLEAN not in said


def test_a_serious_error_nobody_could_check_is_not_hidden_behind_the_minor_one_it_recognises(mocker):
    conversation, (message,) = make_conversation()
    known = known_finding(conversation, message, severity="MINEUR", verification="unverified")
    report = make_report(conversation)
    Models(mocker, found=[error(message, report, known=known)], status=None)

    audit_reports.nightly(POLICY)

    assert mark(report).warnings == 1
    assert findings("severity") == [("MINEUR",), ("GRAVE",)]


def test_a_known_minor_error_checked_as_serious_is_raised(mocker):
    conversation, (message,) = make_conversation()
    known = known_finding(conversation, message, severity="MINEUR", verification="unverified")
    report = make_report(conversation)
    Models(mocker, found=[error(message, report, known=known)])

    audit_reports.nightly(POLICY)

    assert findings("id", "severity", "verification") == [(known, "GRAVE", "confirmed")]
    assert mark(report).errors == 1


def test_untraced_figures_never_pass_for_nothing(mocker):
    report = make_report(make_conversation()[0])
    Models(mocker, untraced={report: ["96 comptes"]})

    audit_reports.nightly(POLICY)

    assert mark(report).reading.endswith(
        f"{CLEAN} 1 chiffre n'a pas été retrouvé dans les données de la conversation : «\u00a096 comptes\u00a0»."
    )


def test_an_answer_that_cannot_be_written_leaves_its_reports_due_and_the_night_goes_on(mocker):
    (conversation, (message,)), (other, _) = make_conversation(), make_conversation()
    bad, fine = make_report(conversation, 1), make_report(other, 2)
    models = Models(mocker, found=[error(message, bad)])
    record = audit_reports.record

    def failing(run, reports, *args):
        if bad in [r.id for r in reports]:
            raise OperationalError("insert", {}, Exception("connection lost"))
        return record(run, reports, *args)

    mocker.patch("web.audit_reports.record", failing)

    run = audit_reports.nightly(POLICY)

    assert (run.status, run.stats["read"], run.stats["failed"]) == ("closed", 1, 1)
    assert reads() == {(bad, 1): (2, False), (fine, 1): (1, True)}
    assert mark(bad).reading == "Non audité."

    mocker.patch("web.audit_reports.record", record)
    audit_reports.nightly(POLICY)

    assert models.batches[-1] == [bad]
    assert mark(bad).errors == 1


def test_a_nul_character_in_an_answer_does_not_lose_the_finding(mocker):
    conversation, (message,) = make_conversation()
    report = make_report(conversation)
    Models(mocker, found=[error(message, report, evidence="La sortie\x00 donne 98.")])

    audit_reports.nightly(POLICY)

    assert findings("evidence") == [("La sortie donne 98.",)]


def test_a_night_makes_few_calls_and_reads_the_reports_that_failed_after_the_fresh_ones(mocker):
    hard = make_report(make_conversation()[0], 1)
    models = Models(mocker, failing={hard})
    audit_reports.nightly(POLICY)
    fresh = [make_report(make_conversation()[0], days) for days in range(2, 8)]
    models.batches, models.failing = [], set()

    audit_reports.nightly(Policy(auditors_at_once=1, reports_per_batch=1, reports_per_night=5))

    assert models.batches == [[id_] for id_ in fresh[:5]]

    audit_reports.nightly(POLICY)

    assert models.batches[5:] == [[fresh[5]], [hard]]


@pytest.mark.parametrize("room", [0, 1], ids=["from the start", "after a batch"])
def test_reports_held_back_stay_due_untouched_and_a_later_night_reads_them(mocker, room):
    reports = [make_report(make_conversation()[0], days) for days in (1, 2)]
    models = Models(mocker)
    hold = mocker.patch("web.audit_reports.engine_limits.background_hold")
    # Why: the usage is read once when the night starts, then before each batch.
    hold.side_effect = [*[None] * (2 * room), *["usage de Claude élevé (5 heures à 78 %)"] * 2]

    audit_reports.nightly(POLICY)

    assert models.batches == [[id_] for id_ in reports[:room]]
    assert reads() == {(id_, 1): (1, True) for id_ in reports[:room]}
    assert [("5 heures à 78 %" in call.args[0]) for call in models.posted.call_args_list] == [True] * room

    hold.side_effect, hold.return_value = None, None
    audit_reports.nightly(POLICY)

    assert models.batches == [[id_] for id_ in reports]


def test_a_refusal_at_the_usage_limit_does_not_count_as_an_attempt(mocker):
    report = make_report(make_conversation()[0])
    Models(mocker)
    mocker.patch("web.audit_run.ask", side_effect=audit_run.UsageLimit("12:00 UTC"))

    run = audit_reports.nightly(POLICY)

    assert run.stats["limited"] == "limite d'usage de Claude atteinte"
    assert reads() == {(report, 1): (0, False)}


def test_a_report_that_keeps_failing_is_read_alone_then_given_up(mocker):
    hard, fine = (make_report(make_conversation()[0], days) for days in (1, 2))
    models = Models(mocker, failing={hard})

    first = audit_reports.nightly(PAIRS)

    assert (first.stats["read"], first.stats["failed"]) == (0, 2)
    assert "2 rapport(s) en échec" in models.posted.call_args.args[0]

    second = audit_reports.nightly(PAIRS)

    assert models.batches == [[hard, fine]] * 2 + [[hard], [hard], [fine]]
    assert (second.stats["read"], second.stats["given_up"]) == (1, 1)
    assert "1 rapport(s) abandonné(s), non audité(s)." in models.posted.call_args.args[0]
    assert reads() == {(hard, 1): (4, False), (fine, 1): (3, True)}
    assert audit_reports.nightly(PAIRS) is None


@pytest.mark.parametrize(
    "changes",
    [{"message_id": 0}, {"criterion": "Z9"}, {"report_ids": [0]}],
    ids=["unknown message", "unknown criterion", "report outside the batch"],
)
def test_an_answer_that_points_nowhere_never_passes_for_a_clean_report(mocker, changes):
    conversation, (message,) = make_conversation()
    report = make_report(conversation)
    found = error(message, report) | changes
    found["report_ids"] = [report, *found["report_ids"]]
    Models(mocker, found=[found])

    audit_reports.nightly(POLICY)

    assert (findings(), reads()) == ([], {(report, 1): (2, False)})
    assert mark(report).reading == "Non audité."


def test_an_error_anchored_in_another_conversation_is_no_answer(mocker):
    report = make_report(make_conversation()[0])
    other, (elsewhere,) = make_conversation()
    make_report(other)
    Models(mocker, found=[error(elsewhere, report)])

    audit_reports.nightly(PAIRS)

    assert findings() == []


def test_a_report_the_auditor_did_not_finish_is_not_read(mocker):
    conversation, (message,) = make_conversation()
    report, unfinished = make_report(conversation, 1), make_report(conversation, 2)
    models = Models(mocker, found=[error(message, unfinished)], unread={unfinished})

    audit_reports.nightly(PAIRS)

    assert models.batches == [[report, unfinished], [unfinished]]
    assert reads() == {(report, 1): (1, True), (unfinished, 1): (2, False)}
    assert findings() == []


def test_a_report_deleted_during_the_night_does_not_stop_the_others(mocker):
    gone, kept = (make_report(make_conversation()[0], days) for days in (1, 2))
    models = Models(mocker)
    answer = models.ask

    def deleting(*args):
        store.delete_report(gone)
        return answer(*args)

    mocker.patch("web.audit_run.ask", deleting)

    audit_reports.nightly(POLICY)

    assert reads() == {(kept, 1): (1, True)}


@pytest.mark.parametrize(("silent_minutes", "read"), [(10, False), (300, True)], ids=["speaking", "killed"])
def test_a_run_left_open_is_closed_once_it_has_gone_silent(mocker, silent_minutes, read):
    make_report(make_conversation()[0])
    models = Models(mocker)
    with get_db() as session:
        heartbeat = utcnow() - timedelta(minutes=silent_minutes)
        left = AuditRun(kind="reports", status="running", after_message_id=0, last_message_id=0, heartbeat_at=heartbeat)
        session.add(left)
        session.flush()
        left_id = left.id

    if read:
        audit_reports.nightly(POLICY)
        assert f"le run {left_id}" in models.posted.call_args_list[0].args[0]
    else:
        with pytest.raises(RuntimeError, match="still running"):
            audit_reports.nightly(POLICY)

    with get_db() as session:
        assert session.get(AuditRun, left_id).status == ("closed" if read else "running")
    assert bool(models.batches) is read


def test_a_run_of_reports_leaves_the_conversations_where_they_were(mocker):
    make_report(make_conversation()[0])
    Models(mocker)

    audit_reports.nightly(POLICY)

    assert audit_run.watermark() is None


@pytest.mark.parametrize("severity", ["GRAVE", "MOYEN"])
@pytest.mark.parametrize(
    ("resolved_after", "status"),
    [(timedelta(hours=1), "resolved"), (-timedelta(hours=1), "to_triage"), (None, "to_triage")],
    ids=["written before the resolution", "written after the resolution", "resolved at an unknown date"],
)
def test_only_an_error_written_after_an_issue_was_resolved_reopens_it(mocker, severity, resolved_after, status):
    conversation, (message, other) = make_conversation("98 comptes", "12 agences")
    report = make_report(conversation)
    with get_db() as session:
        said_at = session.get(Message, message).timestamp
        issue = AuditIssue(
            code="S3",
            title="Totaux",
            action="Plan.",
            signature="s",
            status="resolved",
            decided_at=said_at + resolved_after if resolved_after else None,
        )
        session.add(issue)
        session.flush()
        issue_id = issue.id
    known_finding(conversation, other, status="resolved", issue_id=issue_id)
    Models(mocker, found=[error(message, report, issue="S3", severity=severity)])

    audit_reports.nightly(POLICY)

    assert findings("issue_id", "status") == [(issue_id, status)] * 2
    with get_db() as session:
        assert session.get(AuditIssue, issue_id).status == status
