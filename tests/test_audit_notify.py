import json

import httpx
import pytest
from sqlalchemy import select

from lib import slack
from web import audit_notify
from web.db import get_db
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditRun, AuditSend, Conversation, Message

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ADMIN = "admin@example.org"
AUTHOR = "prenom.nom@example.org"
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
URL = "/api/audit/conversations/abc12345/notice"


@pytest.fixture
def page(client, mocker):
    mocker.patch("web.routes.audit.ADMIN_USERS", [ADMIN])

    def call(method: str, url: str, user: str = ADMIN, headers: dict = SAME_ORIGIN, **options):
        return client.request(method, url, headers={"X-Forwarded-Email": user, **headers}, **options)

    return call


@pytest.fixture
def in_production(mocker):
    """Where Slack messages really go; returns the mocks of the lookup and of the posting."""
    mocker.patch("web.audit_notify.config.ENV", mocker.Mock(audits_conversations=True))
    mocker.patch("web.audit_notify.config.SLACK_BOT_TOKEN", "bot-token")
    lookup = mocker.patch("web.audit_notify.slack.lookup_user", return_value="U0AUTHOR01")
    post = mocker.patch("web.audit_notify.slack.post_message", return_value="1797.0001")
    return lookup, post


def make_conversation(thread_ts=None) -> int:
    """The conversation abc12345 of AUTHOR, with one answer; returns the answer's message id."""
    with get_db() as session:
        now = utcnow()
        session.add(
            Conversation(
                id="abc12345",
                user_id=AUTHOR,
                title="Acteurs du Morbihan",
                slack_channel="C0CHANNEL1" if thread_ts else None,
                slack_thread_ts=thread_ts,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(AuditRun(id=1, kind="daily", status="closed", after_message_id=0, last_message_id=999999))
        session.flush()
        message = Message(
            conversation_id="abc12345", type="assistant", role="assistant", content="96 comptes.", timestamp=now
        )
        session.add(message)
        session.flush()
        return message.id


def make_finding(message_id: int, **changes) -> int:
    with get_db() as session:
        finding = AuditFinding(**{
            "run_id": 1,
            "conversation_id": "abc12345",
            "message_id": message_id,
            "author_email": AUTHOR,
            "criterion": "A2",
            "cause": "K-modele",
            "severity": "GRAVE",
            "verification": "confirmed",
            "description": "Le tableau annonce 96 comptes <!channel>.",
            "evidence": "La sortie donne 98.",
            "action": "Calculer par le code.",
            "correction": "98 comptes, et non 96.",
            "origin": "audit",
            "status": "to_triage",
            **changes,
        })
        session.add(finding)
        session.flush()
        return finding.id


def drafted(page, text: str = "Message.", corrections: dict | None = None) -> dict:
    """What the audit page sends back: the destination read, the admin's wording, the correction kept per finding."""
    draft = page("GET", URL).json()
    kept = {f["id"]: f["correction"] for f in draft["findings"]} | (corrections or {})
    return {"kind": draft["kind"], "text": text, "corrections": kept}


def told() -> dict[int, bool]:
    with get_db() as session:
        return {f: send_id is not None for f, send_id in session.execute(select(AuditFinding.id, AuditFinding.send_id))}


def sends() -> list[tuple]:
    with get_db() as session:
        return [
            (s.kind, s.status, s.recipient_email, s.sent_by)
            for s in session.scalars(select(AuditSend).order_by(AuditSend.id))
        ]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, True),
        ({"verification": "partial"}, True),
        ({"verification": "unverified"}, False),
        ({"correction": ""}, False),
        ({"criterion": "G35"}, False),
        ({"status": "ignored"}, False),
        ({"status": "watched"}, True),
    ],
)
def test_a_finding_is_told_only_when_checked_corrected_about_content_and_not_ignored(mocker, changes, expected):
    fields = {"verification": "confirmed", "correction": "98.", "criterion": "A2", "status": "to_triage", **changes}
    finding = mocker.Mock(**fields)

    assert audit_notify.correctable(finding, {"G35"}) is expected


def test_a_finding_on_a_criterion_the_grid_marks_as_personal_data_is_not_told(page):
    with get_db() as session:
        session.add(
            AuditCriterion(
                code="G48", family="G", definition="Adresse d'un usager", detection="lecture", status="active"
            )
        )
        session.add(
            AuditCriterion(
                code="G49",
                family="G",
                definition="Date de naissance d'un usager",
                detection="lecture",
                status="active",
                personal_data=True,
            )
        )
    message = make_conversation()
    make_finding(message, criterion="G48")
    make_finding(message, criterion="G49", description="Né le 01/01/1990.")

    draft = page("GET", URL).json()

    assert len(draft["findings"]) == 1
    assert "01/01/1990" not in draft["text"]


