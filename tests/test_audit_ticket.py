import httpx
import pytest
from sqlalchemy import select

from lib import backlog_creation
from web.db import get_db
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditRun

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ADMIN = "admin@example.org"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
URL = "/api/audit/issues/S3/ticket"
TICKET = {"title": "[Audit] Totaux recopiés à la main", "body": "Plan.", "kind": "Bug"}


@pytest.fixture
def page(client, mocker):
    mocker.patch("web.routes.audit.ADMIN_USERS", [ADMIN])

    def call(method: str, url: str, user: str = ADMIN, headers: dict = SAME_ORIGIN, **options):
        return client.request(method, url, headers={"X-Forwarded-Email": user, **headers}, **options)

    return call


@pytest.fixture
def backlog(mocker):
    """Production, with a Backlog that knows the Autometa team; returns the mock that creates the page."""
    mocker.patch("web.audit_ticket.config.ENV", mocker.Mock(audits_conversations=True))
    mocker.patch("web.audit_ticket.backlog.backlog_schema", return_value={"teams": "teams-db"})
    mocker.patch(
        "web.audit_ticket.backlog.active_teams",
        return_value=[{"id": "team-1", "properties": {"Nom": {"title": [{"plain_text": "Autometa"}]}}}],
    )
    mocker.patch(
        "web.audit_ticket.backlog.title", side_effect=lambda team: team["properties"]["Nom"]["title"][0]["plain_text"]
    )
    return mocker.patch(
        "web.audit_ticket.backlog_creation.create_ticket",
        return_value=("1a2b3c4d-0000-0000-0000-000000000000", "https://www.notion.so/ticket"),
    )


def make_issue(findings=({},)) -> None:
    """The issue S3 with its findings, each made of the changes given over a GRAVE figure error."""
    with get_db() as session:
        session.add(AuditRun(id=1, kind="daily", status="closed", after_message_id=0, last_message_id=999))
        session.add_all(
            AuditCriterion(
                code=code,
                family="A",
                definition=definition,
                detection="lecture",
                status="active",
                personal_data=code != "A2",
            )
            for code, definition in {
                "A2": "Donnée mal reportée",
                "G35": "Données personnelles de tiers",
                "G48": "Adresse d'un usager : rue et ville affichées",
            }.items()
        )
        issue = AuditIssue(
            code="S3",
            title="Totaux recopiés à la main",
            action="Calculer les totaux par le code.",
            signature="total différent de la somme",
            status="to_triage",
        )
        session.add(issue)
        session.flush()
        session.add_all(
            AuditFinding(**{
                "run_id": 1,
                "conversation_id": "abc12345",
                "message_id": 120 + n,
                "message_at": utcnow(),
                "criterion": "A2",
                "cause": "K-modele",
                "severity": "GRAVE",
                "verification": "confirmed",
                "description": "Le tableau annonce 96 comptes.",
                "evidence": "La sortie donne 98.",
                "action": "Calculer par le code.",
                "origin": "audit",
                "status": "to_triage",
                "issue_id": issue.id,
                **changes,
            })
            for n, changes in enumerate(findings)
        )


def state() -> tuple:
    with get_db() as session:
        issue = session.scalar(select(AuditIssue))
        return issue.status, issue.notion_page_id, set(session.scalars(select(AuditFinding.status)))


def test_the_draft_ticket_tells_the_mechanism_and_lists_the_findings_without_personal_data(page):
    make_issue([{}, {"severity": "MINEUR"}, {"criterion": "G35", "description": "Nom et téléphone de Mme Untel."}])

    draft = page("GET", URL).json()

    assert draft["title"] == "[Audit] Totaux recopiés à la main"
    assert "3 incidents (2 GRAVE, 1 MINEUR)" in draft["body"]
    assert "Calculer les totaux par le code." in draft["body"]
    assert "- GRAVE A2 : Le tableau annonce 96 comptes. (" in draft["body"]
    assert "- GRAVE G35 : Données personnelles de tiers (" in draft["body"]
    assert "Untel" not in draft["body"]
    assert "total différent de la somme" in draft["body"]
    assert "/audit?issue=S3" in draft["body"]


