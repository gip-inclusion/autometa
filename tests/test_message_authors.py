"""Tests de l'auteur d'un message : à l'écriture, à la copie d'une conversation, et à la reprise de l'existant."""

import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, text, update

from web import users
from web.database import store
from web.db import get_db
from web.models import Message, User
from web.stores.turns import CLEAN, FAILED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

MIGRATION = Path(__file__).parent.parent / "alembic/versions/a4c7e1b93f25_users_and_message_authors.py"


def someone(name: str) -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@example.com"


def authors(conv_id: str) -> list[tuple[str, str | None]]:
    return [(m.content, m.author_email) for m in store.get_conversation(conv_id).messages]


def backfill() -> None:
    """Rejoue la reprise de la migration sur une base où aucun message n'a d'auteur et où personne n'est connu."""
    spec = importlib.util.spec_from_file_location("users_migration", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with get_db() as session:
        session.execute(update(Message).values(author_email=None))
        session.query(User).delete()
        session.execute(text(migration.WRITTEN_HERE))
        session.execute(text(migration.ASKED_FROM_SLACK))
        while session.execute(text(migration.COPIED)).rowcount:
            pass
        session.execute(text(migration.USERS))


def test_a_question_from_the_site_is_written_by_the_owner_and_an_answer_by_nobody():
    alice = someone("Alice")
    conv = store.create_conversation(user_id=alice)

    store.start_turn(conv.id, "q0")
    store.add_message(conv.id, "assistant", "r0")

    assert authors(conv.id) == [("q0", alice.lower()), ("r0", None)]


def test_a_request_from_slack_is_written_by_who_asked_whether_it_starts_a_turn_or_waits_for_one():
    alice, bob = someone("alice"), someone("bob")
    conv_id, _ = store.slack_thread_conversation("C0AUTHORS", f"{uuid.uuid4().int % 10**10}.000100", alice)

    store.start_turn(conv_id, "d'Alice", alice, from_slack=True)
    store.queue_message(conv_id, "de Bob", slack="{}", author=bob, slack_user="U2")
    store.close_turn(conv_id, CLEAN)

    assert [a for a in authors(conv_id) if a[1]] == [("d'Alice", alice), (bob, bob), ("de Bob", bob)]


def test_a_copy_keeps_the_authors_of_the_messages_it_copies():
    alice, bob = someone("alice"), someone("bob")
    conv = store.create_conversation(user_id=alice)
    store.start_turn(conv.id, "d'Alice")
    store.close_turn(conv.id, FAILED)

    copy = store.fork_conversation(conv.id, bob)
    store.start_turn(copy.id, "de Bob")

    assert authors(copy.id) == [("d'Alice", alice), ("de Bob", bob)]


def test_the_backfill_gives_each_question_its_author_and_makes_a_person_of_each_real_address():
    alice, bob, chloe = someone("Alice"), someone("bob"), someone("chloe")
    system = f"cron.{uuid.uuid4().hex[:8]}@autometa"
    plain = store.create_conversation(user_id=alice)
    store.start_turn(plain.id, "d'Alice")
    store.add_message(plain.id, "assistant", "réponse")
    store.close_turn(plain.id, FAILED)
    asked, _ = store.slack_thread_conversation("C0AUTHORS", f"{uuid.uuid4().int % 10**10}.000100", alice)
    for question in (
        "d'Alice par Slack",
        f"Bob Durand ({bob.title()}) : de Bob",
        f"<file>fil</file>\n\n---\n\nBob Durand ({bob}) : de Bob avec un fil",
        f"Une question d'Alice\nqui cite Chloé ({chloe}) : plus loin",
    ):
        store.add_message(asked, "user", question)
    copy = store.fork_conversation(plain.id, bob)
    store.start_turn(copy.id, "de Bob dans sa copie")
    store.close_turn(copy.id, FAILED)
    copy_of_copy = store.fork_conversation(copy.id, chloe)
    gone = store.create_conversation(user_id=alice)
    store.add_message(gone.id, "user", "d'on ne sait plus qui")
    orphan = store.fork_conversation(gone.id, bob)
    store.add_message(orphan.id, "user", "de Bob après la copie")
    store.delete_conversation(gone.id)
    automatic = store.create_conversation(user_id=system)
    store.add_message(automatic.id, "user", "du système")

    backfill()

    assert authors(plain.id) == [("d'Alice", alice.lower()), ("réponse", None)]
    assert [author for _, author in authors(asked)] == [alice.lower(), bob, bob, alice.lower()]
    assert authors(copy.id) == [("d'Alice", alice.lower()), ("réponse", None), ("de Bob dans sa copie", bob)]
    assert authors(copy_of_copy.id) == authors(copy.id)
    assert authors(orphan.id) == [("d'on ne sait plus qui", None), ("de Bob après la copie", bob)]
    assert authors(automatic.id) == [("du système", system)]
    with get_db() as session:
        known = set(session.scalars(select(User.email).where(User.email.in_([alice.lower(), bob, chloe, system]))))
        seen = session.execute(select(User.first_seen_at, User.last_seen_at).where(User.email == alice.lower())).one()
    assert known == {alice.lower(), bob, chloe}
    assert seen.first_seen_at < seen.last_seen_at


def test_the_thread_details_give_each_shown_message_its_time_its_author_and_their_name_once_known():
    alice, bob = someone("alice"), someone("bob")
    users.noted.clear()
    users.seen(alice, "Alice Martin")
    conv_id, _ = store.slack_thread_conversation("C0AUTHORS", f"{uuid.uuid4().int % 10**10}.000100", alice)
    store.start_turn(conv_id, "d'Alice", alice, from_slack=True)
    store.add_message(conv_id, "tool_use", "{}")
    answer = store.add_message(conv_id, "assistant", "répo")
    store.close_turn(conv_id, FAILED)
    store.start_turn(conv_id, "de Bob", bob)
    store.update_message(answer.id, "réponse")
    shown = [m for m in store.get_conversation(conv_id).messages if m.type != "tool_use"]

    details = store.get_thread_details(conv_id)

    assert list(details) == [m.id for m in shown]
    assert [details[m.id] for m in shown] == [
        (shown[0].created_at, alice, "Alice Martin"),
        (shown[1].created_at, None, None),
        (shown[2].created_at, bob, None),
        (shown[3].created_at, bob, None),
    ]
    assert [m.type for m in shown] == ["user", "assistant", "member_joined", "user"]