def test_the_draft_speaks_of_autometa_in_the_third_person_and_gathers_the_conversation_s_findings(page):
    message = make_conversation()
    make_finding(message)
    make_finding(message, description="Le total des connectés est faux.", correction="50 et non 46.")
    make_finding(message, verification="unverified", description="Non vérifié.")

    draft = page("GET", URL).json()

    assert [f["correction"] for f in draft["findings"]] == ["98 comptes, et non 96.", "50 et non 46."]
    assert draft["text"].startswith("Autometa s'est trompé dans la conversation « Acteurs du Morbihan » : ")
    assert "/c/abc12345" in draft["text"]
    assert "Ce qui est juste : 98 comptes, et non 96." in draft["text"]
    assert "Ce qui est juste : 50 et non 46." in draft["text"]
    assert "Non vérifié." not in draft["text"]
    assert draft["text"].endswith("Pour en discuter : #équipe-autometa.")
    assert " je " not in draft["text"].lower()


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_only_an_admin_drafts_or_sends_and_sending_needs_the_page_itself(page, method):
    finding = make_finding(make_conversation())
    options = (
        {"json": {"kind": "stamp", "text": "Message.", "corrections": {finding: "98."}}} if method == "POST" else {}
    )

    assert page(method, URL, user="someone@example.org", **options).status_code == 404
    if method == "POST":
        assert page(method, URL, headers={"Sec-Fetch-Site": "cross-site"}, **options).status_code == 403
    assert told() == {finding: False}


def test_outside_production_no_message_leaves_and_the_conversation_is_only_marked(page, mocker):
    post = mocker.patch("web.audit_notify.slack.post_message")
    finding = make_finding(make_conversation())

    assert page("GET", URL).json()["kind"] == "stamp"
    assert page("POST", URL, json=drafted(page)).json() == {"kind": "stamp", "recipient": AUTHOR, "findings": 1}

    post.assert_not_called()
    assert (told(), sends()) == ({finding: True}, [("stamp", "sent", AUTHOR, ADMIN)])


def test_in_production_the_author_gets_a_slack_message_with_the_admin_s_wording(page, in_production):
    lookup, post = in_production
    finding = make_finding(make_conversation())

    assert page("GET", URL).json()["kind"] == "dm"
    answer = page("POST", URL, json=drafted(page, "Autometa s'est trompé <!channel> : 98."))

    assert answer.json() == {"kind": "dm", "recipient": AUTHOR, "findings": 1}
    lookup.assert_called_with("bot-token", AUTHOR)
    post.assert_called_once_with(
        "bot-token", "U0AUTHOR01", "Autometa s'est trompé &lt;!channel&gt; : 98.", thread_ts=None
    )
    assert (told(), sends()) == ({finding: True}, [("dm", "sent", AUTHOR, ADMIN)])


def test_an_answer_read_in_a_slack_thread_is_corrected_in_that_thread(page, in_production):
    _, post = in_production
    make_finding(make_conversation(thread_ts="1790.0042"))

    assert page("POST", URL, json=drafted(page)).json()["kind"] == "thread"

    post.assert_called_once_with("bot-token", "C0CHANNEL1", "Message.", thread_ts="1790.0042")


def test_an_author_slack_does_not_know_gets_no_message_and_the_conversation_is_marked(page, in_production):
    lookup, post = in_production
    lookup.return_value = None
    finding = make_finding(make_conversation())

    assert page("POST", URL, json=drafted(page)).json()["kind"] == "stamp"

    post.assert_not_called()
    assert told() == {finding: True}


def test_an_author_is_told_once(page, in_production):
    _, post = in_production
    make_finding(make_conversation())
    body = drafted(page)
    page("POST", URL, json=body)

    assert page("POST", URL, json=body).status_code == 409
    assert page("GET", URL).status_code == 409
    assert post.call_count == 1


def test_two_admins_sending_at_once_tell_the_author_once(page, in_production, mocker):
    _, post = in_production
    make_finding(make_conversation())
    body = drafted(page)
    read = audit_notify.untold

    def read_while_another_admin_sends(session, conversation_id):
        findings = read(session, conversation_id)
        mocker.patch("web.audit_notify.untold", read)
        corrections = {f.id: "98." for f in findings}
        audit_notify.send(conversation_id, "dm", "Autre message.", corrections, "autre@example.org")
        return findings

    mocker.patch("web.audit_notify.untold", side_effect=read_while_another_admin_sends)

    assert page("POST", URL, json=body).status_code == 409
    assert post.call_count == 1
    assert sends() == [("dm", "sent", AUTHOR, "autre@example.org")]


