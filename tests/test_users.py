"""Tests de la table users : le passage d'une personne, le renommage d'une adresse, la reprise depuis Slack."""

import hashlib
import json
import re
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from web import users
from web.database import store
from web.db import get_db, get_engine
from web.helpers import utcnow
from web.models import Base, Conversation, ConversationMember, Message, User, UserFavorite
from web.stores.conversations import join

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


def empty() -> None:
    users.noted.clear()
    with get_db() as session:
        session.query(User).delete()
        session.query(UserFavorite).delete()


@pytest.fixture(autouse=True)
def fresh():
    empty()
    yield
    # Why: les fichiers suivants lisent la table users entière ; une ligne laissée ici y deviendrait une personne.
    empty()


def known(email: str):
    with get_db() as session:
        columns = (User.name, User.slack_id, User.first_seen_at, User.last_seen_at)
        return session.execute(select(*columns).where(User.email == email)).one_or_none()


def add_user(email: str, **given) -> None:
    now = utcnow()
    with get_db() as session:
        session.add(User(**{"email": email, "first_seen_at": now, "last_seen_at": now} | given))


def digest(email: str) -> str:
    return hashlib.sha256(email.encode()).hexdigest()


def test_a_first_visit_creates_the_person_under_their_address_in_lowercase():
    users.seen("Alice@Example.com")

    alice = known("alice@example.com")
    assert (alice.name, alice.slack_id) == (None, None)
    assert alice.first_seen_at == alice.last_seen_at


@pytest.mark.parametrize("identity", ["admin@localhost", "cron@autometa", "jdupont", "", None])
def test_a_system_identity_never_becomes_a_person(identity):
    users.seen(identity)

    with get_db() as session:
        assert session.scalars(select(User)).all() == []


def test_a_visit_within_the_hour_writes_nothing_and_a_later_one_moves_the_last_visit(mocker):
    clock = mocker.patch("web.users.time.monotonic", return_value=1000.0)
    users.seen("alice@example.com")
    first = known("alice@example.com").last_seen_at

    clock.return_value = 1000.0 + 3599
    users.seen("alice@example.com")
    assert known("alice@example.com").last_seen_at == first

    clock.return_value = 1000.0 + 3601
    users.seen("alice@example.com")
    alice = known("alice@example.com")
    assert alice.last_seen_at > first
    assert alice.first_seen_at == first


def test_a_request_from_slack_completes_the_person_and_a_visit_to_the_site_keeps_what_slack_said():
    users.seen("alice@example.com")
    users.seen("alice@example.com", "Alice Martin", "U1")
    users.seen("alice@example.com")

    alice = known("alice@example.com")
    assert (alice.name, alice.slack_id) == ("Alice Martin", "U1")


def test_a_slack_account_that_changed_address_takes_its_identifier_with_it():
    users.seen("alice@example.com", "Alice Martin", "U1")
    users.seen("alice.martin@example.com", "Alice Martin", "U1")

    assert known("alice@example.com").slack_id is None
    assert known("alice.martin@example.com").slack_id == "U1"


def test_a_person_heard_of_without_a_visit_has_no_visit_date_until_they_come():
    users.heard_of("Noa@Example.com", "Noa Bernard", "U9")

    assert known("noa@example.com") == ("Noa Bernard", "U9", None, None)

    users.seen("noa@example.com")

    name, slack_id, first, last = known("noa@example.com")
    assert (name, slack_id, first) == ("Noa Bernard", "U9", last)
    assert last is not None


@pytest.mark.parametrize("email, slack_id", [("ana@example.com", "U2"), ("other@example.com", "U1")])
def test_hearing_of_a_person_or_a_slack_account_already_there_changes_nothing(email, slack_id):
    add_user("ana@example.com", name="Ana Lima", slack_id="U1")
    before = known("ana@example.com")

    users.heard_of(email, "Autre Nom", slack_id)

    assert known("ana@example.com") == before
    assert known("other@example.com") is None


def done_or_held(future: Future) -> None:
    """Attend que cet appel ait fini, ou qu'il attende un verrou de la base."""
    held = text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")
    while not future.done():
        with get_engine().connect() as conn:
            if conn.scalar(held):
                return
        time.sleep(0.01)


def test_a_slack_account_heard_of_at_once_under_two_addresses_is_kept_once_without_an_error():
    with ThreadPoolExecutor(1) as pool:
        with get_db() as session:
            users.heard_of("ana@example.com", "Ana Lima", "U1", session=session)
            later = pool.submit(users.heard_of, "ana.lima@example.com", "Ana Lima", "U1")
            done_or_held(later)
        later.result()

    assert known("ana@example.com") == ("Ana Lima", "U1", None, None)
    assert known("ana.lima@example.com") is None


