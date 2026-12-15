"""Connexion par Autometa (AUTH_MODE=app) contre le fournisseur d'identité local : entrer, être refusé, sortir."""

import pytest
from playwright.sync_api import Browser, Page, expect

from browser.conftest import BASE_URL, LOGIN, REFUSED_LOGIN, SESSION_SECONDS, sign_in

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(not LOGIN, reason="cible servie sans connexion par Autometa (E2E_LOGIN absent)"),
]


@pytest.fixture
def anonymous(browser: Browser):
    """Un navigateur sans session : la suite, elle, est déjà connectée."""
    context = browser.new_context(base_url=BASE_URL)
    yield context.new_page()
    context.close()


def test_a_page_asked_without_a_session_comes_back_after_login_with_the_name_and_a_way_out(anonymous: Page):
    anonymous.goto("/c/new?depuis=connexion")
    expect(anonymous.locator("input[name=password]")).to_be_visible()

    sign_in(anonymous, LOGIN)

    expect(anonymous).to_have_url(f"{BASE_URL}/c/new?depuis=connexion")
    session = anonymous.locator("#sidebar .sidebar-session")
    expect(session.locator(".sidebar-session-name")).to_have_attribute("title", LOGIN.partition(":")[0])
    expect(session.get_by_role("button", name="Se déconnecter")).to_be_visible()


def test_logging_out_closes_the_session_and_the_next_page_asks_to_sign_in_again(anonymous: Page):
    anonymous.goto("/")
    sign_in(anonymous, LOGIN)
    expect(anonymous).to_have_url(f"{BASE_URL}/")

    anonymous.locator("#sidebar").get_by_role("button", name="Se déconnecter").click()

    expect(anonymous.get_by_role("heading", name="Vous êtes déconnecté")).to_be_visible()
    assert anonymous.request.get("/api/conversations/running").status == 401
    anonymous.get_by_role("link", name="Se reconnecter").click()
    expect(anonymous.locator("input[name=password]")).to_be_visible()


@pytest.mark.skipif(not REFUSED_LOGIN, reason="E2E_REFUSED_LOGIN absent")
def test_an_address_outside_the_entry_rule_is_refused_and_gets_no_session(anonymous: Page):
    anonymous.goto("/")

    sign_in(anonymous, REFUSED_LOGIN)

    expect(anonymous.get_by_role("heading", name="Accès refusé")).to_be_visible()
    assert anonymous.request.get("/api/conversations/running").status == 401


def test_a_forged_identity_header_does_not_sign_in(anonymous: Page):
    forged = {"X-Forwarded-Email": LOGIN.partition(":")[0], "X-Forwarded-User": "quelqu-un"}

    assert anonymous.request.get("/api/conversations/running", headers=forged).status == 401


@pytest.mark.skipif(not SESSION_SECONDS, reason="la session de la cible dure trop pour être attendue")
def test_a_session_that_ends_while_the_page_is_open_goes_back_through_login(anonymous: Page):
    anonymous.goto("/c/new")
    sign_in(anonymous, LOGIN)
    expect(anonymous.locator("#chatInput")).to_be_visible()

    anonymous.wait_for_timeout((SESSION_SECONDS + 1) * 1000)
    anonymous.evaluate("fetch('/api/conversations/running')")

    expect(anonymous.locator("input[name=password]")).to_be_visible()
    sign_in(anonymous, LOGIN)
    expect(anonymous).to_have_url(f"{BASE_URL}/c/new")
