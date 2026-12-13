"""La règle d'accès : qui est admin, qui lit, qui écrit, et le filtre SQL qui dit la même chose."""

import itertools

import pytest
from sqlalchemy import select

from web import access
from web.database import store
from web.db import get_db
from web.models import Conversation
from web.stores.conversations import join
from web.stores.records import Conversation as Record

OWNER, MEMBER, OTHER, ADMIN = "owner@example.org", "member@example.org", "other@example.org", "boss@example.org"
LEVELS = (access.RESTRICTED, access.SHARED, access.OPEN)
PEOPLE = (OWNER, OWNER.upper(), MEMBER, MEMBER.upper(), OTHER, ADMIN, None, "")
MEMBERS = {OWNER, OWNER.upper(), MEMBER, MEMBER.upper()}

READS = {
    access.RESTRICTED: MEMBERS | {ADMIN},
    access.SHARED: set(PEOPLE),
    access.OPEN: set(PEOPLE),
}
SHOWN_IN_LISTS = READS | {access.RESTRICTED: MEMBERS}
WRITES = {
    access.RESTRICTED: MEMBERS,
    access.SHARED: MEMBERS,
    access.OPEN: set(PEOPLE),
}


@pytest.fixture(autouse=True)
def admins(mocker):
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])


@pytest.mark.parametrize("email, admin", [(ADMIN, True), (OTHER, False), (None, False)])
def test_admin_is_whoever_the_configured_list_names(email, admin):
    assert access.is_admin(email) is admin


@pytest.mark.parametrize("level, email", itertools.product(LEVELS, PEOPLE))
def test_who_reads_and_who_writes_at_each_level(level, email):
    conv = Record(user_id=OWNER, access=level, members=[MEMBER])

    assert access.can_read(conv, email) is (email in READS[level])
    assert access.can_write(conv, email) is (email in WRITES[level])


@pytest.mark.parametrize("level, email", itertools.product(LEVELS, PEOPLE))
def test_what_a_list_shows_is_what_one_reads_without_being_an_admin(level, email):
    conv = Record(user_id=OWNER, access=level, members=[MEMBER])

    assert access.can_read_as_anyone(conv, email) is (email in SHOWN_IN_LISTS[level])


@pytest.mark.parametrize("level", LEVELS)
def test_nobody_owns_a_conversation_without_owner(level):
    conv = Record(user_id=None, access=level)

    assert not access.is_owner(conv, None)
    assert access.can_write(conv, OTHER) is (level == access.OPEN)


@pytest.mark.parametrize("email", PEOPLE)
def test_a_guest_is_a_member_who_does_not_own_the_conversation(email):
    conv = Record(user_id=OWNER, access=access.SHARED, members=[MEMBER])

    assert access.is_guest(conv, email) is (email in {MEMBER, MEMBER.upper()})
    assert access.is_member(conv, email) is (email in MEMBERS)
    assert access.mention_adds(conv, email) is (email in {OWNER, OWNER.upper()})


def conversations_of_every_kind() -> dict:
    """Une conversation par réglage, par propriétaire, avec et sans membre."""
    made = {}
    for level, owner, guest in itertools.product(LEVELS, (OWNER, OWNER.title(), OTHER, None, ""), (MEMBER, None)):
        conv = store.create_conversation(user_id=owner)
        store.update_conversation(conv.id, access=level)
        if guest:
            with get_db() as session:
                join(session, session.get(Conversation, conv.id), guest)
        made[conv.id] = store.get_conversation(conv.id, include_messages=False)
    return made


def listed(made: dict, sql_filter) -> set[str]:
    with get_db() as session:
        return set(session.scalars(select(Conversation.id).where(Conversation.id.in_(made), sql_filter)))


@pytest.mark.integration
@pytest.mark.usefixtures("_db")
@pytest.mark.parametrize("email", PEOPLE)
def test_the_sql_filter_lists_exactly_what_the_rule_lets_read(email):
    made = conversations_of_every_kind()

    readable = listed(made, access.readable_by(email, as_admin=True))

    assert readable == {conv_id for conv_id, conv in made.items() if access.can_read(conv, email)}
    assert len(readable) < len(made) or email == ADMIN


@pytest.mark.integration
@pytest.mark.usefixtures("_db")
@pytest.mark.parametrize("email", PEOPLE)
def test_the_sql_filter_of_lists_shows_exactly_what_the_rule_lets_read_without_being_an_admin(email):
    made = conversations_of_every_kind()

    shown = listed(made, access.readable_by(email, as_admin=False))

    assert shown == {conv_id for conv_id, conv in made.items() if access.can_read_as_anyone(conv, email)}
    assert len(shown) < len(made)


@pytest.mark.integration
@pytest.mark.usefixtures("_db")
@pytest.mark.parametrize("email", PEOPLE)
def test_the_sql_filter_of_members_lists_exactly_the_conversations_the_rule_calls_them_a_guest_of(email):
    made = conversations_of_every_kind()

    joined = listed(made, access.member_is(email))

    assert joined == {conv_id for conv_id, conv in made.items() if access.is_guest(conv, email)}
    assert bool(joined) is (email in {MEMBER, MEMBER.upper()})
