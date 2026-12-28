"""Un tour complet contre le moteur factice : envoyer, recevoir, s'arrêter."""

from collections.abc import Callable

import pytest
from playwright.sync_api import BrowserContext, Page, expect

from web.database import store
from web.stores.turns import CLEAN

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


def test_a_tab_left_behind_does_not_ask_again_a_question_answered_since_under_the_same_id(
    page: Page, visit, ask: Callable[[str], None]
):
    # Why: une page au premier plan se met à jour toute seule ; seul un onglet caché garde son ancien bouton.
    page.add_init_script("Object.defineProperty(document, 'hidden', { get: () => true })")
    visit("/c/new")
    ask("[error] attends")
    expect(page.locator("#recoveryMessage")).to_be_visible(timeout=15000)
    conversation = page.url.split("/c/")[1].split("?")[0]
    # Why: la relance d'un admin rejoue la question sans en écrire une autre.
    assert store.restart_turn(
        conversation, store.last_user_message_id(conversation), store.get_conversation(conversation).user_id
    )
    store.add_message(conversation, "assistant", "Réponse après relance")
    store.close_turn(conversation, CLEAN)

    sent = []
    page.on("request", lambda request: sent.append(request.url) if request.method == "POST" else None)
    page.locator("#recoveryMessage").get_by_role("button", name="Réessayer").click()

    expect(page.locator("#chatOutput")).to_contain_text("Réponse après relance", timeout=15000)
    expect(page.locator("#recoveryMessage")).to_have_count(0)
    expect(page.locator(".event-user")).to_have_count(1)
    assert not [url for url in sent if url.endswith("/messages")]


def test_no_other_question_leaves_while_the_page_checks_whether_to_ask_again(
    page: Page, visit, ask: Callable[[str], None]
):
    visit("/c/new")
    ask("[error] attends")
    offer = page.locator("#recoveryMessage")
    expect(offer).to_be_visible(timeout=15000)
    held = []
    page.route("**/turn", lambda route: held.append(route))
    page.locator("#chatInput").fill("une autre question")

    with page.expect_request("**/turn"):
        offer.get_by_role("button", name="Réessayer").click()

    expect(page.locator("#chatSendBtn")).to_be_disabled()
    page.locator("#chatInput").press("Enter")
    expect(page.locator(".event-user")).to_have_count(1)
    held[0].fulfill(json={"running": False, "question": None, "unanswered": False})
    expect(page.locator("#chatSendBtn")).to_be_enabled()
    expect(page.locator("#chatInput")).to_have_value("une autre question")


def lose_the_connection(page: Page, context: BrowserContext) -> None:
    """Coupe le réseau et épuise les reprises du flux, sans attendre leurs délais."""
    context.set_offline(True)
    page.evaluate("retryCount = MAX_RETRIES; eventSource.onerror()")
    expect(page.locator("#recoveryMessage")).to_contain_text("Connexion interrompue.")


@pytest.mark.parametrize(
    ("question", "said", "offers"),
    [
        ("[slow:3] attends", "Réponse factice : [slow:3] attends", 0),
        ("[slow:3] [error] attends", "Une erreur est survenue côté agent : Erreur factice.", 1),
    ],
    ids=["réponse-écrite", "tour-en-échec"],
)
def test_a_lost_connection_taken_up_again_shows_how_the_turn_ended_without_asking_again(
    page: Page, context: BrowserContext, visit, ask: Callable[[str], None], question: str, said: str, offers: int
):
    visit("/c/new")
    ask(question)
    expect(page.locator(".event-assistant", has_text="Morceau 1.")).to_be_visible(timeout=15000)
    conversation = page.url.split("/c/")[1].split("?")[0]
    sent = []
    page.on("request", lambda request: sent.append(request.url) if request.method == "POST" else None)
    lose_the_connection(page, context)
    offer = page.locator("#recoveryMessage")

    with page.expect_event("requestfailed", lambda request: "/stream" in request.url):
        offer.get_by_role("button", name="Réessayer").click()
    expect(offer).to_contain_text("Connexion interrompue.")

    # Why: le client de requêtes ne passe pas par le réseau coupé de la page ; il voit finir le tour.
    for _ in range(50):
        if not page.request.get(f"/api/conversations/{conversation}/turn").json()["running"]:
            break
        page.wait_for_timeout(200)
    context.set_offline(False)
    offer.get_by_role("button", name="Réessayer").click()

    expect(page.locator(".event-final-answer")).to_contain_text(said, timeout=15000)
    expect(page.get_by_text("Connexion interrompue.")).to_have_count(0)
    expect(offer.filter(has_text="La réponse n'a pas abouti.")).to_have_count(offers)
    expect(page.locator(".event-user")).to_have_count(1)
    assert not [url for url in sent if url.endswith("/messages")]


def test_a_retry_clicked_offline_is_offered_again(
    page: Page, context: BrowserContext, visit, ask: Callable[[str], None]
):
    visit("/c/new")
    ask("[error] attends")
    offer = page.locator("#recoveryMessage")
    expect(offer).to_be_visible(timeout=15000)

    context.set_offline(True)
    offer.get_by_role("button", name="Réessayer").click()
    expect(page.get_by_text("Erreur de connexion")).to_be_visible()
    expect(offer).to_contain_text("La réponse n'a pas abouti.")
    expect(page.locator("#chatSendBtn")).to_be_enabled()

    context.set_offline(False)
    offer.get_by_role("button", name="Réessayer").click()
    expect(page.locator(".event-final-answer")).to_have_count(2, timeout=15000)
