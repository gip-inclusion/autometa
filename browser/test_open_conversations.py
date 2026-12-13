"""Preuves navigateur — une conversation ouverte : qui y écrit en devient membre, et les messages en attente partent seuls."""

import uuid
from collections.abc import Callable

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.browser

READ_ONLY = "Lecture seule. Dupliquez la conversation pour continuer de votre côté."


def someone() -> str:
    return f"noa.{uuid.uuid4().hex[:8]}@example.org"


def ask_as(page: Page, text: str) -> None:
    page.locator("#chatInput").fill(text)
    page.locator("#chatSendBtn").click()
    expect(page.locator(".event-final-answer").last).to_contain_text(f"Réponse factice : {text}", timeout=15000)


def set_access(page: Page, level: str, word: str) -> None:
    """La propriétaire, panneau ouvert, choisit un réglage : le bouton le dit, le panneau reste ouvert."""
    page.locator(f"#convSharePanel input[name=access][value={level}]").click()
    expect(page.locator("#convShareBtn")).to_have_attribute("data-access", level)
    expect(page.locator("#convShareBtn")).to_contain_text(word)
    expect(page.locator("#convSharePanel")).to_be_visible()
    expect(page.locator(f"#convSharePanel input[name=access][value={level}]")).to_be_checked()


def test_whoever_writes_in_an_open_conversation_stays_a_member_once_the_owner_closes_it(
    conversation: str, page: Page, page_as: Callable[[str], Page]
):
    writer_email = someone()
    writer, reader = page_as(writer_email), page_as(someone())
    for guest in (writer, reader):
        guest.goto(f"/c/{conversation}", wait_until="domcontentloaded")
        expect(guest.locator(".chat-bar-readonly")).to_contain_text(READ_ONLY)
        expect(guest.locator("#chatInput, #editTitleBtn")).to_have_count(0)
        expect(guest.locator("#convShareBtn")).to_have_attribute("data-access", "shared")

    page.goto(f"/c/{conversation}", wait_until="domcontentloaded")
    page.locator("#convShareBtn").click()
    set_access(page, "open", "Ouvert")
    expect(page.locator("#convShareCount")).to_have_count(0)

    for guest in (writer, reader):
        guest.reload(wait_until="domcontentloaded")
        expect(guest.locator("#convShareBtn")).to_have_attribute("data-access", "open")
        expect(guest.locator("#chatInput")).to_be_visible()
    ask_as(writer, "Question d'une autre personne")
    expect(writer.locator(".event-user[data-author='Vous']")).to_have_count(1)

    page.reload(wait_until="domcontentloaded")
    expect(page.locator(".event-user")).to_have_count(2)
    expect(page.locator(".event-user[data-author='Vous']")).to_have_count(1)
    page.locator("#convShareBtn").click()
    expect(page.locator(f'#convShareMembers li[data-member="{writer_email}"]')).to_have_count(1)
    set_access(page, "shared", "Visible")
    expect(page.locator("#convShareCount")).to_have_text("· 2")

    writer.reload(wait_until="domcontentloaded")
    expect(writer.locator("#convShareBtn")).to_have_attribute("data-access", "shared")
    ask_as(writer, "Encore une question")
    writer.locator("#convShareBtn").click()
    expect(writer.locator("#convShareLeave")).to_be_visible()

    reader.reload(wait_until="domcontentloaded")
    expect(reader.locator(".chat-bar-readonly")).to_contain_text(READ_ONLY)
    expect(reader.locator("#forkFromNotice")).to_be_visible()
    expect(reader.locator("#chatInput")).to_have_count(0)


def test_a_message_sent_during_someone_else_s_turn_is_answered_by_itself_once_that_turn_ends(
    conversation: str, ask: Callable[[str], None], page: Page, page_as: Callable[[str], Page]
):
    name = f"noa.{uuid.uuid4().hex[:8]}"
    questions = ["Première question", "[slow:5] Question de la propriétaire", "Question de Noa"]
    joined = f"{name} a rejoint la conversation."
    page.locator("#convShareBtn").click()
    set_access(page, "open", "Ouvert")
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
    expect(page.locator("#chatOutput .event-member_joined")).to_have_text([joined])

    for anyone in (page, guest):
        expect(anyone.locator(".event-final-answer").last).to_contain_text(
            f"Réponse factice : {questions[2]}", timeout=20000
        )
        expect(anyone.locator("#chatOutput .event-user")).to_have_text(questions)
        expect(anyone.locator(".event-final-answer")).to_have_count(3)
        expect(anyone.locator(".event-final-answer").nth(1)).to_contain_text("Question de la propriétaire")
        expect(anyone.locator("#chatQueue > *")).to_have_count(0)
        anyone.reload(wait_until="domcontentloaded")
        expect(anyone.locator("#chatOutput .event-user, #chatOutput .event-member_joined")).to_have_text([
            *questions[:2],
            joined,
            questions[2],
        ])
    expect(guest.locator("#chatInput")).to_have_value("")
    expect(guest.locator(".event-user[data-author='Vous']")).to_have_text([questions[2]])


def test_someone_removed_from_a_closed_conversation_keeps_the_message_they_had_waiting_until_they_remove_it(
    conversation: str, ask: Callable[[str], None], page: Page, page_as: Callable[[str], Page]
):
    guest_email = someone()
    page.locator("#convShareBtn").click()
    set_access(page, "open", "Ouvert")
    ask("[slow:10] Question de la propriétaire")
    expect(page.locator("#chatCancelBtn")).to_be_visible()
    guest = page_as(guest_email)
    guest.goto(f"/c/{conversation}", wait_until="domcontentloaded")
    queued = guest.request.post(
        f"/api/conversations/{conversation}/messages", data={"content": "Question de Noa", "queue": True}
    )
    assert queued.json()["status"] == "queued"

    page.locator("#convShareBtn").click()
    set_access(page, "shared", "Visible")
    guest.reload(wait_until="domcontentloaded")
    expect(guest.locator("#chatInput")).to_be_visible()
    expect(guest.locator("#chatQueue .event-queued")).to_have_text(["Question de Noa"])
    page.locator(f'#convShareMembers li[data-member="{guest_email}"] .conv-share-remove').click()
    expect(page.locator(f'#convShareMembers li[data-member="{guest_email}"]')).to_have_count(0)

    guest.reload(wait_until="domcontentloaded")
    expect(guest.locator(".chat-bar-readonly")).to_contain_text(READ_ONLY)
    expect(guest.locator("#chatQueue .event-queued")).to_have_text(["Question de Noa"])
    expect(page.locator(".event-final-answer").last).to_contain_text("Question de la propriétaire", timeout=20000)
    expect(page.locator("#chatCancelBtn")).to_be_hidden()

    handed_back = guest.locator("#chatQueue .event-returned")
    expect(handed_back).to_have_text(["Question de Noa"])
    handed_back.locator(".user-text").click()
    guest.reload(wait_until="domcontentloaded")
    expect(handed_back).to_have_text(["Question de Noa"])
    expect(guest.locator("#chatOutput .event-user")).to_have_count(2)
    expect(guest.locator("#chatOutput .event-member_joined, #chatOutput .event-member_left")).to_have_count(2)
    expect(guest.locator(".event-final-answer")).to_have_count(2)
    handed_back.locator(".queued-remove").click()
    expect(handed_back).to_have_count(0)
    guest.reload(wait_until="domcontentloaded")
    expect(guest.locator(".event-final-answer").last).to_be_visible()
    expect(handed_back).to_have_count(0)
