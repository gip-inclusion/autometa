import re
from datetime import timedelta

import pytest

from web.db import get_db
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditIssue, AuditRun

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ADMIN = "admin@example.org"


@pytest.fixture
def get(client, mocker):
    mocker.patch("web.routes.audit.ADMIN_USERS", [ADMIN])
    mocker.patch("web.routes.html.ADMIN_USERS", [ADMIN])

    def page(url: str, user: str = ADMIN):
        return client.get(url, headers={"X-Forwarded-Email": user})

    return page


def make_run(run_id=1, audited=True) -> None:
    with get_db() as session:
        session.add(
            AuditRun(
                id=run_id, kind="daily", status="closed", audited=audited, after_message_id=100, last_message_id=199
            )
        )


def make_finding(description: str, severity="GRAVE", days_ago=1, issue_id=None, **changes) -> None:
    with get_db() as session:
        session.add(
            AuditFinding(**{
                "run_id": 1,
                "conversation_id": "abc12345",
                "message_id": 120,
                "message_at": utcnow() - timedelta(days=days_ago),
                "criterion": "A2",
                "cause": "K-modele",
                "severity": severity,
                "verification": "confirmed",
                "description": description,
                "evidence": "La sortie donne 98.",
                "action": "Calculer par le code.",
                "origin": "audit",
                "status": "to_triage",
                "issue_id": issue_id,
                **changes,
            })
        )


def make_issue(code="S1") -> int:
    with get_db() as session:
        issue = AuditIssue(
            code=code, title="Totaux recopiés à la main", action="Plan.", signature="s", status="watched"
        )
        session.add(issue)
        session.flush()
        return issue.id


EVERYTHING = {"Total récent faux", "Total ancien faux", "Colonne inventée", "Accès refusé à tort"}


def shown(html: str) -> set[str]:
    return {description for description in EVERYTHING if description in html}


def count_of(html: str, key: str, value: str) -> int:
    """The count the filter column gives next to one of its values."""
    box = html.index(f'data-key="{key}" data-value="{value}"')
    return int(re.search(r'filter-count">(\d+)<', html[box:]).group(1))


@pytest.mark.parametrize("url", ["/audit", "/audit/findings?days=0", "/audit/runs"])
def test_the_audit_is_hidden_from_everyone_but_admins(get, url):
    assert get(url, user="someone@example.org").status_code == 404
    assert get(url).status_code == 200


def test_only_admins_get_the_link_in_the_sidebar(get):
    assert 'href="/audit"' in get("/agents").text
    assert 'href="/audit"' not in get("/agents", user="someone@example.org").text


def test_the_page_opens_on_recent_serious_findings(get):
    make_run()
    make_finding("Total récent faux")
    make_finding("Total ancien faux", days_ago=45)
    make_finding("Colonne inventée", severity="MINEUR")

    response = get("/audit/findings")

    assert response.history[0].headers["location"] == "/audit/findings?severity=CRITIQUE&severity=GRAVE&days=30"
    assert shown(response.text) == {"Total récent faux"}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("days=0", EVERYTHING),
        ("severity=MINEUR&days=0", {"Colonne inventée"}),
        ("severity=MINEUR&severity=GRAVE&days=30", {"Total récent faux", "Colonne inventée", "Accès refusé à tort"}),
        ("days=90", EVERYTHING),
        ("days=7", {"Total récent faux", "Colonne inventée", "Accès refusé à tort"}),
        ("issue=S1", {"Total ancien faux"}),
        ("status=ignored&days=0", {"Accès refusé à tort"}),
        ("criterion=G34&criterion=A2&severity=GRAVE&days=7", {"Total récent faux", "Accès refusé à tort"}),
        ("cause=K-outil-absent&days=0", {"Accès refusé à tort"}),
        ("verification=partial&days=0", {"Accès refusé à tort"}),
        ("correction=true&days=0", {"Total récent faux"}),
        ("run=1", EVERYTHING),
        ("run=2", set()),
        ("author=prenom.nom@example.org&days=0", {"Total récent faux"}),
    ],
)
def test_filters_narrow_the_findings(get, query, expected):
    make_run()
    make_finding("Total récent faux", correction="98 et non 96.", author_email="prenom.nom@example.org")
    make_finding("Total ancien faux", days_ago=45, issue_id=make_issue())
    make_finding("Colonne inventée", severity="MINEUR")
    make_finding(
        "Accès refusé à tort", status="ignored", criterion="G34", cause="K-outil-absent", verification="partial"
    )

    assert shown(get(f"/audit/findings?{query}").text) == expected


