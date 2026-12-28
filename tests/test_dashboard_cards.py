"""La carte d'un tableau de bord dans une réponse : lequel en a une, ce qu'elle dit, et une seule lecture par fil."""

import pytest
from sqlalchemy import Engine, event

from web import config, conversation_html, users
from web.database import store
from web.db import get_db
from web.db import test_transaction as _test_tx
from web.helpers import utcnow
from web.models import Dashboard
from web.stores.dashboards import NamedDashboard

ALICE = "alice@example.com"


def named(slug: str = "candidatures", **changes) -> NamedDashboard:
    return NamedDashboard(slug, "Candidatures <2025>", ALICE, "Alice Martin", False, False)._replace(**changes)


def answer(text: str, *dashboards: NamedDashboard, partial: bool = False) -> str:
    return str(conversation_html.answer_block("abcdefgh", [(2, text)], partial, True, dashboards)["html"])


def test_a_lone_link_to_a_dashboard_shows_as_its_card():
    html = answer("Voici :\n\n[le tableau](/interactive/candidatures/?q=48)", named())

    assert "Candidatures &lt;2025&gt;" in html and "Par Alice Martin</span>" in html and "Archivé" not in html
    assert html.count('href="/interactive/candidatures/?q=48"') == 3
    assert ">Ouvrir à côté</a>" in html and ">Plein écran</a>" in html
    assert ">le tableau</a>" in html


@pytest.mark.parametrize(
    ("line", "variant"),
    [
        ("[Nord & Est](/interactive/candidatures/?q=48)", "Nord &amp; Est"),
        ("/interactive/candidatures/?q=48", "48"),
        ("[Lozère](/interactive/candidatures/?dept=48)", "Lozère"),
        ("[Employeurs](/interactive/candidatures/#employeurs)", "Employeurs"),
        ("/interactive/candidatures/?dept=48", "dept=48"),
        ("/interactive/candidatures/?dept=Loz%C3%A8re+Nord", "dept=Lozère Nord"),
        ("/interactive/candidatures/#%C3%A9tat", "état"),
        ("[Candidatures](/interactive/candidatures/#employeurs)", "employeurs"),
        ("[Candidatures](/interactive/candidatures/?q=48)", "48"),
        ("[/interactive/candidatures/?q=é](/interactive/candidatures/?q=é)", "é"),
        ("[Nord\n<b>Est</b>](/interactive/candidatures/?q=48)", "Nord Est"),
        ("[![](/x.png)](/interactive/candidatures/?q=48)", "48"),
        (r"[\<b>](/interactive/candidatures/?q=48)", "&lt;b&gt;"),
    ],
)
def test_the_card_of_a_part_of_a_dashboard_tells_which_one_it_opens(line, variant):
    html = answer(line, named(title="Candidatures"))

    assert f'dashboard-card-title">Candidatures · {variant}</span>' in html
    assert f'aria-label="Ouvrir à côté : Candidatures · {variant}"' in html
    assert f'aria-label="Plein écran : Candidatures · {variant}, dans un nouvel onglet"' in html


def test_a_variant_named_as_its_dashboard_is_not_named_twice():
    assert "Candidatures ·" not in answer("/interactive/candidatures/?q=Candidatures", named(title="Candidatures"))


@pytest.mark.parametrize("line", ["/interactive/candidatures/", "- **/interactive/candidatures**"])
def test_a_bare_address_alone_on_its_line_shows_as_the_card_of_its_dashboard(line):
    assert "dashboard-card" in answer(f"C'est prêt :\n\n{line}", named())


@pytest.mark.parametrize(
    ("text", "address"),
    [
        ("Voir /interactive/candidatures/.", "/interactive/candidatures/"),
        ("Voir (/interactive/candidatures/?q=48), prêt", "/interactive/candidatures/?q=48"),
        ("Voir /interactive/candidatures/?q=Auvergne+Rhone.", "/interactive/candidatures/?q=Auvergne+Rhone"),
        ("Voir /interactive/candidatures/?dep=59,62, prêt", "/interactive/candidatures/?dep=59,62"),
        ("Voir (/interactive/candidatures/?dep=[59])", "/interactive/candidatures/?dep=[59]"),
        ("Voir /interactive/candidatures/#/onglet/2 !", "/interactive/candidatures/#/onglet/2"),
        ("Voir « /interactive/candidatures/ »", "/interactive/candidatures/"),
        ("Voir /interactive/candidatures/?q=48… ou pas", "/interactive/candidatures/?q=48"),
        ("Voir /interactive/candidatures/?q=48—fin", "/interactive/candidatures/?q=48"),
        ("Voir {/interactive/candidatures/?q=48}", "/interactive/candidatures/?q=48"),
        ("| x |\n|---|\n| /interactive/candidatures/ |", "/interactive/candidatures/"),
    ],
)
def test_a_bare_address_in_a_sentence_becomes_a_link(text, address):
    html = answer(text, named())

    assert f'<a href="{address}">{address}</a>' in html and "dashboard-card" not in html


