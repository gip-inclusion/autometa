"""La règle d'accès : qui est admin, qui lit, qui écrit, et le filtre SQL qui dit la même chose."""

import itertools

import pytest
from sqlalchemy import select

from web import access
from web.database import store
from web.db import get_db
from web.models import Conversation
from web.stores.records import Conversation as Record

OWNER, OTHER, ADMIN = "owner@example.org", "other@example.org", "boss@example.org"
LEVELS = (access.RESTRICTED, access.SHARED, access.OPEN)
PEOPLE = (OWNER, OWNER.upper(), OTHER, ADMIN, None, "")

READS = {
    access.RESTRICTED: {OWNER, OWNER.upper(), ADMIN},
    access.SHARED: set(PEOPLE),
    access.OPEN: set(PEOPLE),
}
WRITES = {
    access.RESTRICTED: {OWNER, OWNER.upper()},
    access.SHARED: {OWNER, OWNER.upper()},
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
    conv = Record(user_id=OWNER, access=level)

    assert access.can_read(conv, email) is (email in READS[level])
    assert access.can_write(conv, email) is (email in WRITES[level])


@pytest.mark.parametrize("level", LEVELS)
def test_nobody_owns_a_conversation_without_owner(level):
    conv = Record(user_id=None, access=level)

    assert not access.is_owner(conv, None)
    assert access.can_write(conv, OTHER) is (level == access.OPEN)


@pytest.mark.integration
@pytest.mark.usefixtures("_db")
@pytest.mark.parametrize("email", PEOPLE)
def test_the_sql_filter_lists_exactly_what_the_rule_lets_read(email):
    made = {}
    for level, owner in itertools.product(LEVELS, (OWNER, OTHER, None, "")):
        conv = store.create_conversation(user_id=owner)
        store.update_conversation(conv.id, access=level)
        made[conv.id] = store.get_conversation(conv.id, include_messages=False)

    with get_db() as session:
        listed = set(
            session.scalars(select(Conversation.id).where(Conversation.id.in_(made), access.readable_by(email)))
        )

    assert listed == {conv_id for conv_id, conv in made.items() if access.can_read(conv, email)}
    assert len(listed) < len(made) or email == ADMIN
