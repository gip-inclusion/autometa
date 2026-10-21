"""Le chat continue de répondre pendant qu'on cherche des conversations similaires."""

from collections.abc import Callable

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.browser

CONVERSATION_ID = "11111111-1111-4111-8111-111111111111"
SIMILAR_URL = f"**/api/conversations/{CONVERSATION_ID}/similar"


def emit_answer(page: Page, html: str):
    page.evaluate(
        "html => testStream.emit('blocks', {"
        'blocks: `<div class="event-block event-assistant" data-msg-id="2">${html}</div>`, '
        "references: {}, pills: '', settled: 0, running: true })",
        html,
    )


@pytest.fixture
def chat(visit: Callable[[str], None], page: Page):
    page.add_init_script("""
        window.streamStarts = 0;
        window.EventSource = class {
            constructor() {
                window.testStream = this;
                window.streamStarts++;
                this.listeners = {};
            }
            addEventListener(type, callback) { this.listeners[type] = callback; }
            close() {}
            emit(type, data) { this.listeners[type]({ data: JSON.stringify(data) }); }
        };
    """)
    page.route(
        f"**/api/conversations/{CONVERSATION_ID}/messages",
        lambda route: route.fulfill(json={"after_id": 1}),
    )
    visit("/c/new")
    page.wait_for_function("typeof sendToAgent === 'function'")
    page.evaluate("id => { currentConversationId = id; }", CONVERSATION_ID)
    return page


@pytest.mark.parametrize("viewport", [{"width": 1280, "height": 900}, {"width": 390, "height": 844}])
@pytest.mark.parametrize("sidebar_tab", ["toc", "actions"])
def test_suggestions_do_not_delay_stream_and_only_search_first_message(chat: Page, viewport, sidebar_tab):
    chat.set_viewport_size(viewport)
    chat.evaluate("tab => switchSidebarTab(tab)", sidebar_tab)
    pending = []
    chat.route(SIMILAR_URL, lambda route: pending.append(route))
    chat.locator("#chatInput").fill("Les visites du portail")
    with chat.expect_request(SIMILAR_URL):
        chat.locator("#chatSendBtn").click()

    response = "<p>Réponse en cours</p>" + "".join(
        f'<h2 data-anchor="section-{i}-abcdef">Section {i}</h2><p>Les données du portail pour cette section.</p>'
        for i in range(1, 13)
    )
    emit_answer(chat, response)
    expect(chat.locator("#chatOutput .event-assistant")).to_contain_text("Réponse en cours")
    expect(chat.locator("#tocContent .toc-entry")).to_have_count(12)
    expect(chat.locator("#similarConversations")).to_be_hidden()
    if viewport["width"] < 992:
        expect(chat.locator("#actionsSidebar")).to_be_hidden()

    pending[0].fulfill(
        json={
            "conversations": [
                {"id": "related", "title": "Visites <script>injection</script>"},
                {"id": "second", "title": "Parcours des utilisateurs"},
                {"id": "third", "title": "Visites par département"},
            ]
        }
    )
    suggestions = chat.locator("#similarConversations")
    expect(suggestions).to_be_visible()
    expect(suggestions.locator("h2")).to_be_in_viewport()
    expect(suggestions.locator("a")).to_have_count(3)
    expect(suggestions.locator("a").first).to_have_text("Visites <script>injection</script>")
    expect(suggestions.locator("a").first).to_have_attribute("href", "/c/related")
    expect(suggestions.locator("a").first).to_have_attribute("target", "_blank")
    expect(suggestions.locator("p")).to_have_count(0)
    expect(suggestions.locator("script")).to_have_count(0)

    emit_answer(chat, response + "\n\nLes données arrivent.")
    main_box = chat.locator(".chat-main").bounding_box()
    assert main_box["height"] > 0
    if viewport["width"] >= 992:
        expect(chat.locator(f"#{sidebar_tab}Content")).to_be_visible()
        assert suggestions.bounding_box()["x"] >= main_box["x"] + main_box["width"]
    else:
        expect(chat.locator("#tocContent")).to_be_hidden()
        expect(chat.locator("#actionsContent")).to_be_hidden()

    chat.evaluate("testStream.emit('done', {})")
    chat.locator("#chatInput").fill("Et pour le mois dernier ?")
    chat.locator("#chatSendBtn").click()
    chat.wait_for_function("window.streamStarts === 2")
    assert len(pending) == 1


@pytest.mark.parametrize("result", ["empty", "error", "network"])
def test_suggestions_stay_hidden_without_interrupting_chat(chat: Page, result):
    if result == "network":
        chat.route(SIMILAR_URL, lambda route: route.abort())
    else:
        status = 500 if result == "error" else 200
        chat.route(SIMILAR_URL, lambda route: route.fulfill(status=status, json={"conversations": []}))

    chat.locator("#chatInput").fill("Une nouvelle question")
    with chat.expect_request(SIMILAR_URL):
        chat.locator("#chatSendBtn").click()

    emit_answer(chat, "La réponse continue")
    expect(chat.locator("#chatOutput .event-assistant")).to_contain_text("La réponse continue")
    expect(chat.locator("#similarConversations")).to_be_hidden()


def test_pending_suggestions_do_not_appear_after_navigation(chat: Page):
    pending = []
    chat.route(SIMILAR_URL, lambda route: pending.append(route))
    chat.locator("#chatInput").fill("Une nouvelle question")
    with chat.expect_request(SIMILAR_URL):
        chat.locator("#chatSendBtn").click()

    chat.evaluate("""() => {
        const container = document.getElementById('similarConversations');
        container.replaceWith(container.cloneNode(false));
        currentConversationId = '22222222-2222-4222-8222-222222222222';
    }""")
    pending[0].fulfill(json={"conversations": [{"id": "related", "title": "Ancien sujet"}]})
    expect(chat.locator("#similarConversations")).to_be_hidden()
    expect(chat.locator("#similarConversations a")).to_have_count(0)
