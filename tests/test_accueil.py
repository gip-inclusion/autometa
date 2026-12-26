from datetime import datetime, timedelta, timezone

import pytest

from web import config
from web.database import store
from web.db import get_db
from web.engine_limits import Usage
from web.helpers import utcnow
from web.models import Dashboard

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


def _h(email="alice@x"):
    return {"X-Forwarded-Email": email}


def _make_conversation(user_id="carol@x", title="Ma conversation"):
    conv = store.create_conversation(user_id=user_id)
    store.update_conversation(conv.id, title=title)
    return conv.id


def _make_dashboard():
    slug = "tdb-1"
    now = datetime.now(timezone.utc)
    with get_db() as session:
        session.add(
            Dashboard(
                slug=slug,
                title="Mon TDB",
                description="desc",
                website="emplois",
                category="c",
                first_author_email="alice@x",
                is_archived=False,
                has_api_access=False,
                has_cron=False,
                has_persistence=False,
                created_at=now,
                updated_at=now,
            )
        )
    return slug


def _make_report():
    return store.create_report(title="Mon rapport", content="contenu", user_id="alice@x").id


def _make_item(item_type):
    if item_type == "conversation":
        return _make_conversation()
    if item_type == "report":
        return str(_make_report())
    return _make_dashboard()


def test_home_shows_my_favorites_in_order(client):
    conv_id = _make_conversation()
    slug = _make_dashboard()
    store.add_favorite("alice@x", "app", slug)
    store.add_favorite("alice@x", "conversation", conv_id)

    html = client.get("/", headers=_h()).text

    assert "Favoris" in html
    assert html.index("Mon TDB") < html.index("Ma conversation")
    assert f'href="/c/{conv_id}"' in html


def test_home_shows_a_favorite_report(client):
    report_id = _make_report()
    store.add_favorite("alice@x", "report", str(report_id))

    html = client.get("/", headers=_h()).text

    assert "Mon rapport" in html


def test_home_hides_favorites_of_other_users(client):
    conv_id = _make_conversation(user_id="bob@x")
    store.add_favorite("bob@x", "conversation", conv_id)

    html = client.get("/", headers=_h("alice@x")).text

    assert "Ma conversation" not in html


def test_home_shows_an_empty_state_when_i_have_no_favorite(client):
    html = client.get("/", headers=_h()).text

    assert "Aucun favori" in html


def test_home_skips_favorites_pointing_at_a_deleted_item(client):
    conv_id = _make_conversation()
    store.add_favorite("alice@x", "conversation", conv_id)
    store.delete_conversation(conv_id)

    response = client.get("/", headers=_h())

    assert response.status_code == 200
    assert "Ma conversation" not in response.text


def test_home_no_longer_shows_the_data_sources_block(client):
    html = client.get("/", headers=_h()).text

    assert "Sources de données" not in html


def test_home_shows_pinned_above_favorites(client):
    conv_id = _make_conversation()
    store.pin_conversation(conv_id, "Épinglé par un admin")
    store.add_favorite("alice@x", "conversation", conv_id)

    html = client.get("/", headers=_h()).text

    assert html.index("</i>Épinglés") < html.index("</i>Favoris")


def test_favorite_tiles_carry_the_full_title_for_hover(client):
    conv_id = _make_conversation()
    store.add_favorite("alice@x", "conversation", conv_id)

    html = client.get("/", headers=_h()).text

    assert 'title="Ma conversation"' in html


@pytest.mark.parametrize(
    "item_type,expected",
    [("conversation", "Ma conversation"), ("report", "Label admin"), ("app", "Label admin")],
)
def test_a_pin_label_wins_except_for_conversations(client, item_type, expected):
    item_id = _make_item(item_type)
    store.pin_item(item_type, item_id, "Label admin")

    html = client.get("/", headers=_h()).text

    assert expected in html


def test_a_pinned_conversation_without_title_falls_back_to_its_label(client):
    conv_id = _make_conversation(title=None)
    store.pin_item("conversation", conv_id, "Label admin")

    html = client.get("/", headers=_h()).text

    assert "Label admin" in html


def test_the_knowledge_base_is_reachable_from_the_sources_page(client):
    """Les connaissances ne sont plus une entrée de menu : elles sont une carte du groupe Interne."""
    html = client.get("/sources", headers=_h()).text

    assert "Connaissances" in html
    assert 'href="/knowledge"' in html


def test_the_menu_no_longer_carries_a_knowledge_entry(client):
    assert 'href="/knowledge"' not in client.get("/", headers=_h()).text


def test_the_sources_entry_is_marked_active_on_the_knowledge_pages(client):
    """Les connaissances vivent sous Sources : c'est cette entrée qui porte l'état actif."""
    html = client.get("/knowledge", headers=_h()).text

    index = html.index('href="/sources"')
    assert 'aria-current="page"' in html[index : index + 200]