def test_a_criterion_the_grid_marks_as_personal_data_is_named_by_the_head_of_its_definition(page):
    make_issue([{"criterion": "G48", "description": "12 rue des Lilas, Vannes."}])

    body = page("GET", URL).json()["body"]

    assert "- GRAVE G48 : Adresse d'un usager (" in body
    assert "Lilas" not in body


def test_accepting_creates_one_ticket_for_the_issue_and_marks_it_and_its_findings(page, backlog):
    make_issue([{}, {}])

    answer = page("POST", URL, json=TICKET)

    assert answer.json() == {"code": "S3", "url": "https://www.notion.so/ticket"}
    ticket = backlog.call_args.args[0]
    assert ticket == backlog_creation.Ticket(
        title="[Audit] Totaux recopiés à la main",
        body="Plan.",
        teams=["team-1"],
        status="Bac à sable 🏝️",
        types=["Bug"],
        names={"team-1": "Autometa"},
    )
    assert state() == ("accepted", "1a2b3c4d-0000-0000-0000-000000000000", {"accepted"})
    html = page("GET", "/audit").text
    assert 'href="https://www.notion.so/1a2b3c4d000000000000000000000000"' in html
    assert "Accepter : créer un ticket…" not in html


def test_an_issue_gets_one_ticket_only(page, backlog):
    make_issue()
    page("POST", URL, json=TICKET)

    assert page("POST", URL, json=TICKET).status_code == 409
    assert backlog.call_count == 1


@pytest.mark.parametrize("status", ["watched", "to_triage", "ignored"])
def test_an_issue_with_a_ticket_gets_no_second_one_whatever_its_status(page, backlog, status):
    make_issue()
    page("POST", URL, json=TICKET)
    page("POST", "/api/audit/issues/S3/status", json={"status": status})

    assert page("POST", URL, json=TICKET).status_code == 409
    assert backlog.call_count == 1
    assert state() == (status, "1a2b3c4d-0000-0000-0000-000000000000", {status})


def test_an_accept_that_arrives_while_notion_creates_the_ticket_is_refused(page, backlog):
    concurrent = []
    created = backlog.return_value

    def notion(ticket):
        if backlog.call_count == 1:
            concurrent.append(page("POST", URL, json=TICKET).status_code)
        return created

    backlog.side_effect = notion
    make_issue()

    assert page("POST", URL, json=TICKET).status_code == 200

    assert concurrent == [409]
    assert backlog.call_count == 1


def test_outside_production_no_ticket_is_created(page, mocker):
    create = mocker.patch("web.audit_ticket.backlog_creation.create_ticket")
    make_issue()

    assert page("POST", URL, json=TICKET).status_code == 409

    create.assert_not_called()
    assert state() == ("to_triage", None, {"to_triage"})


@pytest.mark.parametrize(
    ("refusal", "code"),
    [(ValueError("Un ticket au même titre vient d'être créé"), 409), (httpx.ConnectError("no route"), 502)],
)
def test_a_ticket_notion_refuses_leaves_the_issue_as_it_was(page, backlog, refusal, code):
    backlog.side_effect = refusal
    make_issue()

    assert page("POST", URL, json=TICKET).status_code == code
    assert state() == ("to_triage", None, {"to_triage"})


def test_a_team_the_backlog_does_not_know_is_refused(page, backlog, mocker):
    mocker.patch("web.audit_ticket.config.AUDIT_TICKET_TEAM", "Équipe disparue")
    make_issue()

    assert page("POST", URL, json=TICKET).status_code == 409
    backlog.assert_not_called()


@pytest.mark.parametrize(
    ("method", "options", "user", "headers", "code"),
    [
        ("GET", {}, "someone@example.org", SAME_ORIGIN, 404),
        ("POST", {"json": TICKET}, "someone@example.org", SAME_ORIGIN, 404),
        ("POST", {"json": TICKET}, ADMIN, {"Sec-Fetch-Site": "cross-site"}, 403),
        ("POST", {"json": {**TICKET, "kind": "Fonctionnalité"}}, ADMIN, SAME_ORIGIN, 422),
        ("POST", {"json": {**TICKET, "title": ""}}, ADMIN, SAME_ORIGIN, 422),
    ],
)
def test_only_an_admin_on_the_page_itself_creates_a_well_formed_ticket(
    page, backlog, method, options, user, headers, code
):
    make_issue()

    assert page(method, URL, user=user, headers=headers, **options).status_code == code
    backlog.assert_not_called()
