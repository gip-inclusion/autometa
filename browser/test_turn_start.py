"""Preuve navigateur — un envoi pendant un tour que la page ignorait attend la fin de ce tour, sans erreur ni renvoi."""

from collections.abc import Callable

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.browser


def test_a_send_during_a_turn_the_page_did_not_know_of_waits_and_is_answered_once_that_turn_ends(
    conversation: str, ask: Callable[[str], None], page: Page
):
    questions = ["Première question", "[slow:4] tour lancé ailleurs", "Question de l'onglet en retard"]
    started = page.request.post(f"/api/conversations/{conversation}/messages", data={"content": questions[1]})
    assert started.json()["status"] == "started", started.text()

    ask(questions[2])

    expect(page.locator("#chatQueue .event-queued")).to_have_text([questions[2]])
    expect(page.locator(".event-error")).to_have_count(0)
    expect(page.locator("#chatInput")).to_have_value("")
    expect(page.locator("#chatOutput .event-user")).to_have_text(questions[:2])
    expect(page.locator("#chatCancelBtn")).to_be_visible()
    expect(page.locator("#chatSendBtn")).to_have_attribute("title", "Envoyer plus tard")

    expect(page.locator(".event-final-answer")).to_have_count(3, timeout=20000)
    expect(page.locator(".event-final-answer").last).to_contain_text(f"Réponse factice : {questions[2]}")
    expect(page.locator("#chatOutput .event-user")).to_have_text(questions)
    expect(page.locator("#chatQueue > *")).to_have_count(0)
    expect(page.locator("#chatCancelBtn")).to_be_hidden()
    expect(page.locator(".event-error")).to_have_count(0)
    expect(page.locator("#chatInput")).to_have_value("")
