"""Tests de la table users : le passage d'une personne."""

import pytest
from sqlalchemy import select

from web import users
from web.db import get_db
from web.models import User

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


@pytest.fixture(autouse=True)
def fresh():
    users.noted.clear()
    with get_db() as session:
        session.query(User).delete()


def known(email: str):
    with get_db() as session:
        columns = (User.name, User.slack_id, User.first_seen_at, User.last_seen_at)
        return session.execute(select(*columns).where(User.email == email)).one_or_none()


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
