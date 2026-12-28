"""Un tableau de bord ouvert à côté de la conversation : ses entrées, ce qu'un message en dit, et sa mise à jour sans rechargement."""

import re
import time
from collections.abc import Iterator

import pytest
from playwright.sync_api import FrameLocator, Page, Route, expect

from lib.dashboards import update_dashboard
from tests.dashboard_files import INDEX, SCRIPT, STYLE, declared, put, serve
from web import dashboard_target, s3
from web.database import store

pytestmark = pytest.mark.browser

SHOWN = ".dashboard-frame.is-shown"
PHONE = {"width": 375, "height": 667}


@pytest.fixture
def dashboard() -> Iterator[str]:
    yield from declared("Candidatures par département")


@pytest.fixture
def another() -> Iterator[str]:
    yield from declared("Embauches")


def panel(page: Page) -> FrameLocator:
    """La page du tableau affiché, une fois chargée ; une seule, l'ancienne partie."""
    expect(page.locator(SHOWN)).to_have_count(1, timeout=15000)
    expect(page.locator(".dashboard-frame")).to_have_count(1, timeout=15000)
    return page.frame_locator(SHOWN)


def settled(page: Page) -> FrameLocator:
    """La page du tableau affiché, une fois immobile : ses valeurs de départ sont connues."""
    shown = panel(page)
    page.wait_for_function("() => isDashboardKnown()", timeout=15000)
    return shown


def opened(page: Page, slug: str) -> FrameLocator:
    """Ouvre un tableau à côté de la conversation affichée."""
    page.evaluate(f"openDashboard('{slug}')")
    return settled(page)


def settle_filters(page: Page, slug: str | None = None) -> FrameLocator:
    """Choisit un département et descend dans la page du tableau, comme son lecteur."""
    shown = opened(page, slug) if slug else settled(page)
    shown.get_by_label("Département").select_option("48")
    shown.locator("body").evaluate("() => window.scrollTo(0, 400)")
    return shown


def change(page: Page, slug: str, files: dict[str, str]) -> None:
    """Change les fichiers du tableau et, une fois sur S3, l'annonce à la page comme le fait le flux d'un tour."""
    put(slug, files)
    for name, content in files.items():
        while s3.interactive.download(f"{slug}/{name}") != content.encode():
            time.sleep(0.2)
    page.evaluate("slug => dashboardChanged(slug)", slug)


def mark(page: Page) -> None:
    """Pose sur la page de quoi reconnaître qu'elle n'a pas été rechargée."""
    page.evaluate("() => { window.neverReloaded = true; }")


def test_the_button_of_the_list_opens_a_conversation_beside_the_dashboard(visit, page: Page, dashboard: str):
    visit("/dashboards")
    row = page.locator(f'a[href="/c/new?tdb={dashboard}"]')
    row.click()

    expect(page).to_have_url(re.compile(rf"/c/new\?tdb={dashboard}$"))
    expect(page.locator("#dashboardTitle")).to_have_text("Candidatures par département")
    expect(panel(page).locator("#version")).to_have_text("version 1")


def test_a_first_message_from_the_dashboard_s_page_says_what_is_displayed(
    fake_agent, visit, ask, page: Page, dashboard: str
):
    visit(f"/dashboards/{dashboard}/edit")
    page.get_by_role("link", name="Discuter").click()
    shown = settle_filters(page)
    shown.get_by_role("tab", name="Évolution").click()
    ask("Que montre ce graphique ?")

    answer = page.locator(".event-final-answer")
    expect(answer).to_contain_text("User request: Que montre ce graphique ?", timeout=15000)
    for said in (dashboard, "Titre : Candidatures par département", "Département : Lozère", "Onglet actif : Évolution"):
        expect(answer).to_contain_text(said)
    expect(answer).not_to_contain_text("jamais dit")
    expect(page.locator(".event-user .user-text")).to_have_text("Que montre ce graphique ?")
    mention = page.locator(".event-dashboard_context")
    expect(mention).to_have_text("Avec le tableau de bord Candidatures par département")
    expect(mention.get_by_role("link")).to_have_attribute("title", re.compile("Département : Lozère"))

    expect(page).to_have_url(re.compile(rf"/c/(?!new)[^/?]+\?tdb={dashboard}$"))
    expect(panel(page).get_by_label("Département")).to_have_value("48")

    page.reload(wait_until="domcontentloaded")
    expect(panel(page).get_by_label("Département")).to_have_value("48")

    page.locator("#dashboardClose").click()
    expect(page).to_have_url(re.compile(r"/c/[^/?]+$"))
    page.reload(wait_until="domcontentloaded")
    expect(page.locator("#chatOutput .event-final-answer")).to_be_visible()
    expect(page.locator("#dashboardPanel")).to_be_hidden()


def test_a_link_of_the_thread_opens_in_the_panel_unless_a_key_asks_for_a_tab(
    conversation: str, ask, page: Page, dashboard: str
):
    ask(f"[le tableau](/interactive/{dashboard}/)")
    link = page.locator(".event-final-answer").last.get_by_role("link", name="le tableau")
    expect(link).to_be_visible(timeout=15000)
    width = page.locator(".chat-main").bounding_box()["width"]

    # Why: Playwright manque parfois l'onglet ouvert par une touche ; ce qui compte est que le clic soit laissé au navigateur.
    left_to_the_browser = link.evaluate("""a => {
        let left;
        addEventListener('click', e => { left = !e.defaultPrevented; e.preventDefault(); }, { once: true });
        a.dispatchEvent(new MouseEvent('click', { ctrlKey: true, bubbles: true, cancelable: true }));
        return left;
    }""")
    assert left_to_the_browser
    expect(page.locator("#dashboardPanel")).to_be_hidden()

    link.click()
    expect(panel(page).locator("#version")).to_have_text("version 1")
    assert len(page.context.pages) == 1
    assert page.locator(".chat-main").bounding_box()["width"] < width

    page.locator("#dashboardClose").click()
    expect(page.locator("#dashboardPanel")).to_be_hidden()
    assert page.locator(".chat-main").bounding_box()["width"] == width


def test_a_link_with_filters_brings_the_dashboard_already_open_to_them(
    conversation: str, ask, page: Page, dashboard: str
):
    ask(f"[le tableau](/interactive/{dashboard}/) puis [la Lozère](/interactive/{dashboard}/?dept=48#detail)")
    answer = page.locator(".event-final-answer").last
    expect(answer.get_by_role("link", name="la Lozère")).to_be_visible(timeout=15000)
    settle_filters(page, dashboard)
    mark(page)

    answer.get_by_role("link", name="le tableau").click()
    expect(panel(page).get_by_label("Département")).to_have_value("48")

    answer.get_by_role("link", name="la Lozère").click()
    page.wait_for_function("() => openedDashboard.frame?.contentWindow.location.search === '?dept=48'", timeout=15000)
    assert settled(page).locator("body").evaluate("() => location.hash") == "#detail"
    assert page.evaluate("() => window.neverReloaded")


def test_a_page_that_goes_to_another_dashboard_makes_it_the_one_open(
    conversation: str, ask, page: Page, dashboard: str, another: str
):
    opened(page, dashboard).locator("body").evaluate(
        "(_, slug) => { location.href = `/interactive/${slug}/`; }", another
    )

    expect(page.locator("#dashboardTitle")).to_have_text("Embauches", timeout=15000)
    expect(page).to_have_url(re.compile(rf"\?tdb={another}$"))
    settled(page)
    ask("Que montre ce graphique ?")
    expect(page.locator(".event-final-answer").last).to_contain_text("Titre : Embauches", timeout=15000)