def test_a_person_heard_of_within_a_transaction_that_is_undone_is_not_kept():
    with get_db() as session:
        users.heard_of("noa@example.com", "Noa Bernard", "U9", session=session)
        session.rollback()

    assert known("noa@example.com") is None


def test_a_system_identity_heard_of_never_becomes_a_person():
    users.heard_of("cron@autometa", "Cron")

    assert known("cron@autometa") is None


def test_renaming_a_person_who_never_came_onto_one_who_did_keeps_the_visits_of_the_one_who_did():
    users.heard_of("old@example.com", "Noa Bernard", "U9")
    add_user("new@example.com")
    _, _, first, last = known("new@example.com")

    users.rename("old@example.com", "new@example.com")

    assert known("new@example.com") == ("Noa Bernard", "U9", first, last)
    assert known("old@example.com") is None


def test_every_column_that_looks_like_an_identity_is_declared_as_holding_an_address():
    looks_like_one = re.compile(r"(^|_)(email|user|user_id|by|author|owner)$")
    undeclared = [
        f"{table.name}.{column.name}"
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if looks_like_one.search(column.name) and "email" not in column.info
    ]

    assert undeclared == [], f"à déclarer par info=EMAIL (ou info={{'email': False}}) dans web/models.py : {undeclared}"


def test_renaming_an_address_rewrites_every_declared_column_and_the_waiting_messages():
    tag = uuid.uuid4().hex[:8]
    old, new = f"Alice.{tag}@Example.com", f"alice.martin.{tag}@example.com"
    add_user(old.lower(), name="Alice Martin", slack_id="U1")
    conv = store.create_conversation(user_id=old)
    store.update_conversation(conv.id, access="open")
    store.start_turn(conv.id, "q0")
    store.queue_message(conv.id, "en attente", slack="{}", author=old, slack_user="U1")
    store.queue_message(conv.id, "d'une autre", slack="{}", author="bob@example.com", slack_user="U2")
    store.add_favorite(old, "conversation", conv.id)

    counts = users.rename(old, new)

    assert counts["conversations.user_id"] == 1
    assert counts["messages.author_email"] == 1
    assert counts["users.email"] == 1
    assert counts["conversations.pending_messages"] == 1
    with get_db() as session:
        for column in users.email_columns():
            assert old.lower() not in [(value or "").lower() for value in session.scalars(select(column))]
        assert session.get(Conversation, conv.id).user_id == new
        assert [e["author"] for e in session.get(Conversation, conv.id).pending_messages] == [new, "bob@example.com"]
        assert session.scalars(select(Message.content).where(Message.author_email == new)).all() == ["q0"]
        assert session.scalars(select(UserFavorite.user_id)).all() == [new]
    assert (known(new).name, known(new).slack_id) == ("Alice Martin", "U1")


def test_renaming_onto_an_address_already_seen_merges_the_two_people():
    then = utcnow() - timedelta(days=30)
    add_user("alice@example.com", name="Alice Martin", slack_id="U1", first_seen_at=then, last_seen_at=then)
    add_user("alice.martin@example.com")
    conv = store.create_conversation(user_id="alice@example.com")
    for owner in ("alice@example.com", "alice.martin@example.com"):
        store.add_favorite(owner, "conversation", conv.id)

    users.rename("alice@example.com", "alice.martin@example.com")

    alice = known("alice.martin@example.com")
    assert known("alice@example.com") is None
    assert (alice.name, alice.slack_id, alice.first_seen_at) == ("Alice Martin", "U1", then)
    with get_db() as session:
        assert session.scalars(select(UserFavorite.user_id)).all() == ["alice.martin@example.com"]


def conversation_with_members(owner: str, *members: str) -> str:
    conv = store.create_conversation(user_id=owner)
    with get_db() as session:
        for member in members:
            join(session, session.get(Conversation, conv.id), member, added_by=owner)
    return conv.id


def member_rows(conv_id: str) -> list[tuple[str, str]]:
    member = ConversationMember
    with get_db() as session:
        found = session.execute(select(member.email, member.added_by).where(member.conversation_id == conv_id))
        return sorted(tuple(row) for row in found)


