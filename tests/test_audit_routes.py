import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditFindingReport, AuditIssue, AuditRun

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ADMIN = "admin@example.org"


@pytest.fixture
def get(client, mocker):
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])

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


def make_issue(code="S1", status="watched", theme="", ticket=None) -> int:
    with get_db() as session:
        issue = AuditIssue(
            code=code,
            title="Totaux recopiés à la main",
            action="Plan.",
            signature="s",
            status=status,
            theme=theme,
            notion_page_id=ticket,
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


@pytest.mark.parametrize(
    ("flag", "said"),
    [
        ("personal_data", "données personnelles : ni prévenu"),
        ("about_content", "contenu : un incident dit la réponse fausse"),
    ],
)
def test_the_criteria_tab_shows_the_flags_of_each_criterion(get, flag, said):
    with get_db() as session:
        session.add_all(
            AuditCriterion(code=code, family="G", definition=code, detection="lecture", status="active", **{flag: on})
            for code, on in {"G35": True, "G36": False}.items()
        )

    assert get("/audit/criteria").text.count(said) == 1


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


def test_a_run_names_the_conversations_it_left_unaudited_and_how_often_it_was_taken_up(get):
    with get_db() as session:
        session.add(
            AuditRun(
                id=1,
                kind="daily",
                status="closed",
                after_message_id=100,
                last_message_id=199,
                batches=[
                    {"id": "b1", "status": "done", "conversations": ["aaa11111"]},
                    {"id": "b2", "status": "abandoned", "conversations": ["bbb22222", "ccc33333"]},
                ],
                stats={"resumes": 2, "unaudited_conversations": ["bbb22222", "ccc33333"]},
            )
        )

    html = get("/audit/runs").text

    assert "repris 2 fois" in html
    assert "1 lot abandonné" in html
    assert "2 conversations non auditées" in html
    assert all(f'<a href="/c/{c}">{c}</a>' in html for c in ("bbb22222", "ccc33333"))
    assert 'href="/c/aaa11111"' not in html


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


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("/audit", ["S1", "S2"]),
        ("/audit?status=", ["S1", "S2", "S3"]),
        ("/audit?status=ignored", ["S3"]),
        ("/audit?status=to_triage&status=ignored", ["S2", "S3"]),
        ("/audit?issue=S3", ["S1", "S2", "S3"]),
    ],
)
def test_issues_are_filtered_by_status_and_ignored_ones_are_hidden_at_first(get, url, expected):
    for code, status in {"S1": "watched", "S2": "to_triage", "S3": "ignored"}.items():
        make_issue(code, status)

    html = get(url).text

    assert [code for code in ("S1", "S2", "S3") if f'id="issue-{code}"' in html] == expected
    assert [count_of(html, "status", status) for status in ("to_triage", "watched", "accepted", "ignored")] == [
        1,
        1,
        0,
        1,
    ]


def test_an_issue_offers_the_decisions_it_has_not_taken_yet(get):
    make_issue("S1", "watched")
    make_issue("S2", "to_triage")

    html = get("/audit").text
    actions = html[html.index('data-issue="S1"') : html.index('data-issue="S2"')]

    assert [label in actions for label in ("Suivre", "Écarter", "Remettre à trier", "Renommer")] == [
        False,
        True,
        True,
        True,
    ]
    assert '<option value="S2">S2 — Totaux recopiés à la main</option>' in actions
    assert '<option value="S1">' not in actions


@pytest.mark.parametrize(
    ("status", "ticket", "offered"),
    [("to_triage", None, True), ("to_triage", "page-s1", False), ("accepted", "page-s1", False)],
)
def test_only_an_issue_without_a_ticket_offers_to_merge(get, status, ticket, offered):
    make_issue("S1", status, ticket=ticket)
    make_issue("S2")

    html = get("/audit").text
    actions = html[html.index('data-issue="S1"') : html.index('data-issue="S2"')]

    assert ("Fusionner dans…" in actions) is offered


def test_a_finding_offers_every_issue_and_a_new_one(get):
    make_run()
    make_finding("Total récent faux", issue_id=make_issue("S1"))
    make_issue("S2")

    html = get("/audit/findings?days=0").text

    assert '<option value="S1" selected>S1 — Totaux recopiés à la main</option>' in html
    assert '<option value="S2" >S2 — Totaux recopiés à la main</option>' in html
    assert '<option value="+">+ nouveau problème…</option>' in html


