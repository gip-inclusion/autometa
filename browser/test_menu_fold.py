"""Le menu de gauche, qui se replie en une colonne d'icônes : au choix de la personne, et d'office à côté d'un tableau de bord."""

import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from tests.dashboard_files import declared

pytestmark = pytest.mark.browser

RAIL = 64
LONG_ANSWER = "\n\n".join(f"Paragraphe {n}. " + "Du texte qui passe à la ligne. " * 20 for n in range(40))

# Why: chaque image peinte dit la largeur du menu et le bord de la page ; un saut au chargement s'y voit.
RECORD_FRAMES = """
  window.painted = [];
  const look = () => {
    const menu = document.getElementById('sidebar');
    const page = document.getElementById('section-explorations');
    if (menu && page) window.painted.push([menu.offsetWidth, page.getBoundingClientRect().left]);
    requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
"""


@pytest.fixture
def dashboard() -> Iterator[str]:
    yield from declared("Candidatures par département")


@pytest.fixture
def unanchored(page: Page) -> None:
    """Safari ne tient pas en place ce qui est lu quand la page change au-dessus ; Chromium le fait, et cacherait un oubli."""
    page.add_init_script(
        "addEventListener('DOMContentLoaded', () => document.head.insertAdjacentHTML('beforeend',"
        " '<style>* { overflow-anchor: none !important }</style>'))"
    )
    page.reload(wait_until="domcontentloaded")


@pytest.fixture(autouse=True)
def wide_screen(page: Page) -> None:
    page.set_viewport_size({"width": 1440, "height": 900})


def fold_button(page: Page) -> Locator:
    return page.get_by_role("button", name="Menu principal")


def expect_folded(page: Page) -> None:
    expect(page.locator("#sidebar")).to_have_css("width", f"{RAIL}px")
    expect(fold_button(page)).to_have_attribute("aria-expanded", "false")
    assert page.locator("#main").bounding_box()["x"] == RAIL


def expect_as_usual(page: Page) -> None:
    expect(page.locator("#sidebar")).to_have_css("width", "320px")
    expect(fold_button(page)).to_have_attribute("aria-expanded", "true")
    expect(page.locator(".sidebar-tools")).to_be_visible()
    assert page.locator("#main").bounding_box()["x"] == 320


def focused_after_tabs(page: Page, count: int) -> list[str]:
    """Ce que la touche Tab atteint depuis le logo, nommé par son adresse ou son identifiant."""
    page.locator(".sidebar-brand").focus()
    reached = []
    for _ in range(count):
        page.keyboard.press("Tab")
        reached.append(page.evaluate("document.activeElement.getAttribute('href') || document.activeElement.id"))
    return reached


def test_the_menu_folds_when_a_dashboard_opens_and_comes_back_when_it_closes(
    conversation: str, page: Page, dashboard: str
):
    expect_as_usual(page)
    width = page.locator("#main").bounding_box()["width"]

    page.evaluate(f"openDashboard('{dashboard}')")

    expect_folded(page)
    assert page.locator("#main").bounding_box()["width"] == width + 320 - RAIL
    expect(page.locator("#sidebar-recents")).to_be_hidden()
    expect(page.locator(".sidebar-tools")).to_be_hidden()

    page.locator("#dashboardClose").click()
    expect_as_usual(page)


def test_the_choice_is_kept_for_the_next_dashboard(visit, page: Page, dashboard: str):
    visit(f"/c/new?tdb={dashboard}")
    expect_folded(page)

    fold_button(page).click()
    expect(fold_button(page)).to_have_attribute("aria-expanded", "true")
    expect(page.locator("#sidebar")).to_have_css("width", "320px")
    expect(page.locator(".sidebar-tools")).to_be_visible()

    visit("/dashboards")
    expect_as_usual(page)
    page.locator(f'a[href="/c/new?tdb={dashboard}"]').click()
    expect(fold_button(page)).to_have_attribute("aria-expanded", "true")
    expect(page.locator("#sidebar")).to_have_css("width", "320px")

    fold_button(page).click()
    page.reload(wait_until="domcontentloaded")
    expect_folded(page)


def test_the_menu_folds_on_any_page_and_stays_so(visit, page: Page, dashboard: str):
    visit("/dashboards")
    expect_as_usual(page)

    fold_button(page).click()
    expect_folded(page)

    page.locator("#nav-primary").get_by_role("link", name="Conversations").click()
    expect(page).to_have_url(re.compile("/conversations"))
    expect_folded(page)
    page.reload(wait_until="domcontentloaded")
    expect_folded(page)

    visit(f"/c/new?tdb={dashboard}")
    fold_button(page).click()
    expect(page.locator("#sidebar")).to_have_css("width", "320px")
    page.locator("#dashboardClose").click()
    expect_folded(page)

    fold_button(page).click()
    expect_as_usual(page)