@pytest.mark.parametrize("change", ["finding", "destination"])
def test_nothing_leaves_when_the_findings_or_the_destination_changed_since_the_admin_read_the_draft(
    page, in_production, change
):
    _, post = in_production
    message = make_conversation()
    make_finding(message)
    body = drafted(page)
    if change == "finding":
        make_finding(message, description="Relevé après le brouillon.")
    else:
        with get_db() as session:
            conversation = session.get(Conversation, "abc12345")
            conversation.slack_channel, conversation.slack_thread_ts = "C0CHANNEL1", "1790.0042"

    assert page("POST", URL, json=body).status_code == 409
    post.assert_not_called()
    assert not any(told().values())
    assert sends() == []


@pytest.mark.parametrize(
    "refusal", [None, httpx.ConnectError("no route"), json.JSONDecodeError("Expecting value", "<html>502</html>", 0)]
)
def test_when_slack_refuses_nothing_is_marked_and_the_admin_can_try_again(page, in_production, refusal):
    _, post = in_production
    post.side_effect = [refusal] if isinstance(refusal, Exception) else None
    post.return_value = refusal
    finding = make_finding(make_conversation())

    assert page("POST", URL, json=drafted(page)).status_code == 502
    assert (told(), sends()) == ({finding: False}, [("dm", "failed", AUTHOR, ADMIN)])

    post.side_effect, post.return_value = None, "1797.0002"
    assert page("POST", URL, json=drafted(page)).status_code == 200
    assert told() == {finding: True}


@pytest.mark.parametrize(
    "failure", [httpx.ConnectTimeout("slow"), json.JSONDecodeError("Expecting value", "<html>502</html>", 0)]
)
def test_when_slack_cannot_say_who_the_author_is_the_admin_reads_why_and_nothing_leaves(page, in_production, failure):
    lookup, post = in_production
    lookup.side_effect = failure
    finding = make_finding(make_conversation())
    body = {"kind": "dm", "text": "Message.", "corrections": {finding: "98."}}

    answers = [page("GET", URL), page("POST", URL, json=body)]

    assert [(answer.status_code, answer.json()["detail"]) for answer in answers] == [
        (502, "Slack ne répond pas : rien n'est parti, réessayer plus tard")
    ] * 2
    post.assert_not_called()
    assert (told(), sends()) == ({finding: False}, [])


def test_the_conversation_shows_the_correction_the_admin_approved_once_its_author_is_told(page):
    message = make_conversation()
    finding = make_finding(message)

    def conversation() -> str:
        return page("GET", "/c/abc12345", user=AUTHOR).text

    assert "audit-note" not in conversation()

    page("POST", URL, json=drafted(page, corrections={finding: "98 comptes actifs."}))
    html = conversation()

    assert "L'audit a relevé 1 erreur d'Autometa dans cette conversation." in html
    assert html.count("Autometa s'est trompé ici.") == 1
    assert html.count("98 comptes actifs.") == 2
    assert "98 comptes, et non 96." not in html

    with get_db() as session:
        session.get(AuditFinding, finding).status = "ignored"
    assert "audit-note" not in conversation()


def test_the_audit_page_offers_to_tell_the_author_then_says_who_did(page):
    make_finding(make_conversation())

    def findings() -> str:
        return page("GET", "/audit/findings?days=0").text

    assert "Prévenir l'auteur…" in findings()

    page("POST", URL, json=drafted(page))
    html = findings()

    assert "Prévenir l'auteur…" not in html
    assert "non joint dans Slack : correction marquée dans la conversation" in html
    assert "par admin," in html


@pytest.mark.parametrize(
    ("answer", "expected"), [({"ok": True, "user": {"id": "U0AUTHOR01"}}, "U0AUTHOR01"), ({"ok": False}, None)]
)
def test_slack_gives_the_id_of_the_person_behind_an_email_or_nothing(mocker, answer, expected):
    get = mocker.patch.object(httpx, "get", return_value=httpx.Response(200, json=answer))

    assert slack.lookup_user("bot-token", AUTHOR) == expected
    assert get.call_args.kwargs["params"] == {"email": AUTHOR}