# Des filtres comme on en trouve : sans étiquette, noyés dans une liste de cases, à côté d'un commentaire.
UNLABELLED = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8">
<fieldset><legend>Départements</legend>%s</fieldset>
<input id="f-structure" value="ETTI"><input placeholder="Rechercher une ville" value="Mende">
<label>Note <textarea>Mme Durand, hospitalisée</textarea></label>
<select name="region"><option>Toutes</option><option>Bretagne</option></select></html>""" % "".join(
    f'<label><input type="checkbox" value="{n}">Dep {n}</label>' for n in range(1, 60)
)


def test_filters_that_nothing_labels_and_lists_of_boxes_are_told(conversation: str, ask, page: Page, dashboard: str):
    serve(dashboard, {"index.html": UNLABELLED})
    shown = opened(page, dashboard)
    shown.get_by_label("Dep 48", exact=True).check()
    shown.locator("select").select_option("Bretagne")

    said = page.evaluate("() => displayedDashboard()")

    assert said["controls"] == [
        ["region", "Bretagne"],
        ["Départements", "1 sur 59 : Dep 48"],
        ["f-structure", "ETTI"],
        ["Rechercher une ville", "Mende"],
    ]
    assert said["unsaid"] == 0


def test_questions_say_what_they_are_about_and_leave_without_the_dashboard_until_it_is_put_back(
    conversation: str, ask, page: Page, dashboard: str
):
    target = page.locator("#chatTarget")
    expect(target).to_be_hidden()
    opened(page, dashboard)
    expect(target).to_have_text("Sur : Candidatures par département")

    target.get_by_role("button", name="Continuer sans ce tableau de bord").click()
    expect(target).to_contain_text("Sans ce tableau")
    ask("Quelle heure est-il ?")

    expect(page.locator(".event-final-answer").last).to_have_text(
        "Réponse factice : Quelle heure est-il ?", timeout=15000
    )
    ask("Et demain ?")
    expect(page.locator(".event-final-answer").last).to_have_text("Réponse factice : Et demain ?", timeout=15000)
    expect(page.locator(".event-dashboard_context")).to_have_count(0)
    page.reload(wait_until="domcontentloaded")
    settled(page)
    expect(target).to_contain_text("Sans ce tableau")

    target.get_by_role("button", name="Le remettre").click()
    expect(target).to_have_text("Sur : Candidatures par département")
    ask("Et ce graphique ?")
    expect(page.locator(".event-dashboard_context")).to_have_count(1, timeout=15000)

    page.locator("#dashboardClose").click()
    expect(target).to_be_hidden()


def test_a_first_question_can_leave_without_the_dashboard(fake_agent, visit, ask, page: Page, dashboard: str):
    visit(f"/c/new?tdb={dashboard}")
    settled(page)
    page.get_by_role("button", name="Continuer sans ce tableau de bord").click()
    ask("Quelle heure est-il ?")

    expect(page.locator(".event-final-answer")).to_have_text("Réponse factice : Quelle heure est-il ?", timeout=15000)
    expect(page.locator(".event-dashboard_context")).to_have_count(0)
    expect(page.locator("#chatTarget")).to_contain_text("Sans ce tableau")


def said_of_dashboard(page: Page) -> list[dict | None]:
    """Ce que chaque message parti dit du tableau ouvert ; la liste se remplit à mesure."""
    left: list[dict | None] = []
    page.on(
        "request",
        lambda request: (
            left.append(request.post_data_json.get("dashboard"))
            if request.method == "POST" and request.url.endswith("/messages")
            else None
        ),
    )
    return left


def test_a_message_that_waits_can_leave_without_the_dashboard(conversation: str, ask, page: Page, dashboard: str):
    opened(page, dashboard)
    left = said_of_dashboard(page)
    ask("[slow:60] Longue")
    expect(page.locator("#chatCancelBtn")).to_be_visible()

    page.locator("#chatTargetToggle").click()
    page.locator("#chatInput").fill("Quelle heure est-il ?")
    page.locator("#chatInput").press("Enter")

    expect(page.locator(".event-queued")).to_have_count(1)
    expect(page.locator("#chatTarget")).to_contain_text("Sans ce tableau")
    assert [bool(said) for said in left] == [True, False]


def test_a_click_while_a_message_leaves_is_for_the_next_one(conversation: str, ask, page: Page, dashboard: str):
    opened(page, dashboard)
    held: list[Route] = []
    page.route("**/messages", lambda route: held.append(route))
    with page.expect_request("**/messages"):
        ask("Et ce graphique ?")
    page.locator("#chatTargetToggle").click()
    held[0].continue_()

    expect(page.locator(".event-final-answer")).to_have_count(2, timeout=15000)
    expect(page.locator(".event-dashboard_context")).to_have_count(1)
    expect(page.locator("#chatTarget")).to_contain_text("Sans ce tableau")


def leave_unanswered(page: Page) -> None:
    """Le serveur dit la dernière question sans réponse : elle peut être reposée."""
    question = int(page.locator(".event-user").last.get_attribute("data-msg-id").split()[-1])
    page.route(
        "**/turn", lambda route: route.fulfill(json={"running": False, "question": question, "unanswered": True})
    )


@pytest.mark.parametrize("beside", [True, False], ids=["avec", "sans"])
@pytest.mark.parametrize("rendered", [True, False], ids=["rendue", "pas encore rendue"])
def test_a_question_asked_again_keeps_or_leaves_the_dashboard_as_the_first_time(
    conversation: str, ask, page: Page, dashboard: str, beside: bool, rendered: bool
):
    opened(page, dashboard)
    toggle = page.locator("#chatTargetToggle")
    if not beside:
        toggle.click()
    if not rendered:
        page.route("**/stream*", lambda route: route.abort())
        # Why: le tour finit ici sans que la page le voie ; sans cette panne, elle apprendrait que la question a sa réponse.
        page.route("**/turn", lambda route: route.fulfill(status=503))
    ask("Et ce graphique ?")
    if rendered:
        expect(page.locator(".event-final-answer")).to_have_count(2, timeout=15000)
        leave_unanswered(page)
    toggle.click()

    left = said_of_dashboard(page)
    page.route("**/messages", lambda route: route.fulfill(status=500, json={"error": "Refusé pour l'essai"}))
    with page.expect_request("**/messages"):
        page.evaluate("recover()")
    assert [bool(said) for said in left] == [beside]


def test_a_question_moved_to_a_new_conversation_still_leaves_alone_without_the_dashboard(
    conversation: str, ask, page: Page, dashboard: str
):
    opened(page, dashboard)
    page.locator("#chatTargetToggle").click()
    left = said_of_dashboard(page)
    page.route(
        "**/messages", lambda route: route.fulfill(status=404, json={"error": "Conversation not found"}), times=1
    )
    ask("Quelle heure est-il ?")

    expect(page.locator(".event-final-answer").last).to_have_text(
        "Réponse factice : Quelle heure est-il ?", timeout=15000
    )
    expect(page.locator("#chatTarget")).to_contain_text("Sans ce tableau")
    assert [bool(said) for said in left] == [False, False]


def test_a_question_about_a_dashboard_since_replaced_is_asked_again_without_one(
    conversation: str, ask, page: Page, dashboard: str, another: str
):
    opened(page, dashboard)
    ask("Et ce graphique ?")
    expect(page.locator(".event-final-answer")).to_have_count(2, timeout=15000)
    leave_unanswered(page)
    opened(page, another)

    left = said_of_dashboard(page)
    with page.expect_request("**/messages"):
        page.evaluate("recover()")
    assert left == [None]


def test_a_question_about_a_variant_is_not_asked_again_about_another(
    conversation: str, ask, page: Page, dashboard: str
):
    page.evaluate(f"openDashboard('{dashboard}', {{ search: '?q=lozere' }})")
    settled(page)
    ask("Et ce graphique ?")
    expect(page.locator(".event-final-answer")).to_have_count(2, timeout=15000)
    leave_unanswered(page)
    left = said_of_dashboard(page)
    page.route("**/messages", lambda route: route.fulfill(status=500, json={"error": "Refusé pour l'essai"}))

    for variant in ("lozere", "bretagne"):
        page.evaluate(f"openDashboard('{dashboard}', {{ search: '?q={variant}' }})")
        settled(page)
        with page.expect_request("**/messages"):
            page.evaluate("recover()")

    assert [bool(said) for said in left] == [True, False]


@pytest.mark.parametrize("first", [True, False], ids=["première question", "question suivante"])
def test_a_click_while_files_leave_is_for_the_next_message(
    fake_agent, visit, ask, page: Page, dashboard: str, first: bool
):
    visit("/c/new")
    if not first:
        ask("Bonjour")
        expect(page.locator(".event-final-answer")).to_have_count(1, timeout=15000)
    opened(page, dashboard)
    page.locator("#chatFileInput").set_input_files({"name": "a.txt", "mimeType": "text/plain", "buffer": b"un"})
    held: list[Route] = []
    page.route("**/files", lambda route: held.append(route))
    left = said_of_dashboard(page)
    with page.expect_request("**/files"):
        ask("Et ce graphique ?")
    page.locator("#chatTargetToggle").click()
    held[0].continue_()

    expect(page.locator(".event-dashboard_context")).to_have_count(1, timeout=20000)
    expect(page.locator("#chatTarget")).to_contain_text("Sans ce tableau")
    assert [said and said["slug"] for said in left] == [dashboard]


def test_a_dashboard_set_aside_stays_so_when_its_page_can_no_longer_be_read(
    conversation: str, page: Page, dashboard: str
):
    opened(page, dashboard)
    page.locator("#chatTargetToggle").click()
    page.route("https://ailleurs.example/", lambda route: route.fulfill(content_type="text/html", body="Ailleurs"))
    page.locator(SHOWN).evaluate("frame => { frame.contentWindow.location.href = 'https://ailleurs.example/'; }")
    expect(page.frame_locator(SHOWN).locator("body")).to_have_text("Ailleurs")

    page.reload(wait_until="domcontentloaded")

    settled(page)
    expect(page.locator("#chatTarget")).to_contain_text("Sans ce tableau")


def test_a_link_of_the_thread_puts_the_dashboard_back_but_one_of_its_page_does_not(
    conversation: str, ask, page: Page, dashboard: str, another: str
):
    ask(f"[les embauches](/interactive/{another}/)")
    link = page.locator(".event-final-answer").last.get_by_role("link", name="les embauches")
    expect(link).to_be_visible(timeout=15000)
    opened(page, dashboard)
    page.locator("#chatTargetToggle").click()

    page.locator(SHOWN).evaluate(
        "(frame, slug) => { frame.contentWindow.location.href = `/interactive/${slug}/`; }", another
    )
    expect(page.locator("#dashboardTitle")).to_have_text("Embauches", timeout=15000)
    settled(page)
    expect(page.locator("#chatTarget")).to_contain_text("Sans ce tableau")

    link.click()
    expect(page.locator("#chatTarget")).to_have_text("Sur : Embauches")


def test_an_unknown_dashboard_is_refused(visit, page: Page):
    visit("/c/new?tdb=nulle-part")

    expect(page.get_by_text("Ce tableau de bord est introuvable.")).to_be_visible()
    expect(page.locator("#dashboardPanel")).to_be_hidden()


def test_a_changed_script_brings_the_new_version_where_its_reader_was(conversation: str, ask, page: Page, dashboard):
    settle_filters(page, dashboard)
    mark(page)
    page.locator("#chatInput").fill("un brouillon")
    page.locator("#chatInput").focus()
    page.locator(SHOWN).evaluate("frame => { frame.contentWindow.first = true; }")
    history = page.evaluate("() => history.length")

    change(page, dashboard, {"app.js": SCRIPT.replace("version 1", "version 2"), "data.json": '{"total": 20}'})

    shown = page.frame_locator(SHOWN)
    expect(shown.locator("#version")).to_have_text("version 2, total 20", timeout=20000)
    shown = panel(page)
    expect(shown.get_by_label("Département")).to_have_value("48")
    expect(shown.locator("#picked")).to_have_text("Département 48")
    assert shown.locator("body").evaluate("() => window.scrollY") == 400
    assert page.locator(SHOWN).evaluate("frame => frame.contentWindow.first") is None
    assert page.evaluate("() => [window.neverReloaded, history.length]") == [True, history]
    expect(page.locator("#chatInput")).to_be_focused()
    expect(page.locator("#chatInput")).to_have_value("un brouillon")


def test_a_turn_that_changes_the_files_is_followed(conversation: str, ask, page: Page, dashboard: str):
    opened(page, dashboard)
    looks = []
    page.on("request", lambda request: looks.append(request.url) if request.url.endswith("/version") else None)
    ask("[slow:30]")
    expect(page.locator("#chatCancelBtn")).to_be_visible()
    # Why: le tour d'avant est regardé une dernière fois dix secondes après sa fin.
    page.wait_for_timeout(10000)
    at_first = len(looks)
    page.wait_for_timeout(6000)
    # Why: rien n'a changé, la page n'a donc rien demandé.
    assert len(looks) == at_first

    put(dashboard, {"index.html": INDEX.replace("<h1>", "<h1>Nouveau : ")})

    expect(page.frame_locator(SHOWN).locator("h1")).to_contain_text("Nouveau", timeout=12000)
    expect(page.locator("#chatCancelBtn")).to_be_visible()


def test_files_that_reach_the_storage_just_after_the_turn_are_shown(conversation: str, ask, page: Page, dashboard: str):
    opened(page, dashboard)
    ask("Change le titre")
    expect(page.locator("#chatCancelBtn")).to_be_hidden(timeout=15000)

    put(dashboard, {"index.html": INDEX.replace("<h1>", "<h1>Nouveau : ")})

    expect(page.frame_locator(SHOWN).locator("h1")).to_contain_text("Nouveau", timeout=20000)


def test_a_changed_stylesheet_is_swapped_in_the_same_page(conversation: str, page: Page, dashboard: str):
    shown = settle_filters(page, dashboard)
    page.locator(SHOWN).evaluate("frame => { frame.contentWindow.first = true; }")

    change(page, dashboard, {"style.css": STYLE.replace("rgb(0, 0, 145)", "rgb(201, 25, 30)")})

    expect(shown.locator("h1")).to_have_css("color", "rgb(201, 25, 30)", timeout=20000)
    expect(shown.locator('link[rel="stylesheet"]')).to_have_count(1)
    assert page.locator(SHOWN).evaluate("frame => frame.contentWindow.first") is True


@pytest.mark.parametrize(
    "files",
    [
        {"app.js": "nulleFonction();"},
        {"index.html": f"<script>nulleFonction()</script>{INDEX}"},
        {"index.html": INDEX.replace("app.js", "absent.js")},
        {"index.html": "<!DOCTYPE html><html><body></body></html>"},
    ],
    ids=["script-qui-leve", "script-en-ligne-qui-leve", "script-absent", "page-vide"],
)
def test_a_broken_version_leaves_the_one_shown_until_it_is_mended(
    conversation: str, page: Page, dashboard: str, files: dict
):
    shown = settle_filters(page, dashboard)

    change(page, dashboard, files)

    expect(page.locator("#dashboardNote")).to_contain_text("la précédente reste affichée", timeout=20000)
    expect(page.locator(".dashboard-frame")).to_have_count(1)
    expect(shown.locator("#version")).to_have_text("version 1")
    expect(shown.get_by_label("Département")).to_have_value("48")

    change(page, dashboard, {"index.html": INDEX, "app.js": SCRIPT.replace("version 1", "version 3")})
    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 3", timeout=20000)
    expect(page.locator("#dashboardNote")).to_be_empty()


def test_on_a_phone_a_switch_goes_from_one_to_the_other(conversation: str, page: Page, dashboard: str):
    page.set_viewport_size(PHONE)
    opened(page, dashboard)
    expect(page.locator("#chatInput")).to_be_visible()
    expect(page.locator("#dashboardStage")).to_be_hidden()

    page.locator("#dashboardSwitch").get_by_role("button", name="Tableau de bord").click()
    expect(page.locator("#dashboardStage")).to_be_visible()
    expect(page.locator("#chatInput")).to_be_hidden()
    assert page.locator(SHOWN).bounding_box()["width"] == PHONE["width"]

    page.locator("#dashboardSwitch").get_by_role("button", name="Conversation").click()
    expect(page.locator("#chatInput")).to_be_visible()


@pytest.mark.parametrize("width", [1024, 1180])
def test_on_a_tablet_held_sideways_both_are_in_sight(conversation: str, page: Page, dashboard: str, width: int):
    page.set_viewport_size({"width": width, "height": 768})
    opened(page, dashboard)

    expect(page.locator("#dashboardSwitch")).to_be_hidden()
    expect(page.locator("#chatInput")).to_be_visible()
    expect(page.locator("#dashboardStage")).to_be_visible()
    assert page.locator(SHOWN).bounding_box()["width"] > width / 2


def test_back_and_forward_keep_what_each_conversation_has_open(conversation: str, visit, page: Page, dashboard: str):
    settle_filters(page, dashboard)

    page.locator("#nav-primary").get_by_role("link", name="Nouvelle conversation").click()
    expect(page).to_have_url(re.compile(r"/c/new$"))
    expect(page.locator("#dashboardPanel")).to_be_hidden()

    page.go_back()
    expect(page).to_have_url(re.compile(rf"/c/{conversation}\?tdb={dashboard}$"))
    expect(panel(page).get_by_label("Département")).to_have_value("48")

    page.go_forward()
    expect(page).to_have_url(re.compile(r"/c/new$"))
    expect(page.locator("#dashboardPanel")).to_be_hidden()


def test_the_address_alone_says_what_is_open(conversation: str, visit, page_as, page: Page, dashboard: str):
    settle_filters(page, dashboard)
    address = page.url
    assert address.endswith(f"/c/{conversation}?tdb={dashboard}")

    visit(f"/c/{conversation}")
    expect(page.locator("#chatOutput .event-final-answer")).to_be_visible()
    expect(page.locator("#dashboardPanel")).to_be_hidden()

    other = page_as("collegue@inclusion.gouv.fr")
    other.goto(address, wait_until="domcontentloaded")
    expect(settled(other).get_by_label("Département")).to_have_value("")


def test_a_permalink_and_the_open_dashboard_keep_each_other(conversation: str, ask, page: Page, dashboard: str):
    ask("Voici\n\n## Une section\n\nDu texte.\n\n## Une autre\n\nEncore.")
    link = page.locator('[data-anchor-kind="section"]').first
    expect(link).to_be_attached(timeout=15000)
    permalink = link.get_attribute("data-anchor-url")

    page.goto(f"{permalink}?tdb={dashboard}", wait_until="domcontentloaded")
    settled(page)
    expect(page.locator(".permalink-target")).to_have_text(re.compile("Une section"))
    page.wait_for_function("() => installed.then(Boolean)")
    assert page.url.endswith(f"{permalink}?tdb={dashboard}")

    page.locator("#dashboardClose").click()
    assert page.url.endswith(permalink)


def test_the_address_follows_the_variant_shown(conversation: str, page: Page, dashboard: str):
    variants = """<!DOCTYPE html><meta charset="utf-8"><p id="q"></p><a href="?q=nord">Nord</a>
