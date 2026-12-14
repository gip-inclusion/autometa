import json

import pytest
from sqlalchemy import func, select, update

from web.audit_import import import_folder, main
from web.db import get_db
from web.db import test_transaction as _test_tx
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditRun, Conversation

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


@pytest.fixture(autouse=True)
def _rolled_back(_db):
    with _test_tx():
        yield


def finding(**changes) -> dict:
    return {
        "conversation_id": "abc12345",
        "message_id": 120,
        "criterion": "A2",
        "cause": "K-modele",
        "severity": "GRAVE",
        "verification": "confirmé",
        "description": "Total faux.",
        "evidence": "La sortie donne 98.",
        "action": "Calculer les totaux par le code.",
        "timestamp": "2026-12-08T10:00:00+01:00",
        **changes,
    }


def run(run_id: int, **changes) -> dict:
    return {
        "id": run_id,
        "kind": "daily",
        "after_message_id": 100 * run_id,
        "last_message_id": 100 * run_id + 99,
        "started_at": "2026-12-08T07:00:00+00:00",
        "status": "clos",
        **changes,
    }


def write_folder(tmp_path, runs: dict[int, tuple[dict, list[dict]]], issues=(), criteria=()):
    for run_id, (meta, findings) in runs.items():
        folder = tmp_path / "runs" / str(run_id)
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(json.dumps(meta))
        (folder / "findings.json").write_text(json.dumps(findings))
    (tmp_path / "issues.json").write_text(json.dumps(list(issues)))
    (tmp_path / "criteria.json").write_text(json.dumps(list(criteria)))
    return tmp_path


def criterion(code="A2", status="actif") -> dict:
    return {
        "code": code,
        "family": "A. Fiabilité",
        "definition": "Donnée mal reportée",
        "detection": "lecture",
        "status": status,
    }


def issue(code="S1", findings=(), **changes) -> dict:
    return {
        "code": code,
        "title": "Totaux recopiés à la main",
        "criteria": ["A2"],
        "signature": "total faux",
        "action": "Calculer par le code.",
        "findings": list(findings),
        **changes,
    }


def test_import_writes_runs_findings_issues_and_criteria(tmp_path):
    folder = write_folder(
        tmp_path,
        {1: (run(1), [finding(issue="S1"), finding(message_id=130, verification="non vérifié", severity="MINEUR")])},
        issues=[issue(findings=["abc12345:120:A2"])],
        criteria=[criterion()],
    )

    assert import_folder(folder) == {"criteria": 1, "issues": 1, "runs": 1, "findings": 2}

    with get_db() as session:
        stored_run = session.get(AuditRun, 1)
        assert (stored_run.status, stored_run.audited, stored_run.last_message_id) == ("closed", True, 199)
        assert session.get(AuditCriterion, "A2").status == "active"
        stored_issue = session.scalar(select(AuditIssue))
        assert (stored_issue.code, stored_issue.status) == ("S1", "to_triage")
        rows = session.scalars(select(AuditFinding).order_by(AuditFinding.message_id)).all()
        assert [(f.verification, f.status, f.issue_id) for f in rows] == [
            ("confirmed", "to_triage", stored_issue.id),
            ("unverified", "to_triage", None),
        ]
        assert rows[0].message_at.isoformat() == "2026-12-08T09:00:00+00:00"


@pytest.mark.parametrize(
    ("local", "expected"),
    [
        ({"status": "ouvert"}, "to_triage"),
        ({"status": "régression"}, "to_triage"),
        ({"status": "livré"}, "watched"),
        ({"status": "résolu"}, "ignored"),
        ({"status": "ouvert", "notion_page_id": "page-s1"}, "accepted"),
    ],
)
def test_an_issue_keeps_its_local_status_and_one_with_a_ticket_comes_in_accepted(tmp_path, local, expected):
    import_folder(write_folder(tmp_path, {1: (run(1), [])}, issues=[issue(**local)]))

    with get_db() as session:
        assert session.scalar(select(AuditIssue.status)) == expected


