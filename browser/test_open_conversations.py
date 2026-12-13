"""Preuves navigateur — une conversation ouverte : sa propriétaire l'ouvre, une autre personne y écrit."""

import uuid
from collections.abc import Callable

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.browser


def test_the_owner_opens_a_conversation_and_someone_else_writes_in_it_until_she_closes_it(
    conversation: str, page: Page, page_as: Callable[[str], Page]
):
    guest = page_as(f"noa.{uuid.uuid4().hex[:8]}@example.org")
    guest.goto(f"/c/{conversation}", wait_until="domcontentloaded")
    expect(guest.locator(".chat-bar-readonly")).to_contain_text("Consultation seule")
    expect(guest.locator("#chatInput, #convAccessBtn, #editTitleBtn")).to_have_count(0)

    page.locator("#convAccessBtn").click()
    expect(page.locator("#convAccessLabel")).to_have_text("Ouverte")
    expect(page.locator("#convAccessBtn")).to_contain_text("Réserver l'écriture")

    guest.reload(wait_until="domcontentloaded")
    expect(guest.locator("#convAccessLabel")).to_have_text("Ouverte")
    expect(guest.locator("#convAccessBtn")).to_have_count(0)
    guest.locator("#chatInput").fill("Question d'une autre personne")
    guest.locator("#chatSendBtn").click()
    expect(guest.locator(".event-final-answer").last).to_contain_text(
        "Réponse factice : Question d'une autre personne", timeout=15000
    )
    expect(guest.locator(".event-user[data-author='Vous']")).to_have_count(1)

    page.reload(wait_until="domcontentloaded")
    expect(page.locator(".event-user")).to_have_count(2)
    expect(page.locator(".event-user[data-author='Vous']")).to_have_count(1)
    page.locator("#convAccessBtn").click()
    expect(page.locator("#convAccessLabel")).to_have_count(0)

    guest.reload(wait_until="domcontentloaded")
    expect(guest.locator(".chat-bar-readonly")).to_contain_text("Consultation seule")
    expect(guest.locator("#chatInput")).to_have_count(0)


def test_a_message_sent_during_someone_else_s_turn_is_answered_by_itself_once_that_turn_ends(
    conversation: str, ask: Callable[[str], None], page: Page, page_as: Callable[[str], Page]
):
    name = f"noa.{uuid.uuid4().hex[:8]}"
    questions = ["Première question", "[slow:5] Question de la propriétaire", "Question de Noa"]
    page.locator("#convAccessBtn").click()
    expect(page.locator("#convAccessLabel")).to_have_text("Ouverte")
    ask(questions[1])
    expect(page.locator("#chatCancelBtn")).to_be_visible()

    guest = page_as(f"{name}@example.org")
    guest.goto(f"/c/{conversation}", wait_until="domcontentloaded")
    expect(guest.locator("#chatSendBtn")).to_have_attribute("title", "Envoyer plus tard")
    guest.locator("#chatInput").fill(questions[2])
    guest.locator("#chatInput").press("Enter")

    expect(guest.locator("#chatQueue .event-queued")).to_have_text([questions[2]])
    expect(page.locator("#chatQueue .queue-others")).to_have_text([f"{name} a un message en attente."])
    expect(page.locator("#chatQueue")).not_to_contain_text(questions[2])
    expect(page.locator("#chatOutput .event-user")).to_have_count(2)

    for anyone in (page, guest):
        expect(anyone.locator(".event-final-answer").last).to_contain_text(
            f"Réponse factice : {questions[2]}", timeout=20000
        )
        expect(anyone.locator("#chatOutput .event-user")).to_have_text(questions)
        expect(anyone.locator(".event-final-answer")).to_have_count(3)
        expect(anyone.locator(".event-final-answer").nth(1)).to_contain_text("Question de la propriétaire")
        expect(anyone.locator("#chatQueue > *")).to_have_count(0)
    expect(guest.locator("#chatInput")).to_have_value("")
    expect(guest.locator(".event-user[data-author='Vous']")).to_have_text([questions[2]])


def test_someone_who_can_no_longer_write_keeps_the_message_they_had_waiting_until_they_remove_it(
    conversation: str, ask: Callable[[str], None], page: Page, page_as: Callable[[str], Page]
):
    page.locator("#convAccessBtn").click()
    expect(page.locator("#convAccessLabel")).to_have_text("Ouverte")
    ask("[slow:8] Question de la propriétaire")
    expect(page.locator("#chatCancelBtn")).to_be_visible()
    guest = page_as(f"noa.{uuid.uuid4().hex[:8]}@example.org")
    guest.goto(f"/c/{conversation}", wait_until="domcontentloaded")
    queued = guest.request.post(
        f"/api/conversations/{conversation}/messages", data={"content": "Question de Noa", "queue": True}
    )
    assert queued.json()["status"] == "queued"

    page.locator("#convAccessBtn").click()
    expect(page.locator("#convAccessLabel")).to_have_count(0)
    guest.reload(wait_until="domcontentloaded")
    expect(guest.locator(".chat-bar-readonly")).to_contain_text("Consultation seule")
    expect(guest.locator("#chatQueue .event-queued")).to_have_text(["Question de Noa"])
    expect(page.locator(".event-final-answer").last).to_contain_text("Question de la propriétaire", timeout=20000)
    expect(page.locator("#chatCancelBtn")).to_be_hidden()

    handed_back = guest.locator("#chatQueue .event-returned")
    expect(handed_back).to_have_text(["Question de Noa"])
    handed_back.locator(".user-text").click()
    guest.reload(wait_until="domcontentloaded")
    expect(handed_back).to_have_text(["Question de Noa"])
    expect(guest.locator("#chatOutput .event-user")).to_have_count(2)
    handed_back.locator(".queued-remove").click()
    expect(handed_back).to_have_count(0)
    guest.reload(wait_until="domcontentloaded")
    expect(guest.locator(".event-final-answer").last).to_be_visible()
    expect(handed_back).to_have_count(0)
