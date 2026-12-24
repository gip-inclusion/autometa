"""Un tour complet contre le moteur factice : envoyer, recevoir, s'arrêter."""

from collections.abc import Callable

import pytest
from playwright.sync_api import BrowserContext, Page, expect

pytestmark = [pytest.mark.browser, pytest.mark.usefixtures("fake_agent")]


def test_a_turn_streams_the_fake_answer(page: Page, visit, ask: Callable[[str], None]):
    visit("/c/new")
    ask("bonjour")
    expect(page.locator("#chatOutput")).to_contain_text("Réponse factice : bonjour", timeout=15000)
    expect(page.locator("#chatSendBtn")).to_be_enabled()


def test_stop_ends_a_hanging_turn_on_the_server(page: Page, visit, ask: Callable[[str], None]):
    visit("/c/new")
    ask("[tools:1] [hang] attends")
    expect(page.locator(".action-pill").first).to_be_attached(timeout=15000)

    with page.expect_response("**/cancel") as cancel:
        page.locator("#chatCancelBtn").click()
    assert cancel.value.json()["status"] == "cancelled"

    page.reload(wait_until="domcontentloaded")
    expect(page.locator("#chatOutput")).to_contain_text("Interrompu", timeout=10000)
    expect(page.locator("#chatOutput")).not_to_contain_text("Réponse factice")
    expect(page.locator("#chatSendBtn")).to_be_enabled()
    expect(page.locator(".event-error")).to_have_count(0)


@pytest.mark.parametrize(
    ("question", "said"),
    [
        ("[silent] attends", "L'agent a terminé sans écrire de réponse."),
        ("[error] attends", "Une erreur est survenue côté agent : Erreur factice."),
    ],
)
def test_a_turn_without_an_answer_says_why_and_offers_to_ask_again(
    page: Page, visit, ask: Callable[[str], None], question: str, said: str
):
    visit("/c/new")
    ask(question)
    expect(page.locator(".event-final-answer")).to_have_text(said, timeout=15000)
    offer = page.locator("#recoveryMessage")
    expect(offer).to_contain_text("La réponse n'a pas abouti.")

    page.reload(wait_until="domcontentloaded")
    expect(offer).to_have_count(1)
    offer.get_by_role("button", name="Réessayer").click()

    expect(page.locator(".event-final-answer")).to_have_count(2, timeout=15000)
    expect(page.locator(".event-user")).to_have_count(2)
    expect(offer).to_have_count(1)
    expect(page.locator("#chatOutput > :last-child")).to_have_id("recoveryMessage")

    ask("bonjour")
    expect(page.locator(".event-final-answer").last).to_contain_text("Réponse factice : bonjour", timeout=15000)
    expect(offer).to_have_count(0)


def test_a_tab_left_behind_does_not_ask_again_what_another_one_already_did(
    page: Page, context: BrowserContext, visit, ask: Callable[[str], None]
):
    visit("/c/new")
    ask("[error] attends")
    expect(page.locator("#recoveryMessage")).to_be_visible(timeout=15000)
    left = context.new_page()
    # Why: une page au premier plan se met à jour toute seule ; seul un onglet caché garde son ancien bouton.
    left.add_init_script("Object.defineProperty(document, 'hidden', { get: () => true })")
    left.goto(page.url, wait_until="domcontentloaded")
    expect(left.locator("#recoveryMessage")).to_be_visible()
    page.locator("#recoveryMessage").get_by_role("button", name="Réessayer").click()
    expect(page.locator(".event-final-answer")).to_have_count(2, timeout=15000)

    sent = []
    left.on("request", lambda request: sent.append(request.url) if request.method == "POST" else None)
    left.locator("#recoveryMessage").get_by_role("button", name="Réessayer").click()

    expect(left.locator(".event-final-answer")).to_have_count(2, timeout=15000)
    expect(left.locator("#recoveryMessage")).to_be_visible()
    assert not [url for url in sent if url.endswith("/messages")]