def test_a_finding_imported_into_an_issue_already_decided_takes_its_status(tmp_path):
    import_folder(write_folder(tmp_path, {1: (run(1), [])}, issues=[issue()]))
    with get_db() as session:
        session.execute(update(AuditIssue).values(status="ignored"))

    import_folder(
        write_folder(tmp_path, {2: (run(2), [finding(issue="S1"), finding(message_id=230)])}, issues=[issue()])
    )

    with get_db() as session:
        assert dict(session.execute(select(AuditFinding.message_id, AuditFinding.status)).all()) == {
            120: "ignored",
            230: "to_triage",
        }


def test_two_findings_with_the_same_key_are_both_kept(tmp_path):
    folder = write_folder(tmp_path, {1: (run(1), [finding(), finding(description="Second total faux.")])})

    import_folder(folder)

    with get_db() as session:
        assert session.scalar(select(func.count()).select_from(AuditFinding)) == 2


def test_an_open_run_is_imported_closed_but_unaudited_and_an_abandoned_one_is_left_out(tmp_path):
    folder = write_folder(
        tmp_path,
        {1: (run(1, status="ouvert"), [finding()]), 2: (run(2, status="abandonné"), [finding(message_id=250)])},
    )

    assert import_folder(folder)["runs"] == 1

    with get_db() as session:
        assert [(r.id, r.status, r.audited) for r in session.scalars(select(AuditRun))] == [(1, "closed", False)]
        assert session.scalar(select(func.count()).select_from(AuditFinding)) == 1


def test_a_window_named_unaudited_is_stored_as_such(tmp_path):
    folder = write_folder(tmp_path, {1: (run(1), []), 2: (run(2), [])})

    import_folder(folder, unaudited={2})

    with get_db() as session:
        assert {r.id: r.audited for r in session.scalars(select(AuditRun))} == {1: True, 2: False}


def test_importing_twice_adds_nothing(tmp_path):
    folder = write_folder(
        tmp_path, {1: (run(1), [finding()])}, issues=[issue(findings=["abc12345:120:A2"])], criteria=[criterion()]
    )
    import_folder(folder)

    assert import_folder(folder) == {"criteria": 1, "issues": 0, "runs": 0, "findings": 0}


def test_the_next_run_gets_the_id_after_the_imported_ones(tmp_path):
    import_folder(write_folder(tmp_path, {7: (run(7), [])}))

    with get_db() as session:
        added = AuditRun(kind="daily", status="closed", after_message_id=800, last_message_id=900)
        session.add(added)
        session.flush()
        assert added.id == 8


def test_the_command_imports_the_folder_it_is_given(tmp_path, mocker, caplog):
    folder = write_folder(tmp_path, {1: (run(1), [finding()]), 2: (run(2), [])})
    mocker.patch("sys.argv", ["audit_import", str(folder), "--unaudited", "2"])

    with caplog.at_level("INFO"):
        main()

    assert "'runs': 2" in caplog.text
    with get_db() as session:
        assert session.get(AuditRun, 2).audited is False


def test_a_finding_takes_its_author_from_the_run_or_else_from_the_conversation(tmp_path):
    folder = write_folder(
        tmp_path,
        {1: (run(1), [finding(), finding(conversation_id="def67890"), finding(conversation_id="gone0000")])},
    )
    (folder / "runs" / "1" / "authors.json").write_text(json.dumps({"abc12345": "listed@example.org"}))
    with get_db() as session:
        now = utcnow()
        session.add(Conversation(id="def67890", user_id="owner@example.org", created_at=now, updated_at=now))

    import_folder(folder)

    with get_db() as session:
        authors = dict(session.execute(select(AuditFinding.conversation_id, AuditFinding.author_email)).all())
    assert authors == {"abc12345": "listed@example.org", "def67890": "owner@example.org", "gone0000": None}


def test_issues_take_their_theme_from_the_themes_file_when_there_is_one(tmp_path):
    folder = write_folder(tmp_path, {1: (run(1), [])}, issues=[issue("S1"), issue("S2")])
    (folder / "themes.json").write_text(json.dumps({"S1": "Chiffres mal reportés"}))

    import_folder(folder)

    with get_db() as session:
        assert dict(session.execute(select(AuditIssue.code, AuditIssue.theme)).all()) == {
            "S1": "Chiffres mal reportés",
            "S2": "",
        }
