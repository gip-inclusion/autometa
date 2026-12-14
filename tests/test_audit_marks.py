import pytest
from sqlalchemy import select

from web.audit_marks import Mark, marks
from web.db import get_db
from web.helpers import utcnow
from web.models import AuditCriterion, AuditFinding, AuditRun, Conversation, Message

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("client")]


def make_run(after: int, last: int, audited=True, status="closed", kind="daily") -> None:
    with get_db() as session:
        session.add(AuditRun(kind=kind, status=status, audited=audited, after_message_id=after, last_message_id=last))


def make_grid() -> None:
    """Criteria flagged as the grid does: A2, G31, Z9 and P1 (personal data) say an answer is wrong, G35 and B6 not."""
    with get_db() as session:
        session.add_all(
            AuditCriterion(
                code=code,
                family=code[0],
                definition=code,
                detection="lecture",
                status="active",
                about_content=about,
                personal_data=code == "P1",
            )
            for code, about in {"A2": True, "G31": True, "Z9": True, "G35": False, "B6": False, "P1": True}.items()
        )


def make_finding(message_id: int, **changes) -> None:
    with get_db() as session:
        run_id = session.scalar(select(AuditRun.id))
        session.add(
            AuditFinding(**{
                "run_id": run_id,
                "conversation_id": "abc12345",
                "message_id": message_id,
                "criterion": "A2",
                "cause": "K-modele",
                "severity": "GRAVE",
                "verification": "confirmed",
                "description": "Total faux.",
                "evidence": "La sortie donne 98.",
                "action": "Calculer par le code.",
                "correction": "98 et non 96.",
                "origin": "audit",
                "status": "to_triage",
                **changes,
            })
        )


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        ({"after": 100, "last": 200}, {100: False, 101: True, 200: True, 201: False}),
        ({"after": 100, "last": 200, "audited": False}, {101: False}),
        ({"after": 100, "last": 200, "status": "incomplete"}, {101: False}),
        ({"after": 100, "last": 200, "kind": "weekly"}, {101: False}),
    ],
)
def test_a_message_is_audited_when_a_closed_audited_nightly_run_covered_it(run, expected):
    make_run(**run)

    assert {message: mark.audited for message, mark in marks(expected).items()} == expected


def test_a_message_of_a_conversation_its_run_gave_up_is_not_audited():
    now = utcnow()
    with get_db() as session:
        session.add_all(
            Conversation(id=c, user_id="a@example.org", created_at=now, updated_at=now) for c in ("kept", "lost")
        )
        session.flush()
        messages = [Message(conversation_id=c, role="user", content="?", timestamp=now) for c in ("kept", "lost")]
        session.add_all(messages)
        session.flush()
        kept, lost = (m.id for m in messages)
        session.add(
            AuditRun(
                kind="daily",
                status="closed",
                after_message_id=kept - 1,
                last_message_id=lost,
                stats={"unaudited_conversations": ["lost"]},
            )
        )

    assert {message: mark.audited for message, mark in marks([kept, lost]).items()} == {kept: True, lost: False}


@pytest.mark.parametrize(
    ("finding", "expected"),
    [
        ({}, Mark(True, "invalidated", ("98 et non 96.",))),
        ({"verification": "partial"}, Mark(True, "invalidated", ("98 et non 96.",))),
        ({"verification": "unverified", "correction": "à vérifier"}, Mark(True, "flagged")),
        ({"told_correction": "Il y a 98 comptes."}, Mark(True, "invalidated", ("Il y a 98 comptes.",))),
        ({"told_correction": ""}, Mark(True, "invalidated", ("98 et non 96.",))),
        ({"verification": "unverified", "told_correction": "Il y a 98 comptes."}, Mark(True, "flagged")),
        ({"status": "ignored"}, Mark(True)),
        ({"status": "watched"}, Mark(True, "invalidated", ("98 et non 96.",))),
        ({"criterion": "G35"}, Mark(True)),
        ({"criterion": "B6"}, Mark(True)),
        ({"criterion": "G31", "correction": ""}, Mark(True, "invalidated")),
        ({"criterion": "Z9"}, Mark(True, "invalidated", ("98 et non 96.",))),
        ({"criterion": "P1"}, Mark(True)),
    ],
)
def test_a_message_is_invalidated_by_a_checked_finding_on_its_content_and_flagged_by_an_unchecked_one(
    finding, expected
):
    make_grid()
    make_run(100, 200)
    make_finding(150, **finding)

    assert marks([150]) == {150: expected}


def test_a_checked_finding_wins_over_an_unchecked_one_and_corrections_add_up():
    make_grid()
    make_run(100, 200)
    make_finding(150, verification="unverified", correction="")
    make_finding(150, criterion="G31", correction="La cible est de 47 144.")
    make_finding(150)

    assert marks([150, 160]) == {
        150: Mark(True, "invalidated", ("La cible est de 47 144.", "98 et non 96.")),
        160: Mark(True),
    }
