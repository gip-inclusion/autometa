"""Parcours de navigateur — la même suite contre une URL locale ou contre une review app."""

import os
import re
import uuid
from collections.abc import Callable, Iterator
from functools import partial

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.identity import signed_in

# La cible et les identifiants viennent de l'environnement du runner, pas de web/config.py :
# la suite s'exécute hors du processus servi, et ne connaît de l'application que son URL.
BASE_URL = os.environ.get("E2E_BASE_URL", "http://127.0.0.1:8000")
HTTP_CREDENTIALS = os.environ.get("E2E_HTTP_CREDENTIALS", "")
# « adresse:mot de passe » d'un compte du fournisseur d'identité local, quand la cible connecte elle-même.
LOGIN = os.environ.get("E2E_LOGIN", "")
REFUSED_LOGIN = os.environ.get("E2E_REFUSED_LOGIN", "")
# La durée de session de la cible, quand elle est assez courte pour être attendue (SESSION_SECONDS du serveur).
SESSION_SECONDS = int(os.environ.get("E2E_SESSION_SECONDS") or 0)


@pytest.fixture(scope="session")
def base_url():
    return BASE_URL


def sign_in(page: Page, login: str) -> None:
    """Remplit le formulaire du fournisseur d'identité local (tests/oidc_provider.py) où la page a été envoyée."""
    email, _, password = login.partition(":")
    page.locator("input[name=email]").fill(email)
    page.locator("input[name=password]").fill(password)
    page.locator("button[type=submit]").click()


@pytest.fixture(scope="session")
def signed_in_state(browser: Browser) -> dict | None:
    """La session d'une personne connectée par Autometa (AUTH_MODE=app), ouverte une fois pour toute la suite."""
    if not LOGIN:
        return None
    context = browser.new_context(base_url=BASE_URL)
    page = context.new_page()
    page.goto("/api/auth/status")
    sign_in(page, LOGIN)
    page.wait_for_url(f"{BASE_URL}/api/auth/status")
    state = context.storage_state()
    context.close()
    return state


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args, signed_in_state):
    """Le seul point d'entrée « connecté en tant que » des parcours : la session d'Autometa, ou le secret du proxy."""
    if signed_in_state:
        return {**browser_context_args, "storage_state": signed_in_state}
    if not HTTP_CREDENTIALS:
        return browser_context_args
    username, _, password = HTTP_CREDENTIALS.partition(":")
    return {**browser_context_args, "http_credentials": {"username": username, "password": password}}


def writing_from_its_origin(context: BrowserContext) -> BrowserContext:
    """Le contexte dont le client de requêtes (page.request) écrit sous l'origine de la cible."""
    # Why: ce client n'envoie ni Sec-Fetch-Site ni Origin ; il prépare et nettoie les données au nom de la page,
    # donc sous son origine. Le navigateur pose la sienne lui-même : ses requêtes ne sont pas touchées.
    client = context.request
    for verb in ("post", "put", "patch", "delete"):
        setattr(client, verb, partial(getattr(client, verb), headers={"Origin": BASE_URL.rstrip("/")}))
    return context


@pytest.fixture
def context(context: BrowserContext) -> BrowserContext:
    return writing_from_its_origin(context)


@pytest.fixture
def visit(page: Page) -> Callable[[str], None]:
    """Navigue sans attendre les CDN tiers du thème : leur disponibilité n'est pas ce qu'on teste."""

    def _visit(path: str) -> None:
        page.goto(path, wait_until="domcontentloaded")

    return _visit


@pytest.fixture
def page_as(browser: Browser, browser_context_args: dict) -> Iterator[Callable[[str], Page]]:
    """Une page de plus, ouverte au nom d'une autre personne que celle du parcours."""
    opened = []

    def _page_as(email: str) -> Page:
        person = browser_context_args | {"extra_http_headers": signed_in(email)["headers"]}
        opened.append(writing_from_its_origin(browser.new_context(**person)))
        return opened[-1].new_page()

    yield _page_as
    for context in opened:
        context.close()


@pytest.fixture
def fake_agent(page: Page) -> None:
    """Les tours ne se jouent que contre le moteur factice : ailleurs ils dépenseraient un vrai modèle."""
    if page.request.get("/api/auth/status").json().get("backend") != "fake":
        pytest.skip("cible servie sans AGENT_BACKEND=fake")


@pytest.fixture
def ask(page: Page) -> Callable[[str], None]:
    """Envoie un message par la barre de saisie."""

    def _ask(text: str) -> None:
        page.locator("#chatInput").fill(text)
        page.locator("#chatSendBtn").click()

    return _ask


@pytest.fixture
def conversation(fake_agent, visit: Callable[[str], None], ask: Callable[[str], None], page: Page) -> Iterator[str]:
    """Une conversation dont le premier tour (agent factice) est terminé ; un tour laissé en cours est arrêté."""
    visit("/c/new")
    ask("Première question")
    expect(page.locator(".event-final-answer")).to_contain_text("Réponse factice : Première question", timeout=15000)
    conversation_id = re.search(r"/c/([^/?#]+)", page.url).group(1)
    yield conversation_id
    page.request.post(f"/api/conversations/{conversation_id}/cancel")


@pytest.fixture
def report(page: Page) -> Iterator[Callable[[str], int]]:
    """Crée des rapports par la surface HTTP de l'application et les supprime en fin de test, réussi ou non."""
    created = []

    def create(content: str) -> int:
        response = page.request.post("/api/reports", data={"title": f"Rapport {uuid.uuid4()}", "content": content})
        assert response.status == 201, response.text()
        created.append(response.json()["id"])
        return created[-1]

    yield create
    for report_id in created:
        page.request.delete(f"/api/reports/{report_id}")