@pytest.mark.parametrize(
    "text",
    [
        "`/interactive/candidatures/`",
        "```\n/interactive/candidatures/\n```",
        "<code>/interactive/candidatures/</code>",
        "[voir /interactive/candidatures/ ici](https://ailleurs.example/)",
        "/interactive/inconnu/",
        "/interactive/candidatures/export.csv",
        "/app/data/interactive/candidatures/",
    ],
)
def test_an_address_in_code_in_a_link_or_of_no_known_dashboard_stays_as_written(text):
    assert answer(text, named()) == answer(text)


@pytest.mark.parametrize("line", ["[x](/interactive/candidatures/)", "/interactive/candidatures/"])
def test_the_line_being_written_has_no_card_yet(line):
    assert "dashboard-card" not in answer(f"Voici :\n{line}", named(), partial=True)
    assert "dashboard-card" in answer(f"Voici :\n{line}\n", named(), partial=True)
    assert "dashboard-card" in answer(f"{line}\nPuis", named(), partial=True)


def test_an_archived_dashboard_says_so():
    assert "Archivé" in answer("[x](/interactive/candidatures/)", named(archived=True))


@pytest.mark.parametrize(
    "href",
    [
        "/interactive/inconnu/",
        "/interactive/candidatures/export.csv",
        "https://ailleurs.example/interactive/candidatures/",
        "//ailleurs.example/interactive/candidatures/",
        "///interactive/candidatures/",
        "https://[/interactive/candidatures/",
        "/dashboards/candidatures/edit",
    ],
)
def test_a_link_that_opens_no_known_dashboard_stays_a_link(href):
    assert "dashboard-card" not in answer(f"[x]({href})", named())


def test_the_full_address_of_autometa_is_known(mocker):
    mocker.patch.object(config, "BASE_URL", "https://autometa.example")

    assert "dashboard-card" in answer("[x](https://autometa.example/interactive/candidatures)", named())


def test_a_finished_answer_follows_what_its_dashboard_becomes(mocker):
    rendered = {}
    messages = [(1, "user", "Q"), (2, "assistant", "[x](/interactive/candidatures/)")]
    for title in ("Avant", "Après"):
        mocker.patch.object(
            conversation_html.store, "name_dashboards", return_value={"candidatures": named(title=title)}
        )
        assert title in conversation_html.thread("abcdefgh", messages, rendered=rendered)["blocks"][1]["html"]


@pytest.fixture
def conversation(_db):
    """Une conversation dont deux réponses citent trois tableaux de bord, l'un sans personne connue, un autre inconnu."""
    with _test_tx():
        users.heard_of(ALICE, "Alice Martin")
        with get_db() as session:
            for slug, owner in (("un", "Alice@example.com"), ("deux", "bob@example.com"), ("trois", ALICE)):
                session.add(
                    Dashboard(slug=slug, title=slug, first_author_email=owner, created_at=utcnow(), updated_at=utcnow())
                )
        conv_id = store.create_conversation(user_id=ALICE).id
        for kind, content in (
            ("user", "Q"),
            ("assistant", "- [a](/interactive/un/)\n- [b](/interactive/deux/)\n- [c](/interactive/inconnu/)"),
            ("user", "Q"),
            ("assistant", "[d](/interactive/trois/)"),
        ):
            store.add_message(conv_id, kind, content)
        yield conv_id


@pytest.mark.integration
def test_the_dashboards_of_a_thread_are_read_at_once_and_shown_alike_live_and_reopened(conversation):
    asked = []

    def note(conn, cursor, statement, *_) -> None:
        if "FROM dashboards" in statement:
            asked.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        reopened = conversation_html.output(conversation, False)["blocks"]
    finally:
        event.remove(Engine, "before_cursor_execute", note)
    live = conversation_html.Live(conversation, 0).look(False)["blocks"]

    assert len(asked) == 1
    html = [str(block["html"]) for block in reopened if block["kind"] == "assistant"]
    assert html == [str(block["html"]) for block in live if block["kind"] == "assistant"]
    assert [text.count("dashboard-card-title") for text in html] == [2, 1]
    assert "Par Alice Martin" in html[0] and "Par bob@example.com" in html[0]