def test_a_person_member_of_a_conversation_under_both_addresses_is_a_member_once_under_the_new_one():
    tag = uuid.uuid4().hex[:8]
    old, new, bob = f"alice.{tag}@example.com", f"alice.martin.{tag}@example.com", f"bob.{tag}@example.com"
    add_user(old)
    add_user(new)
    under_both = conversation_with_members(bob, old, new)
    under_the_old = conversation_with_members(bob, old)
    invited_by_her = conversation_with_members(old, bob)

    counts = users.rename(old, new)

    assert member_rows(under_both) == [(new, bob)]
    assert member_rows(under_the_old) == [(new, bob)]
    assert member_rows(invited_by_her) == [(bob, new)]
    assert (counts["conversation_members.email"], counts["conversation_members.added_by"]) == (1, 1)


def test_a_person_member_under_one_address_of_a_conversation_they_own_under_the_other_is_only_its_owner():
    tag = uuid.uuid4().hex[:8]
    old, new = f"alice.{tag}@example.com", f"alice.martin.{tag}@example.com"
    add_user(old)
    add_user(new)
    hers = conversation_with_members(new, old)

    users.rename(old, new)

    assert store.get_conversation(hers).user_id == new
    assert member_rows(hers) == []


def test_renaming_an_address_to_its_own_lowercase_keeps_the_person_and_their_favorites():
    tag = uuid.uuid4().hex[:8]
    add_user(f"alice.{tag}@example.com", name="Alice Martin", slack_id="U1")
    conv = store.create_conversation(user_id=f"Alice.{tag}@Example.com")
    store.add_favorite(f"alice.{tag}@example.com", "conversation", conv.id)
    store.add_favorite(f"alice.{tag}@example.com", "report", "1")

    counts = users.rename(f"Alice.{tag}@Example.com", f"alice.{tag}@example.com")

    assert counts["conversations.user_id"] == 1
    assert (known(f"alice.{tag}@example.com").name, known(f"alice.{tag}@example.com").slack_id) == (
        "Alice Martin",
        "U1",
    )
    with get_db() as session:
        assert len(session.scalars(select(UserFavorite.id)).all()) == 2


def test_renaming_an_address_stored_in_several_spellings_keeps_each_favorite_once_and_the_new_address_first():
    conv = store.create_conversation(user_id="Camille.Martin@example.org")
    for spelling in ("Camille.Martin@example.org", "CAMILLE.MARTIN@example.org"):
        store.add_favorite(spelling, "conversation", conv.id)
        store.add_favorite(spelling, "report", "1")
    store.add_favorite("camille.martin@example.org", "report", "1")
    with get_db() as session:
        kept = session.scalar(select(UserFavorite.id).where(UserFavorite.user_id == "camille.martin@example.org"))

    users.rename("Camille.Martin@example.org", "camille.martin@example.org")

    with get_db() as session:
        favorites = session.execute(select(UserFavorite.user_id, UserFavorite.item_type, UserFavorite.id)).all()
    assert sorted(f[:2] for f in favorites) == [
        ("camille.martin@example.org", kind) for kind in ("conversation", "report")
    ]
    assert kept in [f.id for f in favorites]


def test_the_slack_list_fills_only_empty_fields_and_is_safe_to_replay():
    add_user("alice@example.com")
    add_user("bob@example.com", name="Robert", slack_id="U2")
    add_user("chloe@example.com")
    add_user("dan@example.com")
    people_seen = ("alice", "bob", "chloe", "dan")
    people = [
        [digest("alice@example.com"), "U1", "Alice Martin"],
        [digest("bob@example.com"), "U9", "Bob Durand"],
        [digest("chloe@example.com"), None, "Chloé Petit"],
        [digest("dan@example.com"), "U2", "Dan Roux"],
        [digest("inconnue@example.com"), "U5", "Inconnue"],
    ]

    assert users.fill_from_slack(people) == 3
    assert users.fill_from_slack(people) == 0

    assert {
        user: (known(f"{user}@example.com").name, known(f"{user}@example.com").slack_id) for user in people_seen
    } == {
        "alice": ("Alice Martin", "U1"),
        "bob": ("Robert", "U2"),
        "chloe": ("Chloé Petit", None),
        "dan": ("Dan Roux", None),
    }
    assert known("inconnue@example.com") is None


def test_the_commands_run_from_the_shell(capsys):
    add_user("alice@example.com")
    people = json.dumps([[digest("alice@example.com"), "U1", "Alice Martin"]])

    assert users.main(["fill-from-slack", people]) == 0
    assert capsys.readouterr().out == "1 personnes complétées\n"

    assert users.main(["rename", "alice@example.com", "alice.martin@example.com"]) == 0
    assert "users.email: 1\n" in capsys.readouterr().out
    assert known("alice.martin@example.com").slack_id == "U1"
