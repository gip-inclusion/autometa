"""What the audit says of a report: on its page, in the list, in the copies that leave Autometa and to the agent."""

import runpy
from datetime import UTC, datetime

import pytest

from skills.save_report.scripts import save_report as cli
from web import config
from web.database import store
from web.db import get_db
from web.models import (
    AuditCriterion,
    AuditFinding,
    AuditFindingReport,
    AuditReportRead,
    AuditRun,
    AuditSend,
    Report,
)
from web.report_marks import Mark, marks, with_note

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("client")]

PROPOSED = "98 comptes selon le modèle."
APPROVED = "Il y a 98 comptes."
READ_AT = datetime(2026, 3, 1, 12, tzinfo=UTC)

NOT_CORRECTED = "Le texte ci-dessous n'a pas été corrigé."
ONE_ERROR = f"L'audit a relevé une erreur dans ce rapport. {NOT_CORRECTED}"
PENDING = "Correction en cours de validation."
WARNING = "L'audit a signalé un point de ce rapport, sans l'avoir vérifié."
CLEAN = "Audité le 1er mars 2026 : aucune erreur relevée dans le contenu."
NOT_SERIOUS = "Audité le 1er mars 2026 : aucune erreur grave relevée."

# How an admin told the author, or did not.
UNTOLD, TOLD, REFUSED = None, "sent", "failed"
UNCHECKED = {"verification": "unverified"}
MODERATE, MINOR = {"severity": "MOYEN", **UNCHECKED}, {"severity": "MINEUR", **UNCHECKED}


def make_report(*findings, title="Comptes actifs", version=1, read=(1,), content="96 comptes.", untraced=()) -> Report:
    """A report, the versions the audit read, and its findings: (told, changes), on the version shown unless said."""
    report_id = store.create_report(title=title, content=content).id
    with get_db() as session:
        session.get(Report, report_id).version = version
        run = AuditRun(kind="reports", status="closed", after_message_id=0, last_message_id=0)
        session.add(run)
        for code, personal, about in (("A2", False, True), ("A3", False, False), ("P1", True, True)):
            session.merge(
                AuditCriterion(
                    code=code,
                    family=code[0],
                    definition=code,
                    detection="lecture",
                    status="active",
                    about_content=about,
                    personal_data=personal,
                )
            )
        session.flush()
        session.add_all(
            AuditReportRead(
                report_id=report_id,
                report_version=v,
                run_id=run.id,
                attempts=1,
                read_at=READ_AT,
                untraced=list(untraced),
            )
            for v in read
        )
        for told, changes in findings:
            sent = AuditSend(conversation_id="abc", kind="stamp", text="x", status=told or "sent", sent_by="admin")
            session.add(sent)
            session.flush()
            finding = AuditFinding(**{
                "run_id": run.id,
                "conversation_id": "abc",
                "message_id": 1,
                "criterion": "A2",
                "cause": "K-modele",
                "severity": "GRAVE",
                "verification": "confirmed",
                "description": "Description réservée.",
                "evidence": "Preuve réservée.",
                "action": "Action réservée.",
                "correction": PROPOSED,
                "told_correction": APPROVED if told else None,
                "send_id": sent.id if told else None,
                "origin": "audit",
                "status": "to_triage",
                **{name: value for name, value in changes.items() if name != "report_version"},
            })
            session.add(finding)
            session.flush()
            read_in = changes.get("report_version", version)
            session.add(AuditFindingReport(finding_id=finding.id, report_id=report_id, report_version=read_in))
    return store.get_report(report_id)


