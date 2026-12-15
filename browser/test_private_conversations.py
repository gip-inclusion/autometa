"""Preuves navigateur — une conversation privée : qui la voit, la page de qui la regardait, le refus, l'admin."""

import re
from collections.abc import Callable

import pytest
from playwright.sync_api import Page, expect

from browser.test_sharing import Person, add_through_the_field, known_person, open_conversation, open_panel

pytestmark = pytest.mark.browser

__all__ = ["known_person"]

REFUSED = "Vous n'avez pas accès à cette conversation. Demandez à l'un de ses membres de vous ajouter."


def make_private(page: Page) -> None:
    """La propriétaire, panneau ouvert, choisit Privé : le bouton le dit aussitôt."""
    page.locator("#convSharePanel input[name=access][value=restricted]").click()
    expect(page.locator("#convShareBtn")).to_have_attribute("data-access", "restricted")
    expect(page.locator("#convShareBtn")).to_contain_text("Privé")


def listed(page: Page, conversation: str, query: str = ""):
    """La ligne de la conversation dans la vue des conversations de cette personne."""
    page.goto(f"/conversations?show=convos{query}", wait_until="domcontentloaded")
    return page.locator(f'#main a[href="/c/{conversation}"]')


def test_going_private_while_someone_watches_replaces_their_page_with_the_refusal(
    conversation: str, page: Page, page_as: Callable[[str], Page], known_person: Callable[..., Person]
):
    noa, sacha = known_person(), known_person("Sacha" + known_person().first_name[3:])
    member, watcher = page_as(noa.email), page_as(sacha.email)
    open_conversation(page, conversation)
    open_panel(page)
    add_through_the_field(page, noa)
    page.keyboard.press("Escape")
    expect(listed(watcher, conversation)).to_have_count(1)
    expect(listed(watcher, conversation).locator(".conv-item-lock")).to_have_count(0)

    open_conversation(page, conversation)
    page.locator("#chatInput").fill("Détaille [slow:12]")
    page.locator("#chatSendBtn").click()
    expect(page.locator("#chatOutput")).to_contain_text("Morceau 1.", timeout=15000)
    open_conversation(watcher, conversation)
    open_conversation(member, conversation)
    expect(watcher.locator("#chatOutput")).to_contain_text("Morceau 2.", timeout=15000)

    open_panel(page)
    make_private(page)
    # Why: le flux de qui regardait s'arrête au signal du réglage, et sa page laisse aussitôt place au refus.
    expect(watcher.locator("main")).to_contain_text(REFUSED, timeout=10000)
    expect(watcher.locator("body")).not_to_contain_text("Morceau")
    assert re.search(rf"/c/{conversation}$", watcher.url)
    expect(member.locator(".event-final-answer").last).to_contain_text("Réponse factice : Détaille", timeout=30000)
    expect(page.locator(".event-final-answer").last).to_contain_text("Réponse factice : Détaille", timeout=30000)
    watcher.locator("#requestAccess").click()
    # Why: hors production, personne ne reçoit de message Slack : la page le dit au lieu de « Demande envoyée. ».
    expect(watcher.locator("#accessRequested")).to_contain_text("La demande n'a pas pu être envoyée.")
    expect(watcher.locator("#requestAccess")).to_have_count(0)

    expect(listed(watcher, conversation)).to_have_count(0)
    expect(listed(watcher, conversation, "&q=factice")).to_have_count(0)
    expect(listed(member, conversation).locator(".conv-item-lock")).to_have_count(1)
    expect(listed(page, conversation).locator(".conv-item-lock")).to_have_count(1)
    open_conversation(member, conversation)
    expect(member.locator("#convShareBtn")).to_contain_text("Privé")
    expect(member.locator("#chatInput")).to_be_visible()


def test_a_page_at_rest_gives_way_to_the_refusal_when_its_conversation_goes_private(
    conversation: str, page: Page, page_as: Callable[[str], Page], known_person: Callable[..., Person]
):
    watcher = page_as(known_person().email)
    open_conversation(watcher, conversation)
    expect(watcher.locator(".event-final-answer")).to_contain_text("Réponse factice : Première question")
    open_conversation(page, conversation)
    open_panel(page)

    make_private(page)

    # Why: une page au repos demande toutes les cinq secondes si un tour a commencé ; refusée, elle se recharge.
    expect(watcher.locator("main")).to_contain_text(REFUSED, timeout=15000)
    expect(watcher.locator("body")).not_to_contain_text("Réponse factice")


def test_a_link_followed_to_a_conversation_gone_private_lands_on_the_refusal(
    conversation: str, page: Page, page_as: Callable[[str], Page], known_person: Callable[..., Person]
):
    watcher = page_as(known_person().email)
    row = listed(watcher, conversation)
    expect(row).to_have_count(1)
    open_conversation(page, conversation)
    open_panel(page)
    make_private(page)

    row.click()

    expect(watcher.locator("main")).to_contain_text(REFUSED)
    assert re.search(rf"/c/{conversation}$", watcher.url)


# Why: skip quand la cible ne sert pas la page à un administrateur : l'option n'est offerte qu'à lui.
def test_an_admin_finds_the_private_conversations_of_others_only_on_request_and_reads_without_writing(
    fake_agent, page: Page, page_as: Callable[[str], Page], known_person: Callable[..., Person]
):
    page.goto("/conversations?show=convos", wait_until="domcontentloaded")
    if not page.locator("#everyConversation").count():
        pytest.skip("la cible n'est pas servie à un administrateur")
    owner = page_as(known_person().email)
    owner.goto("/c/new", wait_until="domcontentloaded")
    owner.locator("#chatInput").fill("Question privée")
    owner.locator("#chatSendBtn").click()
    expect(owner.locator(".event-final-answer")).to_contain_text("Réponse factice : Question privée", timeout=15000)
    conversation = re.search(r"/c/([^/?#]+)", owner.url).group(1)
    open_panel(owner)
    make_private(owner)

    expect(listed(page, conversation)).to_have_count(0)
    page.locator("#everyConversation input").check()
    row = page.locator(f'#main a[href="/c/{conversation}"]')
    expect(row.locator(".conv-item-lock")).to_have_count(1)
    assert "toutes=1" in page.url

    row.click()
    expect(page.locator("#adminReading")).to_have_text("Lecture en tant qu'admin.")
    expect(page.locator("#chatInput")).to_have_count(0)
    open_panel(page)
    for radio in page.locator("#convSharePanel input[name=access]").all():
        expect(radio).to_be_disabled()
    expect(page.locator("#convShareAdd, .conv-share-remove")).to_have_count(0)
    owner.request.delete(f"/api/conversations/{conversation}")
