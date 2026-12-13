"""Preuves navigateur — une conversation ouverte : sa propriétaire l'ouvre, une autre personne y écrit."""

import uuid
from collections.abc import Callable

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.browser


def open_to_others(page: Page) -> None:
    page.locator("#convAccessBtn").click()
    expect(page.locator("#convAccessLabel")).to_have_text("Ouverte")


def at_rest(person: Page, conversation: str) -> Page:
    """La page d'une personne sur la conversation, chargée alors qu'aucun tour n'y tourne."""
    person.goto(f"/c/{conversation}", wait_until="domcontentloaded")
    expect(person.locator("#chatSendBtn")).to_have_attribute("title", "Envoyer")
    expect(person.locator("#chatCancelBtn")).to_be_hidden()
    return person


def send(person: Page, text: str) -> None:
    person.locator("#chatInput").fill(text)
    person.locator("#chatSendBtn").click()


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
    queued = guest.request.post(f"/api/conversations/{conversation}/messages", data={"content": "Question de Noa"})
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


def test_three_people_see_each_other_s_turns_without_reloading_and_each_is_answered_under_their_own_name(
    conversation: str, ask: Callable[[str], None], page: Page, page_as: Callable[[str], Page]
):
    noa, sacha = (f"{first}.{uuid.uuid4().hex[:8]}" for first in ("noa", "sacha"))
    questions = [
        "Première question",
        "[slow:12] Question de la propriétaire",
        "[who] Question de Noa",
        "[who] Question de Sacha",
    ]
    open_to_others(page)
    guests = [at_rest(page_as(f"{name}@example.org"), conversation) for name in (noa, sacha)]

    ask(questions[1])
    for guest in guests:
        expect(guest.locator("#chatOutput .event-user")).to_have_text(questions[:2], timeout=10000)
        expect(guest.locator("#chatCancelBtn")).to_be_visible()

    for guest, question in zip(guests, questions[2:]):
        send(guest, question)
        expect(guest.locator("#chatQueue .event-queued")).to_have_text([question])
    waiting = [f"{name} a un message en attente." for name in (noa, sacha)]
    expect(page.locator("#chatQueue .queue-others")).to_have_text(waiting)
    for guest, other, hidden in zip(guests, reversed(waiting), reversed(questions[2:])):
        expect(guest.locator("#chatQueue .queue-others")).to_have_text([other])
        expect(guest.locator("#chatQueue")).not_to_contain_text(hidden)
    for question in questions[2:]:
        expect(page.locator("#chatQueue")).not_to_contain_text(question)
    for anyone in (page, *guests):
        expect(anyone.locator("#chatOutput .event-user")).to_have_count(2)
        expect(anyone.locator(".event-error")).to_have_count(0)

    for anyone in (page, *guests):
        answers = anyone.locator(".event-final-answer")
        expect(answers).to_have_count(4, timeout=30000)
        expect(anyone.locator("#chatOutput .event-user")).to_have_text(questions)
        expect(answers.nth(1)).to_contain_text("Question de la propriétaire")
        expect(answers.nth(2)).to_contain_text(f"Réponse factice : {questions[2]} (au nom de {noa}@example.org)")
        expect(answers.nth(3)).to_contain_text(f"Réponse factice : {questions[3]} (au nom de {sacha}@example.org)")
        expect(anyone.locator("#chatQueue > *")).to_have_count(0)
        expect(anyone.locator("#chatCancelBtn")).to_be_hidden()
        expect(anyone.locator(".event-error")).to_have_count(0)
    for guest, question in zip(guests, questions[2:]):
        expect(guest.locator("#chatInput")).to_have_value("")
        expect(guest.locator(".event-user[data-author='Vous']")).to_have_text([question])


def test_a_message_sent_from_a_page_that_had_not_seen_the_turn_begin_waits_for_its_end(
    conversation: str, ask: Callable[[str], None], page: Page, page_as: Callable[[str], Page]
):
    questions = ["Première question", "[slow:4] Question de la propriétaire", "Question de Noa"]
    open_to_others(page)
    guest = page_as(f"noa.{uuid.uuid4().hex[:8]}@example.org")
    # Why: la page de Noa n'apprend le tour que par la réponse à son envoi, jamais par sa veille.
    guest.route("**/api/conversations/*/turn", lambda route: route.abort())
    at_rest(guest, conversation)

    ask(questions[1])
    expect(page.locator("#chatCancelBtn")).to_be_visible()
    expect(guest.locator("#chatSendBtn")).to_have_attribute("title", "Envoyer")
    send(guest, questions[2])

    expect(guest.locator("#chatQueue .event-queued")).to_have_text([questions[2]])
    expect(guest.locator(".event-error")).to_have_count(0)
    expect(guest.locator("#chatInput")).to_have_value("")
    expect(guest.locator("#chatOutput .event-user")).to_have_text(questions[:2])
    expect(guest.locator("#chatCancelBtn")).to_be_visible()
    expect(guest.locator("#loadingIndicator")).to_be_visible()

    for anyone in (page, guest):
        expect(anyone.locator(".event-final-answer")).to_have_count(3, timeout=20000)
        expect(anyone.locator(".event-final-answer").last).to_contain_text(f"Réponse factice : {questions[2]}")
        expect(anyone.locator("#chatOutput .event-user")).to_have_text(questions)
        expect(anyone.locator("#chatQueue > *")).to_have_count(0)
        expect(anyone.locator("#chatCancelBtn")).to_be_hidden()
        expect(anyone.locator("#loadingIndicator")).to_have_count(0)
        expect(anyone.locator(".event-error")).to_have_count(0)
    expect(guest.locator("#chatInput")).to_have_value("")


def test_someone_else_stops_the_owner_s_turn_and_gets_their_waiting_message_back(
    conversation: str, ask: Callable[[str], None], page: Page, page_as: Callable[[str], Page]
):
    questions = ["Première question", "[slow:30] Question de la propriétaire"]
    open_to_others(page)
    guest = at_rest(page_as(f"noa.{uuid.uuid4().hex[:8]}@example.org"), conversation)
    ask(questions[1])
    expect(page.locator("#chatCancelBtn")).to_be_visible()
    send(guest, "Question de Noa")
    expect(guest.locator("#chatQueue .event-queued")).to_have_text(["Question de Noa"])
    expect(page.locator("#chatQueue .queue-others")).to_have_count(1)

    guest.locator("#chatCancelBtn").click()

    expect(guest.locator("#chatInput")).to_have_value("Question de Noa")
    for anyone in (page, guest):
        expect(anyone.locator(".event-final-answer").last).to_contain_text("Interrompu", timeout=10000)
        expect(anyone.locator("#chatCancelBtn")).to_be_hidden()
        expect(anyone.locator("#loadingIndicator")).to_have_count(0)
        expect(anyone.locator("#chatSendBtn")).to_have_attribute("title", "Envoyer")
        expect(anyone.locator("#chatQueue > *")).to_have_count(0)
        expect(anyone.locator("#chatOutput .event-user")).to_have_text(questions)
    expect(page.locator("#chatInput")).to_have_value("")
    expect(page.locator("#chatOutput")).not_to_contain_text("Question de Noa")
