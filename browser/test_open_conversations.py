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