def test_another_page_has_the_menu_as_usual(conversation: str, page: Page, dashboard: str):
    page.evaluate(f"openDashboard('{dashboard}')")
    expect_folded(page)

    page.locator("#nav-primary").get_by_role("link", name="Tableaux de bord").click()
    expect(page).to_have_url(re.compile("/dashboards$"))
    expect_as_usual(page)

    page.go_back()
    expect(page).to_have_url(re.compile(rf"/c/{conversation}\?tdb={dashboard}$"))
    expect_folded(page)


def test_the_keyboard_goes_through_the_rail_and_unfolds_it(visit, page: Page, dashboard: str):
    visit(f"/c/new?tdb={dashboard}")
    expect_folded(page)

    links = ["/c/new", "/conversations?show=convos", "/conversations?show=reports", "/dashboards"]
    reached = focused_after_tabs(page, 6)
    assert reached[:5] == ["menuFold", *links]
    assert page.evaluate("!document.getElementById('sidebar').contains(document.activeElement)")

    link = page.get_by_role("link", name="Rapports", exact=True).first
    link.focus()
    expect(link.locator("span")).to_have_css("opacity", "1")
    assert link.locator("span").bounding_box()["x"] > RAIL

    fold_button(page).focus()
    page.keyboard.press("Enter")
    expect(fold_button(page)).to_have_attribute("aria-expanded", "true")
    expect(fold_button(page)).to_be_focused()
    assert "/sources" in focused_after_tabs(page, 30)


def test_the_first_paint_is_the_one_that_stays(conversation: str, page: Page, dashboard: str):
    page.evaluate(f"openDashboard('{dashboard}')")
    expect_folded(page)
    page.add_init_script(RECORD_FRAMES)

    page.reload(wait_until="domcontentloaded")

    expect(page.locator(".dashboard-frame.is-shown")).to_have_count(1, timeout=15000)
    assert page.evaluate("[...new Set(window.painted.map(String))]") == [f"{RAIL},{RAIL}"]


def test_a_folded_menu_is_painted_so_from_the_start(conversation: str, page: Page):
    fold_button(page).click()
    expect_folded(page)
    page.add_init_script(RECORD_FRAMES)

    page.reload(wait_until="load")

    page.wait_for_function("window.painted.length > 5")
    assert page.evaluate("[...new Set(window.painted.map(String))]") == [f"{RAIL},{RAIL}"]


@pytest.mark.parametrize("width", [1100, 1440, 1920])
def test_folded_the_title_stays_against_the_menu(conversation: str, visit, page: Page, width: int):
    page.set_viewport_size({"width": width, "height": 900})
    fold_button(page).click()

    for path, first in (
        (f"/c/{conversation}", ".conv-back-link"),
        ("/conversations", ".section-header h1"),
        ("/dashboards", ".section-header h1"),
    ):
        visit(path)
        expect_folded(page)
        assert page.locator(first).bounding_box()["x"] == pytest.approx(RAIL + 16, abs=1)


def test_the_menu_is_folded_before_the_rest_of_the_page_has_come(conversation: str, page: Page, dashboard: str):
    def cut(route: Route) -> None:
        answer = route.fetch()
        route.fulfill(response=answer, body=answer.text().partition("</aside>")[0])

    address = page.url.split("?")[0]
    page.route(f"{address}?tdb={dashboard}", cut)

    page.goto(f"{address}?tdb={dashboard}", wait_until="domcontentloaded")

    expect(page.locator("#section-explorations")).to_have_count(0)
    assert page.locator("#sidebar").bounding_box()["width"] == RAIL
    expect(fold_button(page)).to_have_attribute("aria-expanded", "false")

    fold_button(page).click()
    expect(page.locator("#sidebar")).to_have_css("width", "320px")


def test_leaving_for_another_page_gives_the_menu_back(conversation: str, page: Page, dashboard: str):
    page.locator("#nav-primary").get_by_role("link", name="Tableaux de bord").click()
    expect(page).to_have_url(re.compile("/dashboards"))
    page.go_back()
    expect(page.locator("#section-explorations")).to_be_visible()
    page.evaluate(f"openDashboard('{dashboard}')")
    expect_folded(page)

    page.go_back()

    expect(page).not_to_have_url(re.compile("tdb="))
    expect_as_usual(page)