<script>document.getElementById('q').textContent = new URLSearchParams(location.search).get('q');</script>"""
    serve(dashboard, {"index.html": variants})
    page.evaluate(f"openDashboard('{dashboard}', {{ search: '?q=sud' }})")
    expect(settled(page).locator("#q")).to_have_text("sud")
    expect(page).to_have_url(re.compile(rf"\?tdb={dashboard}&q=sud$"))

    settled(page).get_by_role("link", name="Nord").click()
    expect(page).to_have_url(re.compile(rf"\?tdb={dashboard}&q=nord$"))

    page.reload(wait_until="domcontentloaded")
    expect(settled(page).locator("#q")).to_have_text("nord")


def test_a_dashboard_alone_on_its_line_has_a_card(conversation: str, ask, page: Page, dashboard: str):
    link = f"[le tableau](/interactive/{dashboard}/)"
    bare = f"/interactive/{dashboard}/"
    ask(f"Voici :\n\n{link}\n\nou {link} dans une phrase, ou {bare}, ou [ailleurs](/interactive/dossier-inconnu/)")
    answer = page.locator(".event-final-answer").last
    card = answer.locator(".dashboard-card")
    expect(card).to_have_count(1, timeout=15000)
    expect(card).to_contain_text("Candidatures par département")
    expect(card).to_contain_text("Par e2e@inclusion.gouv.fr")
    expect(answer.get_by_role("link", name=bare, exact=True)).to_be_visible()
    live = card.evaluate("card => card.outerHTML")
    copied = answer.evaluate("a => { getSelection().selectAllChildren(a); return getSelection().toString(); }")
    assert (
        "le tableau" in copied.split("ou le tableau")[0] and "Ouvrir à côté" not in copied and "Par e2e" not in copied
    )

    with page.context.expect_page() as full:
        card.get_by_role("link", name="Plein écran").click()
    expect(full.value).to_have_url(re.compile(rf"/interactive/{dashboard}/$"))
    full.value.close()
    expect(page.locator("#dashboardPanel")).to_be_hidden()

    card.get_by_role("link", name="Ouvrir à côté").click()
    expect(panel(page).locator("#version")).to_have_text("version 1")

    update_dashboard(slug=dashboard, updater_email="e2e@inclusion.gouv.fr", is_archived=True)
    page.reload(wait_until="domcontentloaded")
    expect(card).to_contain_text("Archivé")
    assert (
        live.split("dashboard-card-owner")[0]
        == card.evaluate("card => card.outerHTML").split("dashboard-card-owner")[0]
    )


def test_the_owner_is_named_to_the_reader_and_to_the_agent(conversation: str, ask, page_as, page: Page, dashboard: str):
    opened(page, dashboard)
    expect(page.locator("#dashboardOwner")).to_have_text("Par e2e@inclusion.gouv.fr")
    ask("Change le titre")
    answer = page.locator(".event-final-answer").last
    expect(answer).to_contain_text("appartient à « e2e@inclusion.gouv.fr », pas à la personne qui écrit", timeout=15000)
    expect(answer).to_contain_text("oui explicite dans le tour courant")

    owner = page_as("e2e@inclusion.gouv.fr")
    owner.goto(f"/c/new?tdb={dashboard}", wait_until="domcontentloaded")
    expect(owner.locator("#dashboardOwner")).to_have_text("Par vous")
    settled(owner)
    owner.locator("#chatInput").fill("Change le titre")
    owner.locator("#chatSendBtn").click()
    expect(owner.locator(".event-final-answer")).to_contain_text(
        "appartient à « e2e@inclusion.gouv.fr », la personne qui écrit", timeout=15000
    )


def test_a_default_the_new_version_changes_shows_unless_its_reader_had_chosen(
    conversation: str, page: Page, dashboard: str
):
    opened(page, dashboard)

    change(page, dashboard, {"index.html": INDEX.replace('value="48"', 'value="48" selected')})

    expect(page.frame_locator(SHOWN).get_by_label("Département")).to_have_value("48", timeout=20000)


# Un filtre que la page enregistre dès qu'il change, comme beaucoup de tableaux qui ne le déclarent pas.
AUTOSAVED = """
document.getElementById('departement').addEventListener('change', (e) => fetch('/api/query', {
  method: 'POST', body: JSON.stringify({ sql: 'insert', params: [e.target.value] }),
}));
"""


@pytest.mark.parametrize("declared", [True, False], ids=["déclaré", "non déclaré"])
def test_a_field_the_page_saves_itself_is_never_played_again(
    conversation: str, page: Page, dashboard: str, declared: bool
):
    saved = []
    page.route("**/api/query", lambda route: (saved.append(route.request.post_data), route.fulfill(json={})))
    serve(dashboard, {"app.js": SCRIPT + AUTOSAVED})
    update_dashboard(slug=dashboard, updater_email="e2e@inclusion.gouv.fr", has_persistence=declared)
    settle_filters(page, dashboard)
    assert len(saved) == 1

    change(page, dashboard, {"app.js": SCRIPT.replace("version 1", "version 2") + AUTOSAVED})
    page.get_by_role("button", name="Afficher la nouvelle version").click(timeout=25000)

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    assert panel(page).locator("body").evaluate("() => window.scrollY") == 400

    page.reload(wait_until="domcontentloaded")
    expect(settled(page).locator("#picked")).to_be_empty()
    assert len(saved) == 1


def test_a_filter_of_a_dashboard_that_saves_other_things_is_put_back(conversation: str, page: Page, dashboard: str):
    update_dashboard(slug=dashboard, updater_email="e2e@inclusion.gouv.fr", has_persistence=True)
    settle_filters(page, dashboard)

    change(page, dashboard, {"app.js": SCRIPT.replace("version 1", "version 2")})

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    expect(panel(page).get_by_label("Département")).to_have_value("48")
    expect(page.locator("#dashboardShowNew")).to_be_hidden()


# Des tableaux qui enregistrent, chacun à sa façon ; `sent` reçoit ce que la page envoie.
SAVES = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><p id="version">version 1</p><script>
const save = (key, value) => fetch('/api/query', { method: 'POST', body: JSON.stringify({ sql: 'insert', params: [key, value] }) });
</script>%s</html>"""
ROWS = SAVES % "".join(
    f'<input name="note" value="{value}" onchange="save(\'{value}\', this.value)">'
    for value in ("Alpha", "Beta", "Gamma")
)
WHILE_TYPING = (
    SAVES
    % """<input id="a"><button>Rien</button><script>
let wait;
a.addEventListener('input', () => { clearTimeout(wait); wait = setTimeout(() => save('a', a.value), 300); });
</script>"""
)
TWO_FIELDS = SAVES % "".join(f'<input id="{key}" onchange="save(\'{key}\', this.value)">' for key in "ab")