@pytest.mark.parametrize(
    ("report", "shown", "hidden"),
    [
        ({"findings": [(TOLD, {})]}, [ONE_ERROR, f"<li>{APPROVED}</li>"], [PENDING, "Non audité", "Audité le"]),
        ({"findings": [(UNTOLD, {})]}, [ONE_ERROR, PENDING], ["Audité le"]),
        ({"findings": [(REFUSED, {})]}, [ONE_ERROR, PENDING], [APPROVED]),
        ({"findings": [(UNTOLD, {"correction": ""})]}, [ONE_ERROR], ["en cours de validation", "Audité le"]),
        ({"findings": [(UNTOLD, {"correction": ""}), (UNTOLD, {})]}, ["2 erreurs", PENDING], []),
        ({"findings": [(TOLD, {}), (UNTOLD, {"correction": ""})]}, ["2 erreurs", APPROVED], ["en cours de validation"]),
        ({"findings": [(UNTOLD, {"severity": "CRITIQUE", "verification": "partial"})]}, [ONE_ERROR], []),
        ({"findings": [(UNTOLD, MODERATE)]}, [f"{NOT_SERIOUS} 1 point de moindre importance a été noté."], ["audit-banner", "sans l'avoir vérifié"]),
        ({"findings": [(TOLD, {"severity": "MOYEN"})]}, [f"{NOT_SERIOUS} 1 point de moindre"], ["audit-banner", APPROVED]),
        ({"findings": [(UNTOLD, MODERATE), (UNTOLD, MINOR)]}, [f"{NOT_SERIOUS} 2 points de moindre importance ont été notés."], ["audit-banner"]),
        ({"findings": [(UNTOLD, {}), (UNTOLD, MINOR)]}, [ONE_ERROR, "1 point de moindre importance a été noté."], ["Audité le", "2 erreurs"]),
        ({"findings": [(UNTOLD, UNCHECKED), (UNTOLD, MINOR)]}, [WARNING, "1 point de moindre importance a été noté."], ["Audité le", "2 points"]),
        ({"untraced": ["96 <b>comptes</b>"]}, [f"{CLEAN} 1 chiffre n'a pas été retrouvé dans les données de la conversation : « 96 &lt;b&gt;comptes&lt;/b&gt; »."], ["audit-banner"]),
        ({"untraced": ["1", "2", "3"]}, ["3 chiffres n'ont pas été retrouvés dans les données de la conversation : « 1 », « 2 », « 3 »."], []),
        ({"untraced": list("1234567")}, ["7 chiffres n'ont pas", "« 4 », « 5 » et 2 autres."], ["« 6 »"]),
        ({"untraced": list("123456")}, ["« 5 » et 1 autre."], ["« 6 »"]),
        ({"untraced": ["a", None, "b"]}, ["3 chiffres n'ont pas été retrouvés dans les données de la conversation : « a », « b » et 1 autre."], ["None"]),
        ({"untraced": [None]}, ["1 chiffre n'a pas été retrouvé dans les données de la conversation."], ["None", "de la conversation :"]),
        ({"untraced": [None, None]}, ["2 chiffres n'ont pas été retrouvés dans les données de la conversation."], ["None", "de la conversation :"]),
        ({"untraced": ["96"], "findings": [(UNTOLD, {})]}, [ONE_ERROR, "1 chiffre n'a pas été retrouvé"], ["Audité le"]),
        ({"untraced": ["96"], "findings": [(UNTOLD, MINOR)]}, [f"{NOT_SERIOUS} 1 point de moindre importance a été noté. 1 chiffre n'a"], []),
        ({"untraced": ["96"], "version": 2}, ["Non audité."], ["retrouvé"]),
        ({"findings": [(TOLD, {"told_correction": "<b>98</b>"})]}, ["&lt;b&gt;98&lt;/b&gt;"], ["<b>98</b>"]),
        ({"findings": [(UNTOLD, UNCHECKED)]}, [WARNING], ["une erreur", PENDING, "Audité le"]),
        (
            {"findings": [(TOLD, {}), (UNTOLD, {}), (UNTOLD, {}), (UNTOLD, UNCHECKED), (UNTOLD, UNCHECKED)]},
            [
                "L'audit a relevé 3 erreurs dans ce rapport.",
                APPROVED,
                "2 autres corrections sont en cours de validation.",
                "L'audit a aussi signalé 2 points de ce rapport, sans les avoir vérifiés.",
            ],
            [],
        ),
        ({"findings": [(TOLD, {}), (UNTOLD, {})]}, ["2 erreurs", "Une autre correction est en cours"], []),
        ({"findings": [(UNTOLD, {}), (UNTOLD, {})]}, ["2 erreurs", "Corrections en cours de validation."], []),
        ({"findings": [(TOLD, {"status": "ignored"})]}, [CLEAN], [APPROVED, "audit-banner"]),
        ({"findings": [(TOLD, {"criterion": "P1"})]}, [CLEAN], [APPROVED, "audit-banner"]),
        ({"findings": [(UNTOLD, {"criterion": "A3"})]}, [CLEAN], ["audit-banner"]),
        ({}, [CLEAN], ["Non audité"]),
        ({"read": ()}, ["Non audité."], ["Audité le", "précédente"]),
        (
            {"version": 2, "findings": [(TOLD, {"report_version": 1})]},
            ["Cette version n'a pas été auditée. Une erreur avait été relevée dans la précédente."],
            [APPROVED, "Audité le", "audit-banner"],
        ),
        (
            {"version": 3, "findings": [(TOLD, {"report_version": 1})] * 2},
            ["2 erreurs avaient été relevées dans une version précédente."],
            [APPROVED],
        ),
        ({"version": 3, "read": (1, 2), "findings": [(TOLD, {"report_version": 1})]}, ["Non audité."], ["précédente"]),
        ({"version": 2, "read": (1, 2), "findings": [(TOLD, {"report_version": 1})]}, [CLEAN], [APPROVED]),
        ({"version": 2, "findings": [(TOLD, {"report_version": 1, "severity": "MOYEN"})]}, ["Non audité."], ["précédente"]),
        ({"version": 2, "findings": [(UNTOLD, {"report_version": 1, **UNCHECKED})]}, ["Non audité."], ["précédente"]),
    ],
    ids=[
        "approved",
        "not approved",
        "notice refused by Slack",
        "no correction proposed",
        "one correction proposed of two",
        "approved and no other proposed",
        "partly confirmed",
        "moderate",
        "moderate told to its author",
        "moderate and minor",
        "error and minor",
        "unchecked and minor",
        "figure not traced",
        "figures not traced",
        "many figures not traced",
        "six figures not traced",
        "figures not traced, one without its text",
        "figure not traced without its text",
        "figures not traced without their text",
        "error and figure not traced",
        "minor and figure not traced",
        "figure not traced in the previous version",
        "active html",
        "unchecked",
        "all counted",
        "one approved of two",
        "none approved of two",
        "ignored",
        "personal data",
        "not about the content",
        "clean",
        "not read",
        "error in the previous version",
        "errors two versions ago",
        "error gone in the version since",
        "corrected version",
        "minor error in the previous version",
        "warning in the previous version",
    ],
)  # fmt: skip
def test_the_page_says_what_the_audit_knows_of_the_version_shown(client, report, shown, hidden):
    findings = report.pop("findings", [])
    stored = make_report(*findings, **report)

    html = client.get(f"/rapports/{stored.id}").text.replace("&#39;", "'").replace("\u00a0", " ")

    assert [part for part in shown if part not in html] == []
    assert [part for part in [*hidden, PROPOSED, "réservée"] if part in html] == []


