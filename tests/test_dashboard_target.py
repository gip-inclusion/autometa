"""La cible d'une demande : le tableau de bord ouvert par la personne, ou choisi par l'agent."""

import json
import runpy
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from lib.variants import add_variant
from tests.test_dashboard_context import ALICE, DASHBOARD, PAGE
from web import conversation_html, dashboard_context, dashboard_target
from web.catchup import build_catchup
from web.database import Message, store
from web.db import get_db
from web.helpers import utcnow
from web.models import Dashboard
from web.stores.turns import CLEAN, FAILED

pytestmark = pytest.mark.integration

SCRIPTS = Path(__file__).parent.parent / "skills/update_dashboard/scripts"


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


def test_a_failed_question_leaves_no_target_to_the_next_one(conversation):
    for slug in ("candidatures", "embauches"):
        beside = dashboard_context.attached(DASHBOARD._replace(slug=slug), PAGE, ALICE)
        asked = store.start_turn(conversation, "Change le titre", ALICE, dashboard=beside)
        if slug == "candidatures":
            store.close_turn(conversation, FAILED, question_id=asked.id)

    assert dashboard_target.targets(conversation) == ["embauches"]
    with pytest.raises(dashboard_target.TargetHeld):
        dashboard_target.choose(conversation, ["candidatures"])


def test_questions_that_waited_together_keep_all_their_targets(conversation):
    beside = [dashboard_context.attached(DASHBOARD._replace(slug=s), PAGE, ALICE) for s in ("embauches", "visites")]
    store.start_turn(conversation, "Change le titre", ALICE)
    for dashboard in beside:
        store.queue_message(conversation, "Et ici", ALICE, dashboard)
    store.close_turn(conversation, CLEAN)

    assert dashboard_target.targets(conversation) == ["embauches", "visites"]


def test_a_question_replayed_keeps_its_target(conversation):
    beside = dashboard_context.attached(DASHBOARD, PAGE, ALICE)
    asked = store.start_turn(conversation, "Change le titre", ALICE, dashboard=beside)
    store.close_turn(conversation, FAILED)
    store.restart_turn(conversation, asked.id, ALICE)

    assert dashboard_target.targets(conversation) == ["candidatures"]


def test_the_dashboard_meant_is_chosen_after_one_was_created_but_no_third(conversation):
    ask(conversation)
    dashboard_target.add_created(conversation, "embauches")

    dashboard_target.choose(conversation, ["candidatures"])

    assert dashboard_target.targets(conversation) == ["embauches", "candidatures"]
    line = conversation_html.dashboard_target(store.get_conversation(conversation).messages[-1].content)
    assert line.endswith('Tableau de bord choisi : <a href="/interactive/candidatures/">Candidatures</a>')
    with pytest.raises(dashboard_target.TargetHeld):
        dashboard_target.choose(conversation, ["visites"])


def test_a_dashboard_about_to_get_its_first_variant_is_marked_by_variant(conversation):
    dashboard_target.choose(conversation, ["candidatures"], by_variant=True)

    told = json.loads(store.get_conversation(conversation).messages[-1].content)
    assert told["dashboards"] == [{"slug": "candidatures", "title": "Candidatures", "by_variant": True}]


def test_a_dashboard_by_variant_is_marked_so_in_the_thread(conversation):
    ask(conversation)
    dashboard_target.add_created(conversation, "embauches", by_variant=True)
    add_variant("candidatures", "48", "Lozère")
    dashboard_target.choose(conversation, ["candidatures"])

    created, chosen = (
        conversation_html.dashboard_target(message.content)
        for message in store.get_conversation(conversation).messages[-2:]
    )

    assert '<a href="/interactive/embauches/" data-created data-by-variant>' in created
    assert '<a href="/interactive/candidatures/" data-by-variant>' in chosen


def together(*calls: Callable[[], None]) -> list[Exception]:
    """Lance ces appels au même instant, chacun dans son fil ; rend les refus."""
    barrier = threading.Barrier(len(calls))
    refused = []

    def run(call):
        barrier.wait()
        try:
            call()
        except dashboard_target.TargetHeld as error:
            refused.append(error)

    threads = [threading.Thread(target=run, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return refused


def test_two_choices_at_once_leave_one_target_and_one_refusal(conversation):
    for _ in range(20):
        ask(conversation)

        refused = together(
            lambda: dashboard_target.choose(conversation, ["embauches"]),
            lambda: dashboard_target.choose(conversation, ["visites"]),
        )

        assert len(refused) == 1
        assert len(dashboard_target.targets(conversation)) == 1


def test_two_dashboards_created_at_once_are_both_targets(conversation):
    for _ in range(20):
        ask(conversation)

        together(
            lambda: dashboard_target.add_created(conversation, "embauches"),
            lambda: dashboard_target.add_created(conversation, "visites"),
        )

        assert sorted(dashboard_target.targets(conversation)) == ["embauches", "visites"]


def run_script(name: str, *argv: str) -> None:
    """Joue un script du skill update_dashboard comme l'agent, contre la vraie base."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr("sys.argv", [name, *argv])
        runpy.run_path(str(SCRIPTS / f"{name}.py"), run_name="__main__")


def test_the_scripts_choose_a_group_then_another_target_only_with_the_option(conversation, monkeypatch, capsys):
    monkeypatch.setenv("AUTOMETA_CONVERSATION_ID", conversation)
    monkeypatch.setenv("AUTOMETA_USER_EMAIL", ALICE)
    ask(conversation, beside=True)

    run_script("target_dashboards", "--slugs", "embauches,visites")
    assert dashboard_target.targets(conversation) == ["embauches", "visites"]

    renamed = ("--slug", "candidatures", "--title", "Toutes les candidatures")
    with pytest.raises(SystemExit, match="1"):
        run_script("update_dashboard", *renamed)
    assert "la cible de cette conversation est" in capsys.readouterr().err
    assert store.get_dashboard("candidatures")["title"] == "Candidatures"

    run_script("update_dashboard", *renamed, "--replace-target")
    assert store.get_dashboard("candidatures")["title"] == "Toutes les candidatures"
    assert dashboard_target.targets(conversation) == ["candidatures"]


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