@pytest.fixture
def sent(page: Page) -> list[list[str]]:
    """Ce que les pages enregistrent, dans l'ordre ; le serveur refuse ce qui commence par « refusé »."""
    received = []

    def answer(route: Route) -> None:
        received.append(route.request.post_data_json["params"])
        route.fulfill(status=502) if received[-1][1].startswith("refusé") else route.fulfill(json={})

    page.route("**/api/query", answer)
    return received


def saving(page: Page, slug: str, html: str, *, declared: bool = True) -> FrameLocator:
    serve(slug, {"index.html": html})
    update_dashboard(slug=slug, updater_email="e2e@inclusion.gouv.fr", has_persistence=declared)
    return opened(page, slug)


def test_rows_of_fields_that_nothing_tells_apart_keep_their_values(
    conversation: str, page: Page, dashboard: str, sent: list
):
    saving(page, dashboard, ROWS)
    values = "() => [...document.querySelectorAll('input')].map((field) => field.value)"

    change(page, dashboard, {"index.html": ROWS.replace("version 1", "version 2")})
    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    assert panel(page).locator("body").evaluate(values) == ["Alpha", "Beta", "Gamma"]

    page.reload(wait_until="domcontentloaded")
    assert settled(page).locator("body").evaluate(values) == ["Alpha", "Beta", "Gamma"]
    assert sent == []


@pytest.mark.parametrize("declared", [True, False], ids=["déclaré", "non déclaré"])
def test_a_field_saved_while_typing_is_not_played_again_once_left(
    conversation: str, page: Page, dashboard: str, sent: list, declared: bool
):
    shown = saving(page, dashboard, WHILE_TYPING, declared=declared)
    with page.expect_response("**/api/query"):
        shown.locator("#a").press_sequentially("mien")
    shown.locator("#version").click()

    change(page, dashboard, {"index.html": WHILE_TYPING.replace("version 1", "version 2")})
    page.get_by_role("button", name="Afficher la nouvelle version").click(timeout=25000)

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)
    page.wait_for_timeout(1000)
    assert sent == [["a", "mien"]]


def test_a_text_the_server_refused_is_put_back_without_being_sent_again(
    conversation: str, page: Page, dashboard: str, sent: list
):
    shown = saving(page, dashboard, TWO_FIELDS)
    shown.locator("#a").press_sequentially("refusé")
    shown.locator("#b").press_sequentially("accepté")
    shown.locator("#version").click()

    change(page, dashboard, {"index.html": TWO_FIELDS.replace("version 1", "version 2")})

    page.get_by_role("button", name="Afficher la nouvelle version").click(timeout=25000)

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)
    expect(panel(page).locator("#a")).to_have_value("refusé")
    assert sent == [["a", "refusé"], ["b", "accepté"]]


# Une note par ligne, chacune avec son bouton : ce qu'on écrit n'est enregistré qu'au clic.
WITH_BUTTONS = SAVES % (
    "".join(
        f'<p><input id="{key}"><button onclick="save(\'{key}\', {key}.value)">Garder {key}</button></p>' for key in "ab"
    )
    + '<select id="etat" onchange="save(\'etat\', this.value)"><option>neuf</option><option>refusé</option></select>'
)


@pytest.mark.parametrize("declared", [True, False], ids=["déclaré", "non déclaré"])
def test_a_text_never_sent_outlives_a_reload_and_a_new_version(
    conversation: str, page: Page, dashboard: str, sent: list, declared: bool
):
    shown = saving(page, dashboard, WITH_BUTTONS, declared=declared)
    shown.locator("#a").press_sequentially("120")
    with page.expect_response("**/api/query"):
        shown.get_by_role("button", name="Garder a").click()
    shown.locator("#b").press_sequentially("12")

    page.reload(wait_until="domcontentloaded")
    expect(settled(page).locator("#b")).to_have_value("12")
    expect(panel(page).locator("#a")).to_have_value("")

    change(page, dashboard, {"index.html": WITH_BUTTONS.replace("version 1", "version 2")})
    page.get_by_role("button", name="Afficher la nouvelle version").click(timeout=25000)

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)
    expect(panel(page).locator("#b")).to_have_value("12")
    assert sent == [["a", "120"]]


LOST = "Vos changements non enregistrés seront perdus"
# Tout l'état de la page part d'un bloc, en JSON dans un paramètre.
AS_ONE_BLOCK = SAVES % "".join(
    f"""<input id="{key}" onchange="save('note', JSON.stringify({{a: a.value, b: b.value}}))">""" for key in "ab"
)
# Le texte est transformé avant de partir : rien ne dit s'il est enregistré.
IN_CAPITALS = SAVES % """<input id="a" onchange="save('a', this.value.toUpperCase())">"""


@pytest.mark.parametrize("html", [AS_ONE_BLOCK, IN_CAPITALS], ids=["en un bloc", "transformé"])
def test_a_text_that_may_be_saved_is_not_laid_back(
    conversation: str, page: Page, dashboard: str, sent: list, html: str
):
    shown = saving(page, dashboard, html)
    shown.locator("#a").press_sequentially("mien")
    with page.expect_response("**/api/query"):
        shown.locator("#version").click()

    page.reload(wait_until="domcontentloaded")

    expect(settled(page).locator("#a")).to_have_value("")
    assert len(sent) == 1


@pytest.mark.parametrize("declared", [True, False], ids=["déclaré", "non déclaré"])
def test_a_comment_in_a_field_added_since_the_page_was_loaded_is_told_lost(
    conversation: str, page: Page, dashboard: str, declared: bool
):
    html = (
        SAVES
        % """<div id="place"></div><button onclick="place.innerHTML = '<textarea id=note></textarea>'">Commenter</button>"""
    )
    shown = saving(page, dashboard, html, declared=declared)
    shown.get_by_role("button", name="Commenter").click()
    shown.locator("#note").press_sequentially("brouillon")
    shown.locator("#version").click()

    change(page, dashboard, {"index.html": html.replace("version 1", "version 2")})

    expect(page.locator("#dashboardNote")).to_have_text(LOST, timeout=25000)
    expect(shown.locator("#note")).to_have_value("brouillon")


@pytest.mark.parametrize("declared", [True, False], ids=["déclaré", "non déclaré"])
def test_a_comment_whose_field_the_new_version_renames_is_told_lost(
    conversation: str, page: Page, dashboard: str, declared: bool
):
    html = SAVES % '<textarea id="note"></textarea>'
    shown = saving(page, dashboard, html, declared=declared)
    shown.locator("#note").press_sequentially("brouillon")
    shown.locator("#version").click()

    renamed = html.replace("version 1", "version 2").replace('id="note"', 'id="commentaire"')
    change(page, dashboard, {"index.html": renamed})

    expect(page.locator("#dashboardNote")).to_have_text(LOST, timeout=25000)
    expect(shown.locator("#note")).to_have_value("brouillon")

    page.get_by_role("button", name="Afficher quand même la nouvelle version").click()
    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)


def test_a_text_still_being_typed_is_not_saved_by_the_new_version(
    conversation: str, page: Page, dashboard: str, sent: list
):
    html = SAVES % """<textarea id="note" onchange="save('note', this.value)"></textarea>"""
    shown = saving(page, dashboard, html, declared=False)
    shown.locator("#note").press_sequentially("à moit")

    change(page, dashboard, {"index.html": html.replace("version 1", "version 2")})

    expect(page.locator("#dashboardNote")).to_have_text("Nouvelle version disponible", timeout=25000)
    shown.locator("#note").press_sequentially("ié")
    expect(shown.locator("#note")).to_have_value("à moitié")
    assert sent == []