def test_a_report_marks_only_itself():
    wrong, right = make_report((TOLD, {})), make_report()

    assert marks([wrong, right]) == {
        wrong.id: Mark(read_at=READ_AT, errors=1, corrections=(APPROVED,)),
        right.id: Mark(read_at=READ_AT),
    }


def test_the_list_marks_only_the_reports_with_an_error_or_a_warning(client):
    make_report((UNTOLD, {}), title="Rapport faux")
    make_report((UNTOLD, UNCHECKED), title="Rapport douteux")
    make_report(title="Rapport juste")
    make_report((UNTOLD, MINOR), title="Rapport à un détail près", untraced=["96"])
    make_report(title="Rapport non lu", read=())

    html = client.get("/conversations?show=reports").text

    assert "Rapport juste" in html
    assert html.count("conv-item-audit") == 2
    assert html.count('aria-label="Erreur relevée par l&#39;audit, texte non corrigé"') == 1
    assert html.count('aria-label="Point signalé par l&#39;audit, non vérifié"') == 1


def test_the_download_carries_the_note_after_its_front_matter(client):
    findings = [(TOLD, {"told_correction": "Il y a\n98 comptes."}), (UNTOLD, {}), (UNTOLD, UNCHECKED)]
    report = make_report(*findings, content="---\nwebsite: dora\n---\n\n# Comptes\n\n96 comptes.")

    body = client.get(f"/rapports/{report.id}.md").text

    assert body.startswith(
        f"---\nwebsite: dora\n---\n**L'audit a relevé 2 erreurs dans ce rapport. {NOT_CORRECTED}**\n"
    )
    assert "\n- Il y a 98 comptes.\n" in body
    assert "Une autre correction est en cours de validation." in body
    assert "L'audit a aussi signalé un point" in body
    assert body.endswith("\n---\n\n# Comptes\n\n96 comptes.")
    assert PROPOSED not in body


def test_the_download_that_carries_a_note_says_which_figures_were_not_traced_and_no_lesser_point(client):
    report = make_report((UNTOLD, {}), (UNTOLD, MINOR), untraced=["96 comptes"])

    note = client.get(f"/rapports/{report.id}.md").text.split("\n---\n")[0]

    assert "1 chiffre n'a pas été retrouvé dans les données de la conversation : «\u00a096 comptes\u00a0»." in note
    assert "moindre importance" not in note


def test_the_note_goes_after_a_header_written_with_windows_line_endings():
    header, body = "---\r\nwebsite: dora\r\n---\r\n", "# Comptes\r\n"

    noted = with_note(header + body, Mark(errors=1))

    assert noted.startswith(f"{header}**{ONE_ERROR}**")
    assert noted.endswith(f"\n---\n\n{body}")


