"""Preuves navigateur — la carte Garder / Ignorer que pose l'agent, et ce qu'en voit une autre personne."""

import uuid
from collections.abc import Callable

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.browser

BUTTONS = ".memory-card button"


def test_dod_5_keeping_a_card_replaces_its_buttons_by_its_state(
    conversation: str, ask: Callable[[str], None], page: Page
):
    said = f"Je suis {uuid.uuid4().hex}"
    ask(f"[memory] {said}")
    card = page.locator(".memory-card")
    expect(card).to_contain_text(said)
    expect(page.locator(".event-final-answer")).to_have_count(2)

    card.get_by_role("button", name="Garder").click()

    for _ in range(2):
        expect(card).to_contain_text("Gardé en mémoire")
        expect(page.locator(BUTTONS)).to_have_count(0)
        page.reload(wait_until="domcontentloaded")


def test_dod_5_ignoring_a_card_says_so(conversation: str, ask: Callable[[str], None], page: Page):
    ask(f"[memory] Je suis {uuid.uuid4().hex}")
    page.locator(".memory-card").get_by_role("button", name="Ignorer").click()
    expect(page.locator(".memory-card")).to_contain_text("Ignoré")
    expect(page.locator(BUTTONS)).to_have_count(0)


def test_dod_6_someone_else_sees_neither_the_buttons_nor_the_text(
    conversation: str, ask: Callable[[str], None], page: Page, page_as: Callable[[str], Page]
):
    said = f"Je suis {uuid.uuid4().hex}"
    ask(f"[memory] {said}")
    expect(page.locator(BUTTONS)).to_have_count(2)

    other = page_as(f"{uuid.uuid4().hex[:8]}@example.org")
    other.goto(f"/c/{conversation}", wait_until="domcontentloaded")

    expect(other.locator(".memory-card")).to_contain_text("En attente")
    expect(other.locator(".memory-card")).not_to_contain_text(said)
    expect(other.locator(BUTTONS)).to_have_count(0)


def test_a_refused_decision_is_said_in_the_card_and_can_be_tried_again(
    conversation: str, ask: Callable[[str], None], page: Page
):
    ask(f"[memory] Je suis {uuid.uuid4().hex}")
    page.route("**/api/memories/proposals/**", lambda route: route.abort())
    keep = page.locator(".memory-card").get_by_role("button", name="Garder")
    keep.click()
    expect(page.locator(".memory-card [role=alert]")).to_contain_text("Erreur réseau")

    page.unroute("**/api/memories/proposals/**")
    keep.click()
    expect(page.locator(".memory-card")).to_contain_text("Gardé en mémoire")
