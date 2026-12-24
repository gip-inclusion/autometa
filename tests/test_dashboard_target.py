"""La cible d'une demande : le tableau de bord ouvert par la personne, ou choisi par l'agent."""

import json

import pytest

from tests.test_dashboard_context import ALICE, DASHBOARD, PAGE
from web import conversation_html, dashboard_context, dashboard_target
from web.catchup import build_catchup
from web.database import Message, store
from web.db import get_db
from web.helpers import utcnow
from web.models import Dashboard

pytestmark = pytest.mark.integration


@pytest.fixture
def conversation(app):
    with get_db() as session:
        for slug in ("candidatures", "embauches", "visites"):
            session.add(
                Dashboard(
                    slug=slug,
                    title=slug.capitalize(),
                    first_author_email=ALICE,
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
    return store.create_conversation(user_id=ALICE).id


def ask(conv_id: str, beside: bool = False) -> None:
    store.add_message(conv_id, "user", "Change le titre")
    if beside:
        store.add_message(conv_id, "dashboard_context", dashboard_context.attached(DASHBOARD, PAGE, ALICE))


def test_the_dashboard_open_beside_the_question_is_its_target(conversation):
    ask(conversation, beside=True)

    dashboard_target.choose(conversation, ["candidatures"])

    assert dashboard_target.targets(conversation) == ["candidatures"]
    assert [m.type for m in store.get_conversation(conversation).messages] == ["user", "dashboard_context"]


def test_without_a_target_the_agent_chooses_one(conversation):
    ask(conversation)

    dashboard_target.choose(conversation, ["embauches"])

    assert dashboard_target.targets(conversation) == ["embauches"]


def test_another_target_is_refused_until_the_person_agrees(conversation):
    ask(conversation, beside=True)

    with pytest.raises(dashboard_target.TargetHeld, match="« Candidatures » \\(candidatures\\)"):
        dashboard_target.choose(conversation, ["embauches"])
    assert dashboard_target.targets(conversation) == ["candidatures"]

    dashboard_target.choose(conversation, ["embauches"], replace=True)
    assert dashboard_target.targets(conversation) == ["embauches"]


def test_what_a_question_chose_does_not_hold_for_the_next_one(conversation):
    ask(conversation)
    dashboard_target.choose(conversation, ["embauches", "visites"])
    dashboard_target.choose(conversation, ["visites"])
    assert dashboard_target.targets(conversation) == ["embauches", "visites"]

    ask(conversation)

    assert dashboard_target.targets(conversation) == []


def test_dashboards_created_for_one_question_join_the_one_already_its_target(conversation):
    ask(conversation, beside=True)

    dashboard_target.add_created(conversation, "embauches")
    dashboard_target.add_created(conversation, "visites")

    assert dashboard_target.targets(conversation) == ["candidatures", "embauches", "visites"]
    dashboard_target.choose(conversation, ["candidatures"])


def test_the_dashboards_sent_with_messages_that_waited_together_are_all_targets(conversation):
    ask(conversation, beside=True)
    store.add_message(conversation, "assistant", "Fait.")
    embauches = DASHBOARD._replace(slug="embauches", title="Embauches")
    for named in (embauches, DASHBOARD._replace(slug="visites", title="Visites"), None):
        store.add_message(conversation, "user", "Change le titre")
        if named:
            store.add_message(conversation, "dashboard_context", dashboard_context.attached(named, PAGE, ALICE))

    assert dashboard_target.targets(conversation) == ["embauches", "visites"]


def test_an_unknown_dashboard_is_never_a_target(conversation):
    ask(conversation)

    with pytest.raises(ValueError, match="inconnu : ailleurs"):
        dashboard_target.choose(conversation, ["visites", "ailleurs"])

    assert dashboard_target.targets(conversation) == []


@pytest.mark.parametrize(
    ("chosen", "said"),
    [(["a"], "Tableau de bord choisi : "), (["a", "b"], "2 tableaux de bord choisis : ")],
)
def test_the_thread_and_an_engine_that_catches_up_say_what_was_chosen(chosen, said):
    content = json.dumps({"dashboards": [{"slug": slug, "title": f"<{slug}>"} for slug in chosen]})

    html = conversation_html.dashboard_target(content)

    assert said in html and '<a href="/interactive/a/">&lt;a&gt;</a>' in html
    caught_up = build_catchup([Message(id=1, type="dashboard_target", content=content)])
    assert caught_up[0]["content"].endswith(", ".join(chosen))


def test_the_thread_names_only_the_dashboard_created_and_an_engine_that_catches_up_every_target():
    named = [{"slug": slug, "title": slug.upper()} for slug in ("a", "b")]
    content = json.dumps({"dashboards": named, "created": "b"})

    html = conversation_html.dashboard_target(content)

    assert html.endswith('Tableau de bord créé : <a href="/interactive/b/" data-created>B</a>')
    caught_up = build_catchup([Message(id=1, type="dashboard_target", content=content)])
    assert caught_up[0]["content"].endswith("a, b")