@pytest.mark.parametrize(
    "report",
    [{}, {"read": ()}, {"findings": [(UNTOLD, MINOR)]}, {"untraced": ["96"]}],
    ids=["clean", "not read", "minor", "figure not traced"],
)
def test_the_download_of_a_report_with_no_serious_error_is_its_text(client, report):
    report = make_report(*report.get("findings", []), **{k: v for k, v in report.items() if k != "findings"})

    assert client.get(f"/rapports/{report.id}.md").text == "96 comptes."


def test_the_notion_page_carries_the_same_note(client, mocker):
    mocker.patch("web.routes.reports.notion.is_configured", return_value=True)
    publish = mocker.patch("web.routes.reports.notion.publish_report", return_value=("p1", f"{config.PROD_URL}/notion"))
    report = make_report((TOLD, {}))

    assert client.post(f"/api/reports/{report.id}/publish-notion").status_code == 200

    assert publish.call_args.kwargs["content"] == client.get(f"/rapports/{report.id}.md").text
    assert APPROVED in publish.call_args.kwargs["content"]


def run(monkeypatch, capsys, *argv) -> str:
    monkeypatch.setattr("sys.argv", ["save_report.py", *argv])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(cli.__file__, run_name="__main__")
    assert exc.value.code == 0
    return capsys.readouterr().out


@pytest.mark.parametrize(
    ("findings", "said"),
    [
        ([(TOLD, {})], ["une erreur", f"Correction de l'audit : {APPROVED}"]),
        ([(UNTOLD, {})], ["une erreur", "recalculer les chiffres"]),
        ([(TOLD, {}), (UNTOLD, {}), (UNTOLD, {})], ["3 erreurs", APPROVED, "2 erreurs sans correction validée"]),
        ([(UNTOLD, UNCHECKED)], ["a signalé un point", "revérifier la méthode"]),
        ([(UNTOLD, {"correction": ""})], ["une erreur", "recalculer les chiffres"]),
        ([(UNTOLD, MINOR), (UNTOLD, MODERATE)], ["2 points de moindre importance"]),
    ],
    ids=["approved", "not approved", "both", "unchecked", "no correction proposed", "lesser points"],
)
def test_the_agent_reads_what_the_audit_found_before_the_report(monkeypatch, capsys, findings, said):
    report = make_report(*findings)

    before, _, after = run(monkeypatch, capsys, "--show", str(report.id)).partition("96 comptes.")

    assert after == "\n"
    assert [part for part in said if part not in before] == []
    assert PROPOSED not in before


@pytest.mark.parametrize(
    "report",
    [{}, {"read": ()}, {"version": 2, "findings": [(TOLD, {"report_version": 1})]}],
    ids=["clean", "not read", "error in the previous version"],
)
@pytest.mark.parametrize("command", ["--show", "--list", "--search"])
def test_the_agent_is_never_told_whether_a_report_was_audited(monkeypatch, capsys, report, command):
    findings = report.get("findings", [])
    stored = make_report(*findings, **{key: value for key, value in report.items() if key != "findings"})
    argv = {"--show": [str(stored.id)], "--search": ["comptes"]}.get(command, [])

    out = run(monkeypatch, capsys, command, *argv)

    assert "Comptes actifs" in out
    assert "audit" not in out


@pytest.mark.parametrize(
    ("untraced", "said"),
    [
        (["96"], "1 chiffre non retrouvé dans la conversation d'origine : «\u00a096\u00a0». Recalculer"),
        ([None], "1 chiffre non retrouvé dans la conversation d'origine. Recalculer"),
    ],
    ids=["quoted", "without its text"],
)
def test_the_agent_reads_which_figures_to_compute_again(monkeypatch, capsys, untraced, said):
    report = make_report(untraced=untraced)

    before, _, _ = run(monkeypatch, capsys, "--show", str(report.id)).partition("96 comptes.")

    assert said in before


@pytest.mark.parametrize("argv", [("--list",), ("--search", "comptes")], ids=["list", "search"])
@pytest.mark.parametrize(
    ("changes", "label"), [({}, "erreur relevée par l'audit"), (UNCHECKED, "point signalé par l'audit, non vérifié")]
)
def test_the_agent_sees_in_a_list_which_reports_to_check(monkeypatch, capsys, argv, changes, label):
    make_report((UNTOLD, changes), title="Comptes faux")
    make_report((UNTOLD, MINOR), title="Comptes justes", untraced=["96"])

    lines = run(monkeypatch, capsys, *argv).splitlines()

    assert [("Comptes faux" in line, label in line) for line in lines if "Comptes" in line] == [
        (False, False),
        (True, True),
    ]