def test_closing_the_dashboard_the_address_opened_gives_the_menu_back(visit, page: Page, dashboard: str):
    visit(f"/c/new?tdb={dashboard}")
    expect_folded(page)

    page.locator("#dashboardClose").click()

    expect(page).to_have_url(re.compile("/c/new$"))
    expect_as_usual(page)


def test_coming_back_paints_the_conversation_once(conversation: str, page: Page, dashboard: str):
    page.evaluate(f"openDashboard('{dashboard}')")
    expect_folded(page)
    page.locator("#nav-primary").get_by_role("link", name="Nouvelle conversation").click()
    expect(page).to_have_url(re.compile("/c/new$"))
    expect_as_usual(page)
    page.evaluate(RECORD_FRAMES.replace("if (menu && page)", "if (page?.querySelector('.event-user'))"))

    page.go_back()

    expect_folded(page)
    assert page.evaluate("[...new Set(window.painted.map(([, left]) => left))]") == [RAIL]


def test_what_is_being_read_stays_in_place(conversation: str, unanchored, ask, page: Page, dashboard: str):
    ask(LONG_ANSWER)
    paragraph = page.locator(".event-final-answer").last.locator("p", has_text="Paragraphe 20.")
    expect(paragraph).to_be_attached(timeout=15000)
    page.evaluate(f"openDashboard('{dashboard}')")
    expect_folded(page)
    expect(page.locator("#chatCancelBtn")).to_be_hidden()
    paragraph.evaluate("p => p.scrollIntoView({block: 'start'})")
    top = paragraph.bounding_box()["y"]

    for expanded in ("true", "false"):
        fold_button(page).click()
        expect(fold_button(page)).to_have_attribute("aria-expanded", expanded)
        page.wait_for_timeout(300)
        assert paragraph.bounding_box()["y"] == pytest.approx(top, abs=2)


def test_what_is_being_read_stays_in_place_when_a_dashboard_opens_and_closes(
    conversation: str, unanchored, ask, page: Page, dashboard: str
):
    ask(LONG_ANSWER)
    paragraph = page.locator(".event-final-answer").last.locator("p", has_text="Paragraphe 20.")
    expect(paragraph).to_be_attached(timeout=15000)
    expect(page.locator("#chatCancelBtn")).to_be_hidden()
    page.locator("#chatInput").click()
    paragraph.evaluate("p => p.scrollIntoView({block: 'start'})")
    top = paragraph.bounding_box()["y"]

    page.evaluate(f"void openDashboard('{dashboard}')")
    expect_folded(page)
    assert paragraph.bounding_box()["y"] == pytest.approx(top, abs=2)

    page.locator("#dashboardClose").click()
    expect_as_usual(page)
    assert paragraph.bounding_box()["y"] == pytest.approx(top, abs=2)


def test_without_motion_the_menu_folds_at_once(visit, page: Page, dashboard: str):
    page.emulate_media(reduced_motion="reduce")
    visit(f"/c/new?tdb={dashboard}")

    fold_button(page).click()

    assert page.locator("#sidebar").bounding_box()["width"] == 320


def test_a_narrow_screen_keeps_its_own_menu(visit, page: Page, dashboard: str):
    page.set_viewport_size({"width": 800, "height": 900})
    visit(f"/c/new?tdb={dashboard}")

    expect(page.locator("#dashboardSwitch")).to_be_visible()
    expect(page.locator("#menuFold")).to_be_hidden()
    assert page.locator("#main").bounding_box()["x"] == 0


def test_the_folded_menu_fits_its_rail_without_nested_rules(conversation: str, page: Page):
    # Why: Safari avant 16.5 et Chrome avant 112 ignorent une règle écrite dans une autre.
    page.evaluate("""() => {
        const flatten = (rules) => {
            for (const rule of rules) {
                if (rule instanceof CSSStyleRule) while (rule.cssRules.length) rule.deleteRule(0);
                else if (rule.cssRules) flatten(rule.cssRules);
            }
        };
        const own = [...document.styleSheets].filter((sheet) => sheet.href?.includes('/style.css'));
        for (const sheet of own) flatten(sheet.cssRules);
    }""")
    fold_button(page).click()

    expect_folded(page)
    expect(page.locator(".sidebar-tools")).to_be_hidden()
    expect(page.locator("#sidebar-recents")).to_be_hidden()
    button = fold_button(page).bounding_box()
    assert button["x"] >= 0 and button["x"] + button["width"] <= RAIL