def test_issues_are_gathered_under_themes_ranked_like_a_medal_table(get):
    make_run()
    make_finding("Total faux", severity="GRAVE", issue_id=make_issue("S1", theme="Documentation"))
    make_finding("Total faux", severity="MINEUR", issue_id=make_issue("S2", theme="Documentation"))
    make_finding("Total faux", severity="CRITIQUE", issue_id=make_issue("S3", theme="Chiffres"))
    make_issue("S4")

    html = get("/audit").text

    names = re.findall(r'class="audit-theme-name">([^<]+)<', html)
    assert names == ["Chiffres", "Documentation", "Sans thème"]
    documentation = html[html.index('name">Documentation<') : html.index('name">Sans thème<')]
    assert "2 problèmes" in documentation
    assert (">1 grave</span>" in documentation, ">1 mineur</span>" in documentation) == (True, True)
    assert ('id="issue-S1"' in documentation, 'id="issue-S3"' in documentation) == (True, False)
    assert "4</strong> problèmes sous 3 thèmes" in html


def test_the_theme_of_the_issue_asked_for_arrives_unfolded(get):
    make_issue("S1", theme="Documentation")
    make_issue("S2", theme="Chiffres")

    html = get("/audit?issue=S1").text

    unfolded = re.findall(
        r'<details class="audit-theme" (open)?>\s*<summary>\s*<span class="audit-theme-name">(\w+)', html
    )
    assert unfolded == [("", "Chiffres"), ("open", "Documentation")]


def test_an_issue_offers_the_existing_themes_and_a_new_one(get):
    make_issue("S1", theme="Documentation")
    make_issue("S2", theme="Chiffres")

    html = get("/audit").text
    actions = html[html.index('data-issue="S1"') :]

    assert '<option value="Documentation" selected>Thème : Documentation</option>' in actions
    assert '<option value="Chiffres" >Thème : Chiffres</option>' in actions
    assert '<option value="+">+ nouveau thème…</option>' in actions


@pytest.mark.parametrize(
    ("status", "label"),
    [("closed", None), ("running", "en cours"), ("incomplete", "incomplet, repris la nuit prochaine")],
)
def test_a_run_that_is_not_finished_says_so(get, status, label):
    with get_db() as session:
        session.add(AuditRun(id=1, kind="daily", status=status, after_message_id=100, last_message_id=199))

    html = get("/audit/runs").text

    assert [text in html for text in ("en cours", "incomplet, repris la nuit prochaine")] == [
        label == "en cours",
        label == "incomplet, repris la nuit prochaine",
    ]


def test_an_issue_unseen_for_two_weeks_is_pointed_out_as_possibly_fixed(get):
    make_run()
    make_finding("Total ancien faux", days_ago=20, issue_id=make_issue("S1", "watched"))
    make_finding("Total récent faux", days_ago=1, issue_id=make_issue("S2", "watched"))
    make_finding("Colonne inventée", days_ago=30, issue_id=make_issue("S3", "ignored"))

    html = get("/audit?status=").text
    quiet = {
        code: "absent depuis deux semaines" in html[html.index(f'id="issue-{code}"') :].split("</details>")[0]
        for code in ("S1", "S2", "S3")
    }

    assert quiet == {"S1": True, "S2": False, "S3": False}
    assert "Marquer résolu" in html


def test_a_finding_links_to_each_report_it_is_in_with_the_last_version_read(get):
    reports = [store.create_report(title=title, content="96 comptes.") for title in ("Comptes <actifs>", "Bilan")]
    make_run()
    make_finding("Total du rapport faux")
    make_finding("Total de la réponse faux")
    with get_db() as session:
        found = session.scalar(select(AuditFinding.id).where(AuditFinding.description == "Total du rapport faux"))
        session.add_all(
            AuditFindingReport(finding_id=found, report_id=reports[k].id, report_version=version)
            for k, version in ((0, 1), (0, 2), (1, 4))
        )

    html = get("/audit/findings?days=0").text

    linked = '<a href="/rapports/{}"><i class="ri-file-text-line"></i> Rapport « {} », version {}</a>'
    assert linked.format(reports[0].id, "Comptes &lt;actifs&gt;", 2) in html
    assert linked.format(reports[1].id, "Bilan", 4) in html
    assert html.count('href="/rapports/') == 2
    assert html.count('class="audit-item" id="finding-') == 2


@pytest.mark.parametrize(
    ("stats", "shown", "hidden"),
    [
        ({"read": 2, "reports": 3, "known": 1, "failed": 1}, ["2 rapports lus sur 3", "1 incident déjà connu", "1 en échec"], ["abandonné"]),
        ({"read": 0, "reports": 1, "given_up": 1}, ["0 rapport lu sur 1", "1 abandonné, non audité"], ["en échec"]),
        ({}, ["0 rapport lu sur 2"], ["abandonné"]),
    ],
    ids=["read", "given up", "running"],
)  # fmt: skip
def test_a_run_of_reports_says_how_many_it_read(get, stats, shown, hidden):
    with get_db() as session:
        session.add(
            AuditRun(
                kind="reports",
                status="closed",
                after_message_id=9,
                last_message_id=9,
                stats=stats,
                batches=[{"id": "00", "reports": [1, 2], "status": "pending"}],
            )
        )

    html = get("/audit/runs").text

    assert [part for part in shown if part not in html] == []
    assert [part for part in [*hidden, "messages 10"] if part in html] == []