def test_a_choice_refused_after_an_earlier_one_was_accepted_is_told_lost(conversation: str, page: Page, dashboard: str):
    held = []

    def answer(route: Route) -> None:
        if not held:
            return held.append(route)
        route.fulfill(status=502)
        held[0].fulfill(json={})

    page.route("**/api/query", answer)
    html = SAVES % """<select id="etat" onchange="save('etat', this.value)"><option>0<option>1<option>2</select>"""
    shown = saving(page, dashboard, html)
    shown.locator("#version").click()
    shown.locator("#etat").select_option("1")
    shown.locator("#etat").select_option("2")

    change(page, dashboard, {"index.html": html.replace("version 1", "version 2")})

    expect(page.locator("#dashboardNote")).to_have_text(LOST, timeout=25000)


def test_a_choice_the_server_refused_is_told_lost(conversation: str, page: Page, dashboard: str, sent: list):
    shown = saving(page, dashboard, WITH_BUTTONS)
    shown.locator("#version").click()
    shown.locator("#etat").select_option("refusé")
    shown.locator("#a").press_sequentially("accepté")
    shown.get_by_role("button", name="Garder a").click()

    change(page, dashboard, {"index.html": WITH_BUTTONS.replace("version 1", "version 2")})

    expect(page.locator("#dashboardNote")).to_have_text(LOST, timeout=25000)

    page.get_by_role("button", name="Afficher quand même la nouvelle version").click()

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)
    expect(page.locator("#dashboardNote")).to_be_empty()


def test_a_draft_whose_field_becomes_one_of_several_is_told_lost(conversation: str, page: Page, dashboard: str):
    html = (
        SAVES
        % '<input name="note"><button onclick="this.before(document.querySelector(\'input\').cloneNode())">Ajouter</button>'
    )
    shown = saving(page, dashboard, html, declared=True)
    shown.locator("input").press_sequentially("brouillon")
    shown.get_by_role("button", name="Ajouter").click()

    change(page, dashboard, {"index.html": html.replace("version 1", "version 2")})

    expect(page.locator("#dashboardNote")).to_have_text(LOST, timeout=25000)


@pytest.mark.parametrize("html", [TWO_FIELDS, WITH_BUTTONS], ids=["enregistré en quittant", "jamais envoyé"])
def test_a_link_with_filters_leaves_what_is_being_written(
    conversation: str, ask, page: Page, dashboard: str, sent: list, html: str
):
    ask(f"[la Lozère](/interactive/{dashboard}/?dept=48)")
    link = page.locator(".event-final-answer").last.get_by_role("link", name="la Lozère")
    expect(link).to_be_visible(timeout=15000)
    shown = saving(page, dashboard, html)
    shown.locator("#a").press_sequentially("brouillon")
    shown.locator("#version").click()

    with page.context.expect_page() as beside:
        link.click()

    assert beside.value.url.endswith("?dept=48")
    beside.value.close()
    expect(shown.locator("#a")).to_have_value("brouillon")


def test_a_link_to_another_dashboard_leaves_what_is_being_written(
    conversation: str, ask, page: Page, dashboard: str, another: str, sent: list
):
    ask(f"[les embauches](/interactive/{another}/)")
    link = page.locator(".event-final-answer").last.get_by_role("link", name="les embauches")
    expect(link).to_be_visible(timeout=15000)
    shown = saving(page, dashboard, WITH_BUTTONS)
    shown.locator("#a").press_sequentially("brouillon")
    shown.locator("#version").click()

    with page.context.expect_page() as beside:
        link.click()

    assert beside.value.url.endswith(f"/interactive/{another}/")
    beside.value.close()
    expect(shown.locator("#a")).to_have_value("brouillon")


def test_a_new_version_that_leads_to_another_dashboard_opens_that_one(
    conversation: str, page: Page, dashboard: str, another: str
):
    serve(another, {"data.json": "{}"})
    opened(page, dashboard)

    change(page, dashboard, {"app.js": f"location.replace('/interactive/{another}/')"})

    expect(page.locator("#dashboardTitle")).to_have_text("Embauches", timeout=25000)


def test_a_dashboard_that_only_leads_to_another_opens_that_one(
    conversation: str, page: Page, dashboard: str, another: str
):
    serve(dashboard, {"index.html": f"<!DOCTYPE html><script>location.replace('/interactive/{another}/')</script>"})
    page.evaluate(f"openDashboard('{dashboard}')")

    expect(page.locator("#dashboardTitle")).to_have_text("Embauches", timeout=15000)
    settled(page)
    assert page.evaluate("() => displayedDashboard().slug") == another


@pytest.mark.parametrize("again", ["mended", "asked"])
def test_a_dashboard_that_never_loaded_opens_once_mended_or_asked_again(
    conversation: str, ask, page: Page, dashboard: str, again: str
):
    ask(f"[le tableau](/interactive/{dashboard}/)")
    link = page.locator(".event-final-answer").last.get_by_role("link", name="le tableau")
    expect(link).to_be_visible(timeout=15000)
    page.evaluate("""() => {
        const wait = window.setTimeout;
        window.setTimeout = (then, time) => wait(then, time === DASHBOARD_TIMEOUT ? 2000 : time);
    }""")
    held = []
    page.route("**/muet.js", lambda route: held.append(route))
    serve(dashboard, {"index.html": INDEX.replace("app.js", "/muet.js")})
    link.click()
    expect(page.locator("#dashboardNote")).to_have_text("Le tableau de bord ne se charge pas.", timeout=15000)

    if again == "mended":
        change(page, dashboard, {"index.html": INDEX})
    else:
        serve(dashboard, {"index.html": INDEX})
        link.click()

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 1", timeout=20000)
    expect(page.locator("#dashboardNote")).to_be_empty()


def test_a_version_that_could_not_be_fetched_is_tried_again(conversation: str, page: Page, dashboard: str):
    opened(page, dashboard)
    refused = []

    def once(route: Route) -> None:
        refused.append(route.request.url)
        route.fulfill(status=503) if len(refused) == 1 else route.continue_()

    page.route(f"**/interactive/{dashboard}/", once)

    change(page, dashboard, {"app.js": SCRIPT.replace("version 1", "version 2")})

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)
    assert len(refused) >= 2


def test_a_request_that_fails_does_not_make_a_new_version_broken(conversation: str, page: Page, dashboard: str):
    opened(page, dashboard)

    optional = "fetch('facultatif.json').then((r) => (r.ok ? r.json() : null));"
    change(page, dashboard, {"app.js": SCRIPT.replace("version 1", "version 2") + optional})

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)


def test_the_mention_of_the_open_dashboard_leaves_it_as_it_is(conversation: str, ask, page: Page, dashboard: str):
    settle_filters(page, dashboard)
    ask("Et là ?")
    link = page.locator(".event-dashboard_context a")
    expect(link).to_be_visible(timeout=15000)

    link.click()

    expect(panel(page).get_by_label("Département")).to_have_value("48")


def test_a_link_to_an_undeclared_folder_leaves_the_open_dashboard(conversation: str, ask, page: Page, dashboard: str):
    settle_filters(page, dashboard)
    ask("[ailleurs](/interactive/dossier-inconnu/)")
    link = page.locator(".event-final-answer").last.get_by_role("link", name="ailleurs")
    expect(link).to_be_visible(timeout=15000)

    with page.context.expect_page() as opened:
        link.click()

    opened.value.close()
    expect(panel(page).get_by_label("Département")).to_have_value("48")


# Un champ que la page enregistre dès qu'on le quitte, et relit à son ouverture ; `top` tient lieu de base.
COMMENT = """
const comment = document.getElementById('comment');
comment.value = (top.saved ?? []).at(-1)?.split('|')[1] ?? '';
comment.addEventListener('change', () => { (top.saved ??= []).push(`${VERSION}|${comment.value}`); });
"""


# Le même champ, envoyé au serveur comme le font les tableaux qui enregistrent.
SENT = """
comment.addEventListener('change', () => fetch('/api/query', {
  method: 'POST', body: JSON.stringify({ sql: 'insert', params: [comment.value] }),
}));
"""


def commented(version: str) -> dict[str, str]:
    """Le tableau de base, avec un commentaire enregistré par sa page."""
    return {
        "index.html": INDEX.replace("<div role", '<label>Commentaire <input id="comment"></label><div role'),
        "app.js": f"const VERSION = '{version}';{SCRIPT.replace('version 1', version)}{COMMENT}",
    }


def test_a_field_being_typed_in_holds_a_dashboard_that_saves_until_its_reader_asks(
    conversation: str, page: Page, dashboard: str
):
    page.route("**/api/query", lambda route: route.fulfill(json={}))
    saving = commented("version 1")
    serve(dashboard, {**saving, "app.js": saving["app.js"] + SENT})
    update_dashboard(slug=dashboard, updater_email="e2e@inclusion.gouv.fr", has_persistence=True)
    shown = opened(page, dashboard)
    field = shown.get_by_label("Commentaire")
    field.press_sequentially("à moit")

    change(page, dashboard, commented("version 2"))

    ask_for_it = page.get_by_role("button", name="Afficher la nouvelle version")
    expect(ask_for_it).to_be_visible(timeout=25000)
    expect(page.locator("#dashboardNote")).to_have_text("Nouvelle version disponible")
    field.press_sequentially("ié")
    expect(field).to_have_value("à moitié")
    expect(shown.locator("#version")).to_have_text("version 1")
    assert page.evaluate("() => window.saved") is None

    ask_for_it.click()

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)
    expect(panel(page).get_by_label("Commentaire")).to_have_value("à moitié")
    expect(ask_for_it).to_be_hidden()
    assert page.evaluate("() => window.saved") == ["version 1|à moitié"]