def _count_queries(fn):
    from sqlalchemy import event

    from web.db import get_engine

    engine = get_engine()
    count = 0

    def before(*args, **kwargs):
        nonlocal count
        count += 1

    event.listen(engine, "before_cursor_execute", before)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", before)
    return count


def test_the_home_page_query_count_does_not_grow_with_favorites(client):
    conv_id = _make_conversation()
    store.add_favorite("alice@x", "conversation", conv_id)
    one = _count_queries(lambda: client.get("/", headers=_h()))

    for _ in range(5):
        store.add_favorite("alice@x", "conversation", _make_conversation())
    six = _count_queries(lambda: client.get("/", headers=_h()))

    assert six == one


def _home_with_usage(client, mocker, email="admin@x", **usage):
    mocker.patch.object(config, "ADMIN_USERS", ["admin@x"])
    read = mocker.patch("web.routes.html.engine_limits.claude_usage", return_value=Usage(**usage))
    return client.get("/", headers=_h(email)).text.replace("&nbsp;", " ").replace("\u00a0", " "), read


def _window(share, **until_reset):
    return {"utilization": share, "resetsAt": utcnow() + timedelta(**until_reset)}


def test_an_admin_sees_how_full_the_claude_windows_are(client, mocker):
    html, _ = _home_with_usage(
        client,
        mocker,
        taken_at=utcnow() - timedelta(minutes=12),
        five_hour=_window(0.16, hours=2),
        seven_day=_window(0.31, days=2),
    )

    assert "Usage de Claude" in html
    assert "16 %" in html
    assert "31 %" in html
    assert html.count("Remise à zéro ") == 2
    assert "Relevé il y a 12 min" in html
    assert "tout le compte Claude" in html


def test_a_window_reset_since_the_reading_shows_no_percentage(client, mocker):
    html, _ = _home_with_usage(
        client,
        mocker,
        taken_at=utcnow() - timedelta(hours=6),
        five_hour=_window(0.87, hours=-1),
        seven_day=_window(0.31, days=2),
    )

    assert "87 %" not in html
    assert "usage actuel inconnu" in html
    assert "31 %" in html


def test_a_window_past_its_limit_shows_as_full(client, mocker):
    html, _ = _home_with_usage(client, mocker, taken_at=utcnow(), five_hour=_window(1.02, hours=2))

    assert "100 %" in html


def test_an_admin_is_told_when_there_is_no_reading(client, mocker):
    html, _ = _home_with_usage(client, mocker)

    assert "Aucun relevé disponible" in html
    assert "<progress" not in html


def test_an_admin_is_told_the_limit_is_reached(client, mocker):
    html, _ = _home_with_usage(client, mocker, limited_until=utcnow() + timedelta(hours=1))

    assert "Limite atteinte : Claude reprend " in html


@pytest.mark.parametrize(
    ("usage", "said"),
    [
        ({"five_hour": _window(0.5, hours=2)}, None),
        ({"five_hour": _window(0.75, hours=2)}, "Mode économe (5 heures à 75 %) : les audits attendent."),
        ({"seven_day": _window(0.75, days=5)}, "Mode économe (semaine à 75 %) : les audits attendent."),
        ({"seven_day": _window(0.75, days=1)}, None),
        (
            {"five_hour": _window(0.9, hours=2), "seven_day": _window(0.75, days=5)},
            "Mode économe (5 heures à 90 %) : les nouvelles conversations démarrent sur Sonnet, les audits attendent.",
        ),
        ({"five_hour": _window(1, hours=2), "limited_until": utcnow() + timedelta(hours=2)}, None),
    ],
    ids=["normal", "five hours", "week", "week on time", "sonnet", "limit"],
)
def test_an_admin_is_told_which_mode_applies(client, mocker, usage, said):
    mocker.patch.object(config, "AGENT_BACKEND", "cli")
    html, _ = _home_with_usage(client, mocker, taken_at=utcnow(), **usage)

    assert ("Mode économe" in html) is (said is not None)
    assert (said or "") in html


@pytest.mark.parametrize(("days", "on_time"), [(1, True), (5, False)])
def test_an_admin_is_told_that_a_full_week_is_on_time(client, mocker, days, on_time):
    html, _ = _home_with_usage(client, mocker, taken_at=utcnow(), seven_day=_window(0.8, days=days))

    assert ("Dans les temps." in html) is on_time


def test_the_claude_usage_is_neither_shown_nor_read_for_others(client, mocker):
    html, read = _home_with_usage(client, mocker, "alice@x", taken_at=utcnow(), five_hour=_window(0.16, hours=2))

    assert "Usage de Claude" not in html
    assert "16 %" not in html
    read.assert_not_called()
