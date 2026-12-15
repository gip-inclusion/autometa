"""Preuves navigateur — qui a écrit chaque question, l'heure au survol, un trait à chaque nouveau jour."""

import re
import uuid
from collections.abc import Callable
from datetime import timedelta

import pytest
from playwright.sync_api import Locator, Page, expect
from sqlalchemy import delete, update

from web import users
from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import Message, User

pytestmark = pytest.mark.browser


def label(block: Locator) -> str:
    return block.evaluate("block => getComputedStyle(block, '::before').content")


def test_a_turn_played_live_is_the_reader_s_own_and_draws_its_day_once(
    conversation: str, ask: Callable[[str], None], page: Page
):
    ask("Deuxième question")
    expect(page.locator(".event-final-answer")).to_have_count(2)

    for _ in range(2):
        expect(page.locator(".event-day")).to_have_count(1)
        expect(page.locator(".event-user[data-author='Vous']")).to_have_count(2)
        assert page.locator("#chatOutput > *").first.get_attribute("class") == "event-day"
        page.reload(wait_until="domcontentloaded")


def test_the_time_of_a_message_shows_while_the_pointer_is_on_it(conversation: str, page: Page):
    question, answer = page.locator(".event-user").first, page.locator(".event-assistant").first
    assert label(question) == '"Vous"'

    question.hover()
    assert re.fullmatch(r'"Vous" " · " "\d\d:\d\d"|"Vous · \d\d:\d\d"', label(question))
    answer.hover()
    assert re.fullmatch(r'"\d\d:\d\d"', label(answer))


def test_a_question_of_someone_else_carries_their_name_and_each_day_its_line(visit: Callable[[str], None], page: Page):
    author = f"camille.{uuid.uuid4().hex[:8]}@example.org"
    users.seen(author, "Camille Martin")
    conv = store.create_conversation(user_id=author)
    asked = [store.add_message(conv.id, "user", f"Question {n}").id for n in (1, 2)]
    store.add_message(conv.id, "assistant", "Réponse")
    with get_db() as session:
        session.execute(update(Message).where(Message.id == asked[0]).values(timestamp=utcnow() - timedelta(days=3)))

    try:
        visit(f"/c/{conv.id}")

        expect(page.locator(".event-user[data-author='Camille Martin']")).to_have_count(2)
        assert label(page.locator(".event-user").first) == '"Camille Martin"'
        expect(page.locator(".event-day")).to_have_count(2)
    finally:
        store.delete_conversation(conv.id)
        with get_db() as session:
            session.execute(delete(User).where(User.email == author))