def test_what_a_page_never_sent_is_put_back_in_its_new_version(conversation: str, page: Page, dashboard: str):
    serve(dashboard, commented("version 1"))
    update_dashboard(slug=dashboard, updater_email="e2e@inclusion.gouv.fr", has_persistence=True)
    opened(page, dashboard).get_by_label("Commentaire").press_sequentially("à moitié")

    change(page, dashboard, {"app.js": SCRIPT.replace("version 1", "version 2")})
    page.get_by_role("button", name="Afficher la nouvelle version").click(timeout=25000)

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=20000)
    expect(panel(page).get_by_label("Commentaire")).to_have_value("à moitié")


def test_a_stylesheet_does_not_wait_for_the_reader_of_a_dashboard_that_saves(
    conversation: str, page: Page, dashboard: str
):
    serve(dashboard, commented("version 1"))
    update_dashboard(slug=dashboard, updater_email="e2e@inclusion.gouv.fr", has_persistence=True)
    shown = opened(page, dashboard)
    shown.get_by_label("Commentaire").press_sequentially("à moitié")

    change(page, dashboard, {"style.css": STYLE.replace("rgb(0, 0, 145)", "rgb(201, 25, 30)")})

    expect(shown.locator("h1")).to_have_css("color", "rgb(201, 25, 30)", timeout=25000)
    expect(shown.get_by_label("Commentaire")).to_be_focused()
    expect(page.locator("#dashboardShowNew")).to_be_hidden()
    assert page.evaluate("() => window.saved") is None


def test_the_page_left_does_not_take_the_swap_for_its_reader_leaving_a_field(
    conversation: str, page: Page, dashboard: str
):
    serve(dashboard, commented("version 1"))
    shown = opened(page, dashboard)
    shown.get_by_label("Commentaire").click()

    change(page, dashboard, commented("version 2"))

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    expect(panel(page).get_by_label("Commentaire")).to_be_focused()
    assert [said for said in page.evaluate("() => window.saved ?? []") if said.startswith("version 1")] == []


def test_what_a_dashboard_became_since_it_was_opened_is_known_before_its_swap(
    conversation: str, page: Page, dashboard: str
):
    serve(dashboard, commented("version 1"))
    opened(page, dashboard).get_by_label("Commentaire").press_sequentially("à moit")
    update_dashboard(
        slug=dashboard, updater_email="e2e@inclusion.gouv.fr", has_persistence=True, title="Candidatures annotées"
    )

    change(page, dashboard, commented("version 2"))

    expect(page.locator("#dashboardShowNew")).to_be_visible(timeout=25000)
    expect(page.locator("#dashboardTitle")).to_have_text("Candidatures annotées")
    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 1")


def test_a_first_look_that_failed_does_not_bring_a_page_for_nothing(conversation: str, page: Page, dashboard: str):
    looks = []

    def once(route: Route) -> None:
        looks.append(route.request.url)
        route.fulfill(status=503) if len(looks) == 1 else route.continue_()

    page.route(f"**/api/dashboards/{dashboard}/version", once)
    opened(page, dashboard)
    page.locator(SHOWN).evaluate("frame => { frame.contentWindow.first = true; }")
    page.wait_for_function("() => openedDashboard.print && !openedDashboard.busy", timeout=15000)
    page.evaluate("async () => { await watchDashboard(); await watchDashboard(); }")

    assert page.locator(SHOWN).evaluate("frame => frame.contentWindow.first") is True

    change(page, dashboard, {"app.js": SCRIPT.replace("version 1", "version 2")})
    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)


def test_a_page_reached_inside_the_dashboard_is_followed_like_the_first(conversation: str, page: Page, dashboard: str):
    index = """<!DOCTYPE html><meta charset="utf-8"><p id="version">version 1</p><a href="?vue=nord">Nord</a>
<label hidden>Année <select id="annee"><option>2025</option><option>2026</option></select></label>
<script>if (location.search) { document.querySelector('label').hidden = false; dejaCassee(); }</script>"""
    serve(dashboard, {"index.html": index})
    shown = opened(page, dashboard)
    shown.get_by_role("link", name="Nord").click()
    page.wait_for_function(
        "() => isDashboardKnown() && openedDashboard.frame.contentWindow.location.search === '?vue=nord'"
    )
    shown.get_by_label("Année").select_option("2026")

    change(
        page,
        dashboard,
        {
            "index.html": index.replace("version 1", "version 2").replace(
                "<option>2025", "<option>2024</option><option>2025"
            )
        },
    )

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    expect(panel(page).get_by_label("Année")).to_have_value("2026")
    expect(page.locator("#dashboardNote")).to_be_empty()


def test_a_reload_comes_back_to_the_page_of_the_dashboard_that_was_shown(conversation: str, page: Page, dashboard: str):
    serve(dashboard, {"detail.html": INDEX.replace("<h1>", "<h1>Détail des ")})
    opened(page, dashboard).locator("body").evaluate("() => { location.href = 'detail.html?id=3'; }")
    expect(panel(page).locator("h1")).to_have_text("Détail des Candidatures")
    settle_filters(page)

    page.reload(wait_until="domcontentloaded")

    expect(settled(page).locator("h1")).to_have_text("Détail des Candidatures")
    expect(panel(page).get_by_label("Département")).to_have_value("48")
    assert page.locator(SHOWN).evaluate("frame => frame.contentWindow.location.search") == "?id=3"


# Trois façons de choisir par des boutons, et des boutons qui font plus que choisir ; `top.asked` compte leurs clics.
BUTTONS = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><p id="version">version 1</p>
<div class="one"><span>Période</span> <button class="active" data-p="jour">Par jour</button><button data-p="mois">Par mois</button></div>
<div class="solo" aria-label="Issue"><button class="on">Abouties</button><button class="on">En attente</button><button class="on">Refusées</button></div>
<ul class="many" aria-label="Régions"><li><button aria-pressed="false">Bretagne</button></li><li><button aria-pressed="false">Corse</button></li><li><button>Réinitialiser</button></li></ul>
<div class="acts"><button aria-pressed="false" id="suivre">Suivre</button><button aria-pressed="false" id="envoyer">Envoyer</button>
<button aria-pressed="false" id="fichier">En tableur</button><button aria-pressed="false">Plus</button></div>
<script>
const all = (group) => [...document.querySelectorAll(group + ' button')];
for (const b of all('.one')) b.onclick = () => all('.one').forEach((o) => o.classList.toggle('active', o === b));
let alone = null;
for (const b of all('.solo')) b.onclick = () => {
  alone = alone === b ? null : b;
  all('.solo').forEach((o) => o.classList.toggle('on', !alone || o === alone));
};
for (const b of [...all('.many'), ...all('.acts')]) {
  b.onclick = () => b.setAttribute('aria-pressed', String(b.getAttribute('aria-pressed') !== 'true'));
}
for (const b of all('.acts')) b.addEventListener('click', () => {
  (top.asked ??= []).push(b.textContent);
  if (b.id === 'suivre') fetch('/api/nulle-part', { method: 'POST' }).catch(() => {});
  if (b.id === 'fichier') URL.createObjectURL(new Blob(['a']));
});
</script></html>"""


def test_filters_made_of_buttons_are_told_and_put_back(conversation: str, ask, page: Page, dashboard: str):
    serve(dashboard, {"index.html": BUTTONS})
    shown = opened(page, dashboard)
    for name in ("Par mois", "En attente", "Corse"):
        shown.get_by_role("button", name=name).click()
    ask("Que montre ce graphique ?")
    answer = page.locator(".event-final-answer").last
    for said in ("Période : Par mois", "Issue : En attente", "Régions : Corse"):
        expect(answer).to_contain_text(said, timeout=15000)

    put(dashboard, {"index.html": BUTTONS.replace("version 1", "version 2")})

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    chosen = "() => [...document.querySelectorAll('.active, .on, [aria-pressed=true]')].map((b) => b.textContent)"
    assert panel(page).locator("body").evaluate(chosen) == ["Par mois", "En attente", "Corse"]

    page.reload(wait_until="domcontentloaded")
    panel(page)
    page.wait_for_function("() => isDashboardKnown()")
    assert panel(page).locator("body").evaluate(chosen) == ["Par mois", "En attente", "Corse"]


def test_a_button_that_does_more_than_choose_is_never_clicked_again(conversation: str, page: Page, dashboard: str):
    serve(dashboard, {"index.html": BUTTONS})
    shown = opened(page, dashboard)
    clicked = ["Suivre", "Envoyer", "En tableur", "Plus"]
    for name in clicked:
        shown.get_by_role("button", name=name).click()

    change(page, dashboard, {"index.html": BUTTONS.replace("version 1", "version 2").replace("fetch(", "void (")})

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    assert page.evaluate("() => window.asked") == clicked


# Un choix exclusif dont le second bouton enregistre ; `top.asked` compte leurs clics.
EXCLUSIVE = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><p id="version">version 1</p>
<div aria-label="Vue"><button aria-pressed="true">Mois</button><button aria-pressed="false">Semaine</button></div>
<script>
const all = [...document.querySelectorAll('button')];
for (const b of all) b.onclick = () => {
  (top.asked ??= []).push(b.textContent);
  for (const o of all) o.setAttribute('aria-pressed', String(o === b));
  if (b === all[1]) fetch('/api/nulle-part', { method: 'POST' }).catch(() => {});
};
</script></html>"""


@pytest.mark.parametrize(
    "new",
    [EXCLUSIVE, EXCLUSIVE.replace("fetch(", "void (").replace(">Semaine", ' title="Publier">Semaine')],
    ids=["ecrit", "ecrit-dans-la-nouvelle"],
)
def test_a_group_with_a_button_that_writes_is_left_as_the_page_has_it(
    conversation: str, page: Page, dashboard: str, new: str
):
    serve(dashboard, {"index.html": EXCLUSIVE if new == EXCLUSIVE else EXCLUSIVE.replace("fetch(", "void (")})
    opened(page, dashboard).get_by_role("button", name="Semaine").click()

    serve(dashboard, {"index.html": new.replace("version 1", "version 2")})
    page.evaluate("() => swapFrames(openedDashboard)")

    shown = panel(page)
    expect(shown.locator("#version")).to_have_text("version 2")
    expect(shown.get_by_role("button", name="Mois")).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("() => window.asked") == ["Semaine"]

    shown.get_by_role("button", name="Semaine").click()
    page.reload(wait_until="domcontentloaded")
    settled(page)
    assert page.evaluate("() => window.asked") is None


