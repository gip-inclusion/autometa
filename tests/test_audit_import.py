import importlib.util
import json
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, update

from web import audit_import
from web.audit import GRID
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


@pytest.fixture(autouse=True)
def grid(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("grid") / "audit_grid.json"
    path.write_text("[]")
    monkeypatch.setattr(audit_import, "GRID", path)
    return path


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


def criterion(code="A2", status="actif", **changes) -> dict:
    return {
        "code": code,
        "family": "A. Fiabilité",
        "definition": "Donnée mal reportée",
        "detection": "lecture",
        "status": status,
        **changes,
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


@pytest.mark.parametrize("flag", ["personal_data", "about_content"])
def test_a_criterion_comes_in_with_its_flags(tmp_path, flag):
    folder = write_folder(tmp_path, {}, criteria=[criterion(), criterion("G35", **{flag: True})])

    import_folder(folder)

    with get_db() as session:
        assert {c.code: getattr(c, flag) for c in session.scalars(select(AuditCriterion))} == {"A2": False, "G35": True}


@pytest.mark.parametrize("flag", ["personal_data", "about_content"])
def test_a_local_criteria_file_without_the_flag_never_takes_it_off(tmp_path, grid, flag):
    folder = write_folder(tmp_path, {}, criteria=[criterion(), criterion("G35"), criterion("G37")])
    grid.write_text(json.dumps([criterion("G35", **{flag: True})]))
    with get_db() as session:
        session.add(
            AuditCriterion(code="G37", family="G", definition="d", detection="lecture", status="active", **{flag: True})
        )

    for _ in range(2):
        import_folder(folder)

    with get_db() as session:
        assert {c.code: getattr(c, flag) for c in session.scalars(select(AuditCriterion))} == {
            "A2": False,
            "G35": True,
            "G37": True,
        }


@pytest.mark.parametrize("flag", ["personal_data", "about_content"])
def test_a_fresh_table_takes_its_flags_from_the_versioned_grid_when_the_folder_carries_none(
    tmp_path, monkeypatch, flag
):
    monkeypatch.setattr(audit_import, "GRID", GRID)
    grid = json.loads(GRID.read_text())
    unflagged = [{k: v for k, v in c.items() if k not in ("personal_data", "about_content")} for c in grid]
    folder = write_folder(tmp_path, {}, criteria=unflagged)

    import_folder(folder)

    with get_db() as session:
        stored = set(session.scalars(select(AuditCriterion.code).where(getattr(AuditCriterion, flag))))
    assert stored == {c["code"] for c in grid if c.get(flag)}


def load_migration(name: str):
    path = next(Path("alembic/versions").glob(f"*_{name}.py"))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def run_twice(session, migration) -> dict[str, AuditCriterion]:
    session.flush()
    for _ in range(2):
        with Operations.context(MigrationContext.configure(session.connection())):
            migration.upgrade()
    session.expire_all()
    return {c.code: c for c in session.scalars(select(AuditCriterion))}


def test_the_grid_migration_brings_an_imported_table_to_the_grid_and_can_run_twice():
    migration = load_migration("audit_grid_service_users")
    grid = {c["code"]: c for c in json.loads(GRID.read_text())}
    with get_db() as session:
        session.add_all(
            AuditCriterion(code=code, family="G", definition="Ancienne définition", detection="mixte", status="active")
            for code in ("A2", "C15", "G35", "G37")
        )
        rows = run_twice(session, migration)
        assert {code for code, c in rows.items() if c.personal_data} == {"C15", "G35", "G37"}
        assert {code: rows[code].definition for code in ("G35", "G37")} == {
            code: grid[code]["definition"] for code in ("G35", "G37")
        }
        assert rows["A2"].definition == "Ancienne définition"


def test_the_about_content_migration_flags_the_criteria_the_grid_flags_and_can_run_twice():
    migration = load_migration("audit_grid_about_content")
    grid = json.loads(GRID.read_text())
    with get_db() as session:
        session.add_all(
            AuditCriterion(code=c["code"], family="G", definition=c["definition"], detection="mixte", status="active")
            for c in grid
        )
        rows = run_twice(session, migration)
        flagged = {code for code, c in rows.items() if c.about_content}
        assert flagged == {c["code"] for c in grid if c.get("about_content")}
        assert len(flagged) == 14


@pytest.mark.parametrize(
    ("local", "expected"),
    [
        ({"status": "ouvert"}, "to_triage"),
        ({"status": "régression"}, "to_triage"),
        ({"status": "livré"}, "watched"),
        ({"status": "résolu"}, "resolved"),
        ({"status": "ouvert", "notion_page_id": "page-s1"}, "accepted"),
    ],
)
def test_an_issue_and_its_findings_keep_its_local_status_and_one_with_a_ticket_comes_in_accepted(
    tmp_path, local, expected
):
    import_folder(write_folder(tmp_path, {1: (run(1), [finding(issue="S1")])}, issues=[issue(**local)]))

    with get_db() as session:
        assert (session.scalar(select(AuditIssue.status)), session.scalar(select(AuditFinding.status))) == (
            expected,
            expected,
        )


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
