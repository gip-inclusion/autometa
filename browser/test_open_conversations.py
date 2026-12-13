"""Preuves navigateur — une conversation ouverte : qui y écrit en devient membre, et le reste une fois refermée."""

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