def test_the_words_of_a_button_say_that_it_does_more_than_choose(conversation: str, page: Page):
    chosen = """names => names.filter(name => {
      const button = document.createElement('button');
      button.textContent = name;
      return onlyChooses(button);
    })"""
    names = [
        "Télécharger",
        "TELECHARGER",
        "telecharger",
        "Réinitialiser",
        "Reset",
        "Vider",
        "Tout effacer",
        "Clear all",
    ]

    assert page.evaluate(chosen, [*names, "Corse", "Clearance", "Par région"]) == ["Corse", "Clearance", "Par région"]


@pytest.mark.parametrize(
    ("sql", "writes"),
    [
        ("\n\tSELECT 1", False),
        ("-- total, last update\nSELECT 1", False),
        ("/* total */ WITH a AS (SELECT 1) SELECT * FROM a", False),
        ("(SELECT 1) UNION (SELECT 2)", False),
        ("-- select\nDELETE FROM a", True),
        ("(WITH a AS (DELETE FROM b RETURNING *) SELECT * FROM a)", True),
        ("insert into a values (1)", True),
    ],
)
def test_a_query_is_told_from_a_write_whatever_comes_before_it(conversation: str, page: Page, sql: str, writes: bool):
    told = page.evaluate(
        "sql => mayWrite('/api/query', { method: 'POST', body: JSON.stringify({ source: 'dashboard_storage', sql }) })",
        sql,
    )

    assert told is writes


def test_a_file_the_page_does_not_use_is_never_downloaded(conversation: str, page: Page, dashboard: str):
    serve(dashboard, {"export.csv": "a;b"})
    asked = []
    # Why: chercher un fichier dans le seul cache du navigateur est aussi une requête, mais elle n'aboutit pas.
    page.on("requestfinished", lambda request: asked.append(request.url.rsplit("/", 1)[-1]))
    opened(page, dashboard)

    change(page, dashboard, {"export.csv": "a;b;c", "app.js": SCRIPT.replace("version 1", "version 2")})

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    assert "export.csv" not in asked


def test_a_script_the_browser_kept_is_taken_again_when_the_dashboard_opens(
    conversation: str, visit, page: Page, dashboard: str
):
    visit(f"/interactive/{dashboard}/")
    expect(page.locator("#version")).to_have_text("version 1")
    serve(dashboard, {"app.js": SCRIPT.replace("version 1", "version 2")})
    # Why: l'adresse signée du stockage est la même pendant une seconde : le navigateur y reprendrait l'ancien fichier.
    page.wait_for_timeout(1100)

    visit(f"/c/{conversation}")
    opened(page, dashboard)

    expect(panel(page).locator("#version")).to_have_text("version 2")


def test_a_page_loaded_before_it_can_be_watched_is_followed_all_the_same(conversation: str, page: Page, dashboard: str):
    # Safari charge une page courte en entier avant la tâche qui suit le départ de la précédente.
    page.evaluate("""() => {
        window.MessageChannel = class {
            port1 = {};
            port2 = { postMessage: () => setTimeout(() => this.port1.onmessage(), 1500) };
        };
    }""")
    settle_filters(page, dashboard)

    change(page, dashboard, {"app.js": SCRIPT.replace("version 1", "version 2")})

    shown = page.frame_locator(SHOWN)
    expect(shown.locator("#version")).to_have_text("version 2", timeout=20000)
    expect(shown.get_by_label("Département")).to_have_value("48")


def test_a_page_is_shown_once_loaded_and_what_its_reader_sets_at_once_is_kept(
    conversation: str, page: Page, dashboard: str
):
    serve(dashboard, commented("version 1"))
    waiting = []
    page.route(f"**/interactive/{dashboard}/data.json", lambda route: waiting.append(route), times=1)
    page.evaluate(f"void openDashboard('{dashboard}')")
    field = page.frame_locator(SHOWN).get_by_label("Commentaire")
    field.press_sequentially("lu trop vite")
    assert page.evaluate("() => isDashboardKnown()") is False
    waiting.pop().fulfill(status=404)
    page.wait_for_function("() => isDashboardKnown()")
    page.locator("#chatInput").focus()

    change(page, dashboard, commented("version 2"))

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    expect(panel(page).get_by_label("Commentaire")).to_have_value("lu trop vite")


def test_a_card_opens_a_tab_where_the_page_has_no_panel(conversation: str, ask, page: Page, dashboard: str):
    ask(f"Voici :\n\n/interactive/{dashboard}/")
    beside = page.locator(".dashboard-card").get_by_role("link", name="Ouvrir à côté")
    expect(beside).to_be_visible(timeout=15000)
    page.locator("#dashboardPanel").evaluate("panel => panel.remove()")

    with page.context.expect_page() as tab:
        beside.click()

    expect(tab.value).to_have_url(re.compile(rf"/interactive/{dashboard}/$"))
    expect(page).to_have_url(re.compile(rf"/c/{conversation}$"))


# Une horloge, qui ne laisse jamais la page immobile, et un calendrier qui remplit son champ par un script.
CLOCK = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><p id="clock"></p>
<label>Département <select id="departement"><option>Ain</option><option>Nord</option></select></label>
<label>Jour <input id="jour"></label><button>Choisir le 14</button><label>Page <input id="page"></label>
<script>
setInterval(() => { document.getElementById('clock').textContent = performance.now(); }, 50);
const fill = (id, value) => {
  document.getElementById(id).value = value;
  document.getElementById(id).dispatchEvent(new Event('change', { bubbles: true }));
};
document.querySelector('button').onclick = () => fill('jour', '14');
fill('page', '1');
</script></html>"""


def test_what_a_reader_sets_in_a_page_that_never_gets_still_is_theirs(conversation: str, page: Page, dashboard: str):
    serve(dashboard, {"index.html": CLOCK})
    page.evaluate(f"void openDashboard('{dashboard}')")
    shown = page.frame_locator(SHOWN)
    shown.get_by_label("Département").focus()
    page.keyboard.type("Nord")
    shown.get_by_role("button", name="Choisir le 14").click()
    assert page.evaluate("() => isDashboardKnown()") is False

    page.wait_for_function("() => isDashboardKnown()", timeout=15000)

    changed = page.evaluate("() => changedInDashboard(openedDashboard).set.map(({ key, chosen }) => [key, chosen])")
    assert changed == [["departement", "Nord"], ["jour", "14"]]


# Un filtre que la page reconstruit, puis remplit après une requête, quand un autre change.
DEPENDENT = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><p id="version">version 1</p>
<label>Région <select id="region"><option value="">Toutes</option><option>Bretagne</option></select></label>
<span id="place"><label>Département <select id="departement"><option value="">Tous</option></select></label></span>
<script>
const ask = (done) => fetch('departements.json').then((r) => r.json()).then(done);
const place = document.getElementById('place');
document.getElementById('region').addEventListener('change', () => {
  place.innerHTML = place.innerHTML;
  ask((names) => { for (const name of names) document.getElementById('departement').add(new Option(name)); });
});
</script></html>"""
FILLED_AFTER = DEPENDENT.replace(".then(done)", ".then((names) => setTimeout(done, 600, names))")
BY_XHR = DEPENDENT.replace(
    "fetch('departements.json').then((r) => r.json()).then(done);",
    """{
  const request = new XMLHttpRequest();
  request.onload = () => done(JSON.parse(request.response));
  request.open('GET', 'departements.json');
  request.send();
};""",
)


@pytest.mark.parametrize(
    ("html", "seconds"), [(DEPENDENT, 0), (FILLED_AFTER, 12), (BY_XHR, 2)], ids=["fetch", "très lent", "XMLHttpRequest"]
)
def test_a_filter_that_depends_on_another_is_put_back_after_it(
    conversation: str, page: Page, dashboard: str, html: str, seconds: int
):
    wait = [0]

    def answer(route: Route) -> None:
        time.sleep(wait[0])
        route.fulfill(json=["Finistère", "Morbihan"])

    page.route("**/departements.json", answer)
    serve(dashboard, {"index.html": html})
    shown = opened(page, dashboard)
    shown.get_by_label("Région").select_option("Bretagne")
    shown.get_by_label("Département").select_option("Finistère")
    wait[0] = seconds

    change(page, dashboard, {"index.html": html.replace("version 1", "version 2")})

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=40000)
    expect(panel(page).get_by_label("Région")).to_have_value("Bretagne")
    expect(panel(page).get_by_label("Département")).to_have_value("Finistère")
    expect(page.locator("#dashboardNote")).to_be_empty()


def test_a_tab_inside_another_is_put_back(conversation: str, page: Page, dashboard: str):
    html = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><p id="version">version 1</p>
