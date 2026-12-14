import pytest
from sqlalchemy import select

from web.db import get_db
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditRun

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ADMIN = "admin@example.org"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def post(client, mocker):
    mocker.patch("web.routes.audit.ADMIN_USERS", [ADMIN])

    def send(url: str, body: dict, user: str = ADMIN, headers: dict = SAME_ORIGIN):
        return client.post(url, json=body, headers={"X-Forwarded-Email": user, **headers})

    return send


def make_issue(code: str, status="to_triage", findings=1, ticket=None) -> list[int]:
    """An issue and its findings, in the issue's status; returns the findings' ids."""
    with get_db() as session:
        issue = AuditIssue(
            code=code, title=f"Problème {code}", action="Plan.", signature="s", status=status, notion_page_id=ticket
        )
        session.add(issue)
        session.flush()
        issue_id = issue.id
    return [make_finding(issue_id=issue_id, status=status) for _ in range(findings)]


def make_finding(issue_id=None, status="to_triage") -> int:
    with get_db() as session:
        if session.get(AuditRun, 1) is None:
            session.add(AuditRun(id=1, kind="daily", status="closed", after_message_id=100, last_message_id=199))
            session.flush()
        finding = AuditFinding(
            run_id=1,
            conversation_id="abc12345",
            message_id=120,
            criterion="A2",
            cause="K-modele",
            severity="GRAVE",
            verification="confirmed",
            description="Total faux.",
            evidence="La sortie donne 98.",
            action="Calculer par le code.",
            origin="audit",
            status=status,
            issue_id=issue_id,
        )
        session.add(finding)
        session.flush()
        return finding.id


def issues() -> dict[str, str]:
    with get_db() as session:
        return dict(session.execute(select(AuditIssue.code, AuditIssue.status)).all())


def findings() -> dict[int, tuple]:
    """For each finding: its issue's code, its status, and who grouped it by hand."""
    with get_db() as session:
        rows = session.execute(
            select(AuditFinding.id, AuditIssue.code, AuditFinding.status, AuditFinding.grouped_by).outerjoin(
                AuditIssue, AuditIssue.id == AuditFinding.issue_id
            )
        ).all()
        return {finding_id: (code, status, grouped_by) for finding_id, code, status, grouped_by in rows}


ACTIONS = [
    ("/api/audit/issues/S1/status", {"status": "watched"}),
    ("/api/audit/issues/S1/title", {"title": "Autre titre"}),
    ("/api/audit/issues/S1/theme", {"theme": "Chiffres mal reportés"}),
    ("/api/audit/issues/S1/merge", {"into": "S2"}),
    ("/api/audit/findings/{finding}/issue", {"issue": "S2"}),
]


