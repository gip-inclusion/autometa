"""La carte Garder / Ignorer : ce que l'agent propose de retenir, et qui en décide."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import update

from tests.identity import signed_in
from tests.memory_desk import ADMIN, ALICE, BOB, ROLE, Desk, held, in_days, proposals, put, today
from web import access, conversation_html, memories
from web.database import store
from web.db import get_db
from web.models import Memory, MemoryProposal
from web.stores.turns import CLEAN

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("app")]


@pytest.fixture
def desk(mocker, capsys):
    return Desk(mocker, capsys)


def proposed(desk, *command) -> int:
    code, said = desk.runs(*command)
    assert code == 0, said
    return json.loads(said)["proposal"]


def proposes(desk, text: str = ROLE, *more) -> int:
    return proposed(desk, "propose-add", "--section", "who", "--text", text, *more)


def click(client, proposal: int, decision: str = "keep", who: str = ALICE):
    return client.post(f"/api/memories/proposals/{proposal}/{decision}", **signed_in(who))


def card(conv: str, reader: str = ALICE) -> str:
    """Le HTML de la carte telle que cette personne la voit en ouvrant la conversation."""
    shown = [
        b["html"] for b in conversation_html.output(conv, False, reader)["blocks"] if b["kind"] == "memory_proposal"
    ]
    return shown[-1]


def text_of(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_dod_5_a_proposed_addition_shows_a_card_and_saves_nothing_before_keep(desk, client):
    conv = desk.says("retiens que je suis chargée de mission data")
    proposal = proposes(desk, ROLE, "--expires", in_days(30))

    shown = card(conv)
    assert "Garder" in shown and "Ignorer" in shown
    assert ROLE in shown and "Qui je suis" in shown and f"{today() + timedelta(days=30):%d/%m/%Y}" in shown
    assert held() == []

    answer = click(client, proposal)
    assert answer.status_code == 200 and "Gardé en mémoire" in answer.text
    assert held() == [ROLE]


def test_dod_5_a_replacement_and_a_removal_name_the_memory_they_change(desk, client):
    memory_id = put(ROLE)
    conv = desk.says("oublie mon ancien rôle, je suis responsable data")
    change = proposed(desk, "propose-edit", memory_id, "--text", "Responsable data")
    assert text_of(card(conv)).count(ROLE) == 1 and "Responsable data" in card(conv)
    click(client, change)
    assert held() == ["Responsable data"]

    desk.says("oublie mon rôle", conv=conv)
    removal = proposed(desk, "propose-remove", memory_id)
    assert "Responsable data" in card(conv) and held() == ["Responsable data"]
    answer = click(client, removal).text
    assert held() == []
    assert "Retiré de la mémoire" in answer and "Gardé" not in answer


def test_dod_5_ignoring_saves_nothing(desk, client):
    conv = desk.says("retiens")
    assert "Ignoré" in click(client, proposes(desk), "ignore").text
    assert held() == [] and "Ignoré" in card(conv) and "<button" not in card(conv)


def test_dod_5_an_answer_carries_one_card_at_most_and_the_next_may_carry_another(desk):
    conv = desk.says("retiens ceci et cela")
    proposes(desk, "Ceci")
    code, said = desk.runs("propose-add", "--section", "who", "--text", "Cela")
    assert code == 1 and "une carte" in said

    desk.says("et cela ?", conv=conv)
    proposes(desk, "Cela")
    assert [text for _, _, text, _ in proposals()] == ["Ceci", "Cela"]


def test_dod_5_two_proposals_at_once_make_one_card(desk):
    desk.says("retiens")

    def propose(text: str) -> bool:
        try:
            memories.change(desk.conv, ALICE, memories.Change("add", section="who", text=text), direct=False)
        except memories.Refused:
            return False
        return True

    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(propose, ("un", "deux", "trois"))).count(True) == 1
    assert len(proposals()) == 1


def test_dod_5_the_card_comes_to_the_page_while_the_answer_is_being_written(desk):
    conv = desk.says("retiens")
    live = conversation_html.Live(conv, 0, ALICE)
    live.look(True)

    proposes(desk)

    shown = live.look(True)["blocks"]
    assert [b["kind"] for b in shown] == ["memory_proposal"] and "Garder" in shown[0]["html"]


def test_dod_6_only_the_person_concerned_sees_the_buttons_and_what_is_said_of_them(desk):
    conv = desk.says("retiens")
    proposes(desk)

    assert "<button" in card(conv)
    for reader in (BOB, None):
        assert "<button" not in card(conv, reader) and ROLE not in card(conv, reader)
        assert "En attente" in card(conv, reader)


@pytest.mark.parametrize("who", [BOB, ADMIN])
@pytest.mark.parametrize("decision", ["keep", "ignore"])
def test_dod_6_a_click_from_someone_else_is_refused_and_changes_no_memory(desk, client, mocker, who, decision):
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])
    conv = desk.says("retiens")
    store.update_conversation(conv, access=access.OPEN)
    proposal = proposes(desk)

    assert click(client, proposal, decision, who).status_code == 403

    assert held() == held(who) == []
    assert proposals()[0][-1] == "pending"


def test_dod_6_a_card_applies_once_even_clicked_twice_at_once(desk, client):
    conv = desk.says("retiens")
    proposal = proposes(desk)

    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(lambda _: memories.decide(proposal, ALICE, keep=True), range(3)))

    assert answers == [conv] * 3
    assert held() == [ROLE]
    assert "Gardé en mémoire" in click(client, proposal, "ignore").text
    assert held() == [ROLE]


def test_dod_6_an_unknown_card_or_decision_is_not_found(client):
    assert click(client, 999999).status_code == 404
    assert click(client, 999999, "burn").status_code == 422


def test_dod_12_with_an_empty_memory_asking_to_remember_still_gives_a_card(desk):
    desk.says("retiens que je suis data")
    proposes(desk)
    assert len(proposals()) == 1


@pytest.mark.parametrize("command", ["propose-edit", "propose-remove"])
@pytest.mark.parametrize("since", ["removed", "changed"])
def test_dod_16_a_card_whose_memory_was_removed_or_changed_since_is_impossible(desk, client, command, since):
    memory_id = put(ROLE)
    conv = desk.says("corrige")
    proposal = proposed(desk, command, memory_id, *(("--text", "Autre") if command == "propose-edit" else ()))
    desk.says("/my_memory", conv=store.create_conversation(user_id=ALICE).id)
    desk.runs(*(("remove", memory_id) if since == "removed" else ("edit", memory_id, "--text", "Entre-temps")))
    before = held()

    answer = click(client, proposal).text

    assert "Impossible" in answer and ("modifié" if since == "changed" else "introuvable") in answer
    assert held() == before
    assert "Impossible" in card(conv) and "<button" not in card(conv)


def test_dod_16_a_card_that_would_go_over_the_ceiling_at_the_click_is_impossible(desk, client):
    desk.says("retiens")
    proposal = proposes(desk)
    for n in range(14):
        put(f"{n:02d}".ljust(285, "x"))

    answer = click(client, proposal).text

    assert "Impossible" in answer and "/ 4 000" in answer
    assert len(held()) == 14


def test_dod_16_a_card_whose_term_has_passed_or_whose_text_was_saved_since_is_impossible(desk, client):
    desk.says("retiens")
    late = proposes(desk, "Campagne", "--expires", in_days(1))
    with get_db() as session:
        session.execute(update(MemoryProposal).values(expires_at=today() - timedelta(days=1)))
    assert "Impossible" in click(client, late).text

    desk.says("retiens")
    twice = proposes(desk)
    put(ROLE)
    assert "Impossible" in click(client, twice).text
    assert held() == [ROLE]


def test_dod_17_deleting_the_conversation_keeps_what_was_kept(desk, client):
    conv = desk.says("retiens")
    click(client, proposes(desk))

    assert store.delete_conversation(conv)

    assert held() == [ROLE] and proposals() == []


@pytest.mark.parametrize("copied_by", [ALICE, BOB])
def test_dod_17_a_copy_shows_the_state_of_the_cards_without_buttons_then_opens_without_the_original(
    desk, client, copied_by
):
    conv = desk.says("retiens")
    proposal = proposes(desk)
    store.close_turn(conv, CLEAN)
    copy = store.fork_conversation(conv, copied_by).id

    assert "En attente" in card(copy, copied_by) and "<button" not in card(copy, copied_by)
    click(client, proposal)
    assert "Gardé en mémoire" in card(copy, copied_by)

    store.delete_conversation(conv)
    assert "retirée" in card(copy, copied_by)
    page = client.get(f"/c/{copy}", **signed_in(copied_by))
    assert page.status_code == 200 and "retirée" in page.text


def test_the_text_of_a_card_is_shown_as_text(desk):
    conv = desk.says("retiens")
    proposes(desk, "<img src=x onerror=alert(1)>")
    assert "<img" not in card(conv)


def test_a_question_followed_by_a_card_alone_is_still_unanswered(desk):
    conv = desk.says("retiens")
    proposes(desk)
    assert store.get_last_message_role(conv) == "user"


def test_a_kept_card_leaves_the_date_of_the_change_on_the_memory(desk, client):
    memory_id = put(ROLE)
    desk.says("corrige")
    with get_db() as session:
        before = session.get(Memory, memory_id).updated_at
    click(client, proposed(desk, "propose-edit", memory_id, "--text", "Autre"))
    with get_db() as session:
        assert session.get(Memory, memory_id).updated_at > before