<div><button class="tab active">Synthèse</button><button class="tab">Détail</button></div>
<div id="pane" hidden><button class="tab active">Table</button><button class="tab">Carte</button></div>
<script>for (const tab of document.querySelectorAll('.tab')) tab.onclick = () => {
  for (const other of tab.parentElement.children) other.classList.toggle('active', other === tab);
  if (tab.textContent === 'Détail') setTimeout(() => { document.getElementById('pane').hidden = false; }, 100);
};</script></html>"""
    serve(dashboard, {"index.html": html})
    shown = opened(page, dashboard)
    shown.get_by_role("button", name="Détail").click()
    shown.get_by_role("button", name="Carte").click()

    change(page, dashboard, {"index.html": html.replace("version 1", "version 2")})

    expect(page.frame_locator(SHOWN).locator("#version")).to_have_text("version 2", timeout=25000)
    active = "() => [...document.querySelectorAll('.active')].map((tab) => tab.textContent)"
    assert panel(page).locator("body").evaluate(active) == ["Détail", "Carte"]


def test_a_filter_that_cannot_be_put_back_is_named(conversation: str, page: Page, dashboard: str):
    settle_filters(page, dashboard)

    change(page, dashboard, {"index.html": INDEX.replace('<option value="48">Lozère</option>', "")})

    expect(page.locator("#dashboardNote")).to_have_text("Filtre non remis : Département", timeout=25000)
    expect(panel(page).get_by_label("Département")).to_have_value("")

    change(page, dashboard, {"style.css": STYLE.replace("rgb(0, 0, 145)", "rgb(201, 25, 30)")})
    expect(panel(page).locator("h1")).to_have_css("color", "rgb(201, 25, 30)", timeout=20000)
    expect(page.locator("#dashboardNote")).to_have_text("Filtre non remis : Département")


def test_a_filter_that_cannot_be_put_back_after_a_reload_is_named(conversation: str, page: Page, dashboard: str):
    settle_filters(page, dashboard)
    serve(dashboard, {"index.html": INDEX.replace('<option value="48">Lozère</option>', "")})

    page.reload(wait_until="domcontentloaded")

    expect(page.locator("#dashboardNote")).to_have_text("Filtre non remis : Département", timeout=25000)


@pytest.fixture
def turn(conversation: str, ask, page: Page) -> str:
    """La conversation d'un tour en cours, assez long pour que l'agent y choisisse une cible."""
    ask("[slow:60]")
    expect(page.locator(".event-assistant", has_text="Morceau 1.")).to_be_visible(timeout=15000)
    return conversation


def test_the_dashboard_the_agent_chooses_opens_beside_and_is_named_above_the_message(
    turn: str, page: Page, dashboard: str
):
    dashboard_target.choose(turn, [dashboard])

    expect(panel(page).locator("#version")).to_have_text("version 1")
    expect(page.locator("#chatTargetText")).to_have_text("Sur : Candidatures par département")
    expect(page).to_have_url(re.compile(rf"\?tdb={dashboard}"))
    expect(page.locator(".event-dashboard_target")).to_contain_text("Tableau de bord choisi")


def test_a_dashboard_set_aside_is_named_again_when_the_agent_chooses_it(turn: str, page: Page, dashboard: str):
    opened(page, dashboard)
    page.locator("#chatTargetToggle").click()
    expect(page.locator("#chatTargetText")).to_have_text("Sans ce tableau")

    dashboard_target.choose(turn, [dashboard])

    expect(page.locator("#chatTargetText")).to_have_text("Sur : Candidatures par département")


def stays(page: Page, slug: str | None) -> None:
    """Vérifie que rien ne prend la place du tableau ouvert, ou de l'absence de tableau, une fois la cible suivie."""
    expect(page.locator(".event-dashboard_target").last).to_be_visible()
    page.wait_for_timeout(3000)
    assert page.evaluate("() => openedDashboard?.slug ?? null") == slug


def test_what_the_reader_is_writing_stays_when_the_agent_chooses_another_dashboard(
    turn: str, page: Page, dashboard: str, another: str
):
    serve(another, commented("version 1"))
    update_dashboard(slug=another, updater_email="e2e@inclusion.gouv.fr", has_persistence=True)
    field = opened(page, another).get_by_label("Commentaire")
    field.press_sequentially("à moitié")

    dashboard_target.choose(turn, [dashboard])

    stays(page, another)
    expect(field).to_have_value("à moitié")
    expect(page.locator("#chatTargetText")).to_have_text(
        "Sur : Embauches · Demande en cours : Candidatures par département"
    )
    with page.context.expect_page() as beside:
        page.locator(".event-dashboard_target").get_by_role("link", name="Candidatures par département").click()
    assert beside.value.url.endswith(f"/interactive/{dashboard}/")
    beside.value.close()
    expect(field).to_have_value("à moitié")


@pytest.mark.parametrize("closes", [False, True], ids=["ouvert", "ouvert puis fermé"])
def test_a_dashboard_still_awaited_does_not_replace_what_the_reader_did_meanwhile(
    turn: str, page: Page, dashboard: str, another: str, closes: bool
):
    address = f"**/api/dashboards/{dashboard}/version"
    page.route(address, lambda route: route.fulfill(json={"title": "", "owner": "", "files": {}, "recent": []}))
    with page.expect_response(address):
        dashboard_target.choose(turn, [dashboard])
    opened(page, another)
    if closes:
        page.locator("#dashboardClose").click()

    page.unroute(address)

    stays(page, None if closes else another)
    expect(page.locator("#dashboardTitle")).not_to_have_text("Candidatures par département")


@pytest.mark.parametrize("switches", [False, True], ids=["fermé", "remplacé"])
def test_a_reload_during_the_turn_keeps_what_the_reader_did_of_the_agent_s_choice(
    turn: str, page: Page, dashboard: str, another: str, switches: bool
):
    dashboard_target.choose(turn, [dashboard])
    expect(page.locator("#dashboardTitle")).to_have_text("Candidatures par département")
    settled(page)
    if switches:
        opened(page, another)
    else:
        page.locator("#dashboardClose").click()

    page.reload(wait_until="domcontentloaded")

    expect(page.locator("#chatCancelBtn")).to_be_visible()
    stays(page, another if switches else None)


def test_a_dashboard_created_opens_only_when_none_is_open(turn: str, page: Page, dashboard: str, another: str):
    dashboard_target.add_created(turn, dashboard)
    expect(page.locator("#dashboardTitle")).to_have_text("Candidatures par département")
    settled(page)

    dashboard_target.add_created(turn, another)

    line = page.locator(".event-dashboard_target").last
    expect(line).to_have_text("Tableau de bord créé : Embauches")
    stays(page, dashboard)
    expect(page.locator("#chatTargetText")).to_have_text("Sur : Candidatures par département")
    line.get_by_role("link", name="Embauches").click()
    expect(page.locator("#dashboardTitle")).to_have_text("Embauches")


def test_a_request_on_several_dashboards_counts_them_above_the_message_until_its_end(
    turn: str, page: Page, dashboard: str, another: str
):
    dashboard_target.choose(turn, [dashboard, another])

    expect(page.locator("#chatTargetText")).to_have_text("Demande en cours : 2 tableaux")
    expect(page.locator("#chatTargetToggle")).to_be_hidden()
    expect(page.locator("#dashboardPanel")).to_be_hidden()

    page.locator("#chatCancelBtn").click()
    expect(page.locator("#chatTarget")).to_be_hidden()


def test_the_dashboard_that_goes_with_the_next_message_stays_named_beside_the_count(
    turn: str, page: Page, dashboard: str, another: str
):
    opened(page, dashboard)
    dashboard_target.choose(turn, [dashboard, another])

    target = page.locator("#chatTargetText")
    expect(target).to_have_text("Sur : Candidatures par département · Demande en cours : 2 tableaux")
    page.locator("#chatTargetToggle").click()
    expect(target).to_have_text("Sans ce tableau · Demande en cours : 2 tableaux")


def test_only_whoever_asked_sees_the_agent_s_choice_open(turn: str, page_as, page: Page, dashboard: str, another: str):
    store.update_conversation(turn, access="open")
    other = page_as("collegue@inclusion.gouv.fr")
    other.goto(f"/c/{turn}", wait_until="domcontentloaded")
    expect(other.locator("#chatCancelBtn")).to_be_visible()
    opened(other, another)

    dashboard_target.choose(turn, [dashboard])

    expect(page.locator("#dashboardTitle")).to_have_text("Candidatures par département")
    stays(other, another)
    expect(other.locator("#chatTargetText")).to_have_text(
        "Sur : Embauches · Demande en cours : Candidatures par département"
    )


def test_a_page_opened_during_the_turn_keeps_the_dashboard_its_address_names(
    turn: str, page: Page, dashboard: str, another: str
):
    dashboard_target.choose(turn, [dashboard])
    expect(page.locator("#dashboardTitle")).to_have_text("Candidatures par département")

    beside = page.context.new_page()
    beside.goto(f"/c/{turn}?tdb={another}", wait_until="domcontentloaded")

    stays(beside, another)


def test_a_dashboard_created_does_not_open_in_place_of_the_one_still_awaited(
    turn: str, page: Page, dashboard: str, another: str
):
    address = f"**/api/dashboards/{dashboard}/version"
    page.route(address, lambda route: route.fulfill(json={"title": "", "owner": "", "files": {}, "recent": []}))
    with page.expect_response(address):
        dashboard_target.choose(turn, [dashboard])
    dashboard_target.add_created(turn, another)
    expect(page.locator(".event-dashboard_target")).to_have_count(2)

    page.unroute(address)

    expect(page.locator("#dashboardTitle")).to_have_text("Candidatures par département", timeout=10000)
    stays(page, dashboard)


def test_a_dashboard_by_variant_waits_for_its_reader_to_choose_one(turn: str, page: Page, dashboard: str):
    dashboard_target.add_created(turn, dashboard, by_variant=True)
    stays(page, None)

    page.evaluate(f"openDashboard('{dashboard}', {{ search: '?q=48' }})")
    settled(page)
    page.locator(".event-dashboard_target a").click()
    page.wait_for_timeout(1000)
    assert page.evaluate("() => shownVariant()") == "48"


def test_the_agent_s_choice_opens_in_place_of_a_page_gone_to_another_site(
    turn: str, page: Page, dashboard: str, another: str
):
    opened(page, another)
    page.route("https://ailleurs.example/", lambda route: route.fulfill(content_type="text/html", body="Ailleurs"))
    page.locator(SHOWN).evaluate("frame => { frame.contentWindow.location.href = 'https://ailleurs.example/'; }")
    expect(page.frame_locator(SHOWN).locator("body")).to_have_text("Ailleurs")

    dashboard_target.choose(turn, [dashboard])

    expect(page.locator("#dashboardTitle")).to_have_text("Candidatures par département")


@pytest.mark.parametrize("to_new", [True, False], ids=["nouvelle", "autre"])
def test_the_count_of_a_request_stays_with_its_conversation(
    turn: str, page: Page, dashboard: str, another: str, to_new: bool
):
    other = store.create_conversation(user_id=store.get_conversation(turn).user_id).id
    store.add_message(other, "user", "Bonjour")
    page.reload(wait_until="domcontentloaded")
    dashboard_target.choose(turn, [dashboard, another])
    expect(page.locator("#chatTargetText")).to_have_text("Demande en cours : 2 tableaux")

    page.locator(f"#sidebar a[href='/c/{'new' if to_new else other}']").first.click()
    expect(page).to_have_url(re.compile(rf"/c/{'new' if to_new else other}$"))
    expect(page.locator("#chatTarget")).to_be_hidden()
    opened(page, dashboard)

    expect(page.locator("#chatTargetText")).to_have_text("Sur : Candidatures par département")
