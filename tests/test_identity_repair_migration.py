"""Tests de la migration qui répare les identités déjà stockées, jouée par son `upgrade()`."""

import importlib.util
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from web import users
from web.database import store
from web.db import get_db
from web.models import Conversation, User, UserFavorite

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

MIGRATION = Path(__file__).parent.parent / "alembic/versions/f38627eeb148_repair_stored_identities.py"


def load_migration():
    spec = importlib.util.spec_from_file_location("identity_repair_migration", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def upgrade() -> None:
    with get_db() as session, Operations.context(MigrationContext.configure(session.connection())):
        load_migration().upgrade()


def favorites(tag: str) -> list[tuple[str, str, int]]:
    with get_db() as session:
        rows = session.execute(
            select(UserFavorite.user_id, UserFavorite.item_type, UserFavorite.id)
            .where(UserFavorite.user_id.ilike(f"%{tag}%"))
            .order_by(UserFavorite.item_type)
        )
        return [tuple(row) for row in rows]


def test_a_person_stored_with_capitals_keeps_their_things_under_the_lowercase_address_and_each_favorite_once():
    tag = uuid.uuid4().hex[:8]
    stored, shouted, lower = (
        f"{name}.{tag}@example.org" for name in ("Camille.Martin", "CAMILLE.MARTIN", "camille.martin")
    )
    conv = store.create_conversation(user_id=stored)
    store.flag_conversation(conv.id, shouted, "à revoir")
    for spelling in (stored, shouted):
        store.add_favorite(spelling, "conversation", conv.id)
        store.add_favorite(spelling, "report", "1")
    store.add_favorite(lower, "report", "1")
    already_lower = favorites(tag)[-1]

    upgrade()
    once = favorites(tag)
    upgrade()

    assert favorites(tag) == once
    assert [f[:2] for f in once] == [(lower, "conversation"), (lower, "report")]
    assert already_lower[2] == once[1][2]
    with get_db() as session:
        owner = session.execute(
            select(Conversation.user_id, Conversation.flag_user_id).where(Conversation.id == conv.id)
        )
        assert tuple(owner.one()) == (lower, lower)
    assert [c.id for c in store.list_conversations(user_id=lower)] == [conv.id]


def test_a_slack_request_whose_asker_has_a_parenthesis_in_their_name_goes_back_to_them():
    tag = uuid.uuid4().hex[:8]
    alice, bob, chloe = (f"{name}.{tag}@example.org" for name in ("alice", "bob", "chloe"))
    conv_id, _ = store.slack_thread_conversation("C0REPAIR", f"{uuid.uuid4().int % 10**10}.000100", alice)
    for question in (
        "d'Alice",
        f"Bob (PDI) ({bob.title()}) : de Bob, qui cite Chloé ({chloe}) : ici",
        f"<file>fil</file>\n\n---\n\nBob (PDI) ({bob}) : de Bob avec un fil",
        f"Une question d'Alice\nqui cite Chloé (PDI) ({chloe}) : plus loin",
    ):
        store.add_message(conv_id, "user", question)
    store.add_message(conv_id, "assistant", f"Réponse (PDI) ({chloe}) : à personne")

    upgrade()
    upgrade()

    assert [m.author_email for m in store.get_conversation(conv_id).messages] == [alice, bob, bob, alice, None]
    with get_db() as session:
        assert session.scalars(select(User.email).where(User.email.in_([alice, bob, chloe]))).all() == [bob]


def test_the_copies_of_a_slack_request_given_back_to_its_asker_follow_it_at_every_level():
    tag = uuid.uuid4().hex[:8]
    alice, bob, chloe, david = (f"{name}.{tag}@example.org" for name in ("alice", "bob", "chloe", "david"))
    request = f"Bob (PDI) ({bob}) : de Bob"
    conv_id, _ = store.slack_thread_conversation("C0REPAIR", f"{uuid.uuid4().int % 10**10}.000100", alice)
    store.add_message(conv_id, "user", "d'Alice")
    store.add_message(conv_id, "user", request)
    store.add_message(conv_id, "assistant", "réponse")
    copy = store.fork_conversation(conv_id, chloe)
    store.add_message(copy.id, "user", f"Bob (PDI) ({bob}) : cité par Chloé dans sa copie")
    copy_of_copy = store.fork_conversation(copy.id, david)
    copied = [("d'Alice", alice), (request, bob), ("réponse", None)]
    in_the_copy = [*copied, (f"Bob (PDI) ({bob}) : cité par Chloé dans sa copie", chloe)]

    upgrade()
    upgrade()

    for conv, expected in ((conv_id, copied), (copy.id, in_the_copy), (copy_of_copy.id, in_the_copy)):
        assert [(m.content, m.author_email) for m in store.get_conversation(conv).messages] == expected


def test_the_migration_lowercases_every_address_column_of_the_model_but_those_only_ever_written_in_lowercase():
    # Why: ces tables naissent après cette migration, et n'ont jamais reçu que des adresses en minuscules.
    members = [("conversation_members", "email"), ("conversation_members", "added_by")]
    memory = [("memories", "email"), ("memory_proposals", "proposed_to")]
    already_lower = [("users", "email"), ("messages", "author_email"), *members, *memory]

    assert sorted(load_migration().STORED_ADDRESSES + already_lower) == sorted(
        (column.table.name, column.name) for column in users.email_columns()
    )