@pytest.mark.parametrize(("url", "body"), ACTIONS)
def test_only_an_admin_on_the_page_itself_decides(post, url, body):
    (finding,) = make_issue("S1")
    make_issue("S2", findings=0)
    url = url.format(finding=finding)

    assert post(url, body, user="someone@example.org").status_code == 404
    assert post(url, body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert (issues(), findings()) == ({"S1": "to_triage", "S2": "to_triage"}, {finding: ("S1", "to_triage", None)})

    assert post(url, body).status_code == 200


@pytest.mark.parametrize("status", ["watched", "resolved", "ignored", "to_triage"])
def test_an_issue_decides_for_all_its_findings_even_with_a_ticket(post, status):
    first, second = make_issue("S1", status="watched", findings=2, ticket="page-s1")
    (other,) = make_issue("S2", status="watched")

    assert post("/api/audit/issues/S1/status", {"status": status}).json() == {"code": "S1", "status": status}

    assert issues() == {"S1": status, "S2": "watched"}
    assert {k: v[1] for k, v in findings().items()} == {first: status, second: status, other: "watched"}
    with get_db() as session:
        decided = session.scalar(select(AuditIssue).where(AuditIssue.code == "S1"))
        assert decided.decided_by == ADMIN
        assert decided.decided_at is not None


@pytest.mark.parametrize(
    ("url", "body", "code"),
    [
        ("/api/audit/issues/S1/status", {"status": "accepted"}, 422),
        ("/api/audit/issues/S1/status", {"status": "n'importe quoi"}, 422),
        ("/api/audit/issues/S9/status", {"status": "watched"}, 404),
        ("/api/audit/issues/S1/title", {"title": ""}, 422),
        ("/api/audit/issues/S1/title", {"title": "x" * 201}, 422),
        ("/api/audit/issues/S9/title", {"title": "Titre"}, 404),
        ("/api/audit/issues/S1/theme", {"theme": "x" * 81}, 422),
        ("/api/audit/issues/S9/theme", {"theme": "Chiffres"}, 404),
        ("/api/audit/issues/S1/merge", {"into": "S1"}, 409),
        ("/api/audit/issues/S1/merge", {"into": "S9"}, 404),
        ("/api/audit/findings/999999/issue", {"issue": "S1"}, 404),
        ("/api/audit/findings/{finding}/issue", {"issue": "S9"}, 404),
    ],
)
def test_what_cannot_be_done_is_refused_and_changes_nothing(post, url, body, code):
    (finding,) = make_issue("S1")

    assert post(url.format(finding=finding), body).status_code == code

    assert issues() == {"S1": "to_triage"}
    assert findings() == {finding: ("S1", "to_triage", None)}


@pytest.mark.parametrize("status", ["accepted", "to_triage"])
@pytest.mark.parametrize(
    ("url", "body"),
    [
        ("/api/audit/issues/S1/merge", {"into": "S2"}),
        ("/api/audit/findings/{finding}/issue", {"issue": "S2"}),
        ("/api/audit/findings/{finding}/issue", {"issue": ""}),
        ("/api/audit/findings/{finding}/issue", {"title": "Nouveau problème"}),
    ],
)
def test_the_findings_of_an_issue_with_a_ticket_stay_in_it_whatever_its_status(post, status, url, body):
    (finding,) = make_issue("S1", status=status, ticket="page-s1")
    make_issue("S2", findings=0)

    answer = post(url.format(finding=finding), body)

    assert (answer.status_code, answer.json()["detail"]) == (409, "ce problème a un ticket : ses incidents y restent")
    assert issues() == {"S1": status, "S2": "to_triage"}
    assert findings() == {finding: ("S1", status, None)}


def test_an_issue_is_renamed(post):
    make_issue("S1")

    post("/api/audit/issues/S1/title", {"title": "Totaux recopiés à la main"})

    with get_db() as session:
        assert session.scalar(select(AuditIssue.title)) == "Totaux recopiés à la main"


def test_a_merged_issue_gives_its_findings_to_the_other_and_goes_away(post):
    first, second = make_issue("S1", findings=2)
    (kept,) = make_issue("S2", status="watched")

    assert post("/api/audit/issues/S1/merge", {"into": "S2"}).json() == {"code": "S2"}

    assert issues() == {"S2": "watched"}
    assert findings() == {
        first: ("S2", "watched", ADMIN),
        second: ("S2", "watched", ADMIN),
        kept: ("S2", "watched", None),
    }


def test_a_finding_moved_to_an_issue_takes_its_status(post):
    (finding,) = make_issue("S1")
    make_issue("S2", status="ignored", findings=0)

    assert post(f"/api/audit/findings/{finding}/issue", {"issue": "S2"}).json() == {"id": finding, "issue": "S2"}

    assert findings() == {finding: ("S2", "ignored", ADMIN)}


def test_a_finding_taken_out_of_its_issue_is_to_triage_again(post):
    finding, other = make_issue("S1", status="ignored", findings=2)

    assert post(f"/api/audit/findings/{finding}/issue", {"issue": ""}).json() == {"id": finding, "issue": None}

    assert findings() == {finding: (None, "to_triage", ADMIN), other: ("S1", "ignored", None)}
    assert issues() == {"S1": "ignored"}


@pytest.mark.parametrize(
    ("body", "left"), [({"issue": "S2"}, {"S2"}), ({"issue": ""}, {"S2"}), ({"title": "Nouveau"}, {"S2", "S3"})]
)
def test_an_issue_whose_last_finding_leaves_goes_away(post, body, left):
    (finding,) = make_issue("S1", status="watched")
    make_issue("S2", findings=0)

    post(f"/api/audit/findings/{finding}/issue", body)

    assert set(issues()) == left
    assert list(findings()) == [finding]


def test_a_new_issue_is_made_from_a_finding_under_the_next_code(post):
    make_issue("S7", status="watched", findings=0)
    finding = make_finding()

    answer = post(f"/api/audit/findings/{finding}/issue", {"title": "Totaux recopiés à la main"})

    assert answer.json() == {"id": finding, "issue": "S8"}
    assert findings() == {finding: ("S8", "to_triage", ADMIN)}
    with get_db() as session:
        created = session.scalar(select(AuditIssue).where(AuditIssue.code == "S8"))
        assert (created.title, created.criteria, created.action) == (
            "Totaux recopiés à la main",
            ["A2"],
            "Calculer par le code.",
        )


@pytest.mark.parametrize("theme", ["Chiffres mal reportés", ""])
def test_an_issue_is_filed_under_a_theme_or_under_none(post, theme):
    make_issue("S1")

    assert post("/api/audit/issues/S1/theme", {"theme": theme}).json() == {"code": "S1", "theme": theme}

    with get_db() as session:
        assert session.scalar(select(AuditIssue.theme)) == theme


@pytest.mark.parametrize(("status", "code"), [("active", 200), ("retired", 200), ("proposed", 422)])
def test_an_admin_activates_or_retires_a_criterion(post, client, status, code):
    with get_db() as session:
        session.add(
            AuditCriterion(
                code="G48", family="G", definition="Message en anglais", detection="lecture", status="proposed"
            )
        )

    assert post("/api/audit/criteria/G48/status", {"status": status}, user="someone@example.org").status_code == 404
    assert post("/api/audit/criteria/G48/status", {"status": status}).status_code == code
    assert post("/api/audit/criteria/Z99/status", {"status": "active"}).status_code == 404

    with get_db() as session:
        assert session.get(AuditCriterion, "G48").status == (status if code == 200 else "proposed")
    html = client.get("/audit/criteria", headers={"X-Forwarded-Email": ADMIN}).text
    assert "Message en anglais" in html
    assert ("Activer" in html) == (status != "active")