def test_a_filter_counts_what_each_of_its_values_would_show(get):
    make_run()
    make_finding("Total récent faux")
    make_finding("Colonne inventée", severity="MINEUR")
    make_finding("Accès refusé à tort", criterion="G34")

    html = get("/audit/findings?severity=GRAVE&criterion=A2&days=0").text

    assert shown(html) == {"Total récent faux"}
    assert (count_of(html, "severity", "GRAVE"), count_of(html, "severity", "MINEUR")) == (1, 1)
    assert (count_of(html, "criterion", "A2"), count_of(html, "criterion", "G34")) == (1, 1)
    assert count_of(html, "severity", "CRITIQUE") == 0


def test_a_finding_names_its_author_and_can_be_searched_by_what_it_shows(get):
    make_run()
    make_finding("Total Récent faux", author_email="prenom.nom@example.org")

    html = get("/audit/findings?days=0").text

    assert "</i> prenom.nom</span>" in html
    assert 'data-search="prenom.nom@example.org  abc12345 a2 total récent faux' in html


def test_a_finding_is_shown_as_text_never_as_markup(get):
    make_run()
    make_finding("<script>alert(1)</script>")

    html = get("/audit/findings?days=0").text

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_the_criterion_definition_explains_the_code(get):
    make_run()
    make_finding("Total récent faux")
    with get_db() as session:
        session.add(
            AuditCriterion(
                code="A2", family="A", definition="Donnée mal reportée", detection="lecture", status="active"
            )
        )

    assert '<span class="audit-item-what">Donnée mal reportée</span>' in get("/audit/findings?days=0").text


def test_issues_group_the_counts_of_their_findings_by_severity(get):
    make_run()
    issue_id = make_issue()
    make_finding("Total récent faux", issue_id=issue_id)
    make_finding("Total ancien faux", issue_id=issue_id, days_ago=45)
    make_finding("Colonne inventée", issue_id=issue_id, severity="MINEUR")

    html = get("/audit").text

    assert "Totaux recopiés à la main" in html
    assert 'href="/audit/findings?issue=S1"' in html
    assert "voir les 3 incidents" in html
    assert ">2 grave</span>" in html
    assert ">1 mineur</span>" in html


def test_runs_show_their_window_and_say_when_it_was_not_audited(get):
    make_run()
    make_run(run_id=2, audited=False)
    make_finding("Total récent faux")

    html = get("/audit/runs").text

    assert "messages 101 à 199" in html
    assert ">1 grave</span>" in html
    assert html.count("non audité") == 1
    assert html.count("aucun incident") == 1


def test_issues_are_ranked_like_a_medal_table(get):
    make_run()
    for code, severities in {"S1": ["GRAVE"] * 3, "S2": ["CRITIQUE"], "S3": ["CRITIQUE", "MINEUR"], "S4": []}.items():
        issue_id = make_issue(code)
        for severity in severities:
            make_finding("Total faux", severity=severity, issue_id=issue_id)

    html = get("/audit").text

    assert sorted(("S1", "S2", "S3", "S4"), key=lambda code: html.index(f"<strong>{code}</strong>")) == [
        "S3",
        "S2",
        "S1",
        "S4",
    ]


def test_a_finding_leads_to_its_issue_which_arrives_opened(get):
    make_run()
    make_finding("Total récent faux", issue_id=make_issue("S1"))
    make_issue("S2")

    make_finding("Colonne inventée")

    findings = get("/audit/findings?days=0").text
    assert findings.count('href="/audit?issue=S1#issue-S1" title="Totaux recopiés à la main"') == 1
    assert findings.count(">non regroupé</span>") == 1

    html = get("/audit?issue=S1").text
    assert '<details class="audit-item" id="issue-S1" open' in html
    assert '<details class="audit-item" id="issue-S2" open' not in html
