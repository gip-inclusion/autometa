"""La file entre personnes quand les gestes se croisent : Arrêter, auteur écarté, deux envois à la fois, vraie base."""

import threading

import pytest
from sqlalchemy import select

from tests.conftest import truncate_all_tables
from web import access, sharing
from web.database import store
from web.db import get_db
from web.models import Turn as TurnModel
from web.stores.turns import CLEAN, FAILED, LOST, REFUSED, STOPPED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE = "alice@example.com"
BOB = "bob@example.com"
CAROL = "carol@example.com"


@pytest.fixture(autouse=True)
def empty_database():
    """Un tour se prend dans toute la base : chaque test part d'une base vide."""
    truncate_all_tables()


def running_conversation() -> str:
    """Une conversation ouverte d'Alice dont le tour, prêt à jouer, est le sien."""
    conv = store.create_conversation(user_id=ALICE)
    store.update_conversation(conv.id, access=access.OPEN)
    store.submit_turn(conv.id, store.start_turn(conv.id, "q0", ALICE).id, "q0")
    return conv.id


def turns(conv_id: str) -> list:
    with get_db() as session:
        columns = (TurnModel.id, TurnModel.user_email, TurnModel.status, TurnModel.outcome, TurnModel.question_id)
        return session.execute(
            select(*columns).where(TurnModel.conversation_id == conv_id).order_by(TurnModel.id)
        ).all()


def entries(conv_id: str) -> list[tuple]:
    return [(e.get("author"), e["content"], e["status"]) for e in store.pending_messages(conv_id)]


def questions(conv_id: str) -> list[str]:
    return [m.content for m in store.get_conversation(conv_id).messages if m.type == "user"]


def exclude(conv_id: str, *people: str) -> None:
    """Retire le droit d'écrire à ces personnes : la conversation n'est plus ouverte, et elles n'en sont plus membres."""
    store.update_conversation(conv_id, access=access.SHARED)
    for person in people:
        sharing.remove_member(conv_id, ALICE, person)


def test_a_stop_meant_for_a_turn_that_has_just_ended_leaves_the_next_person_s_turn_alone():
    conv_id = running_conversation()
    store.queue_message(conv_id, "de Carol", CAROL)
    first = turns(conv_id)[0]
    store.close_turn(conv_id, CLEAN, first.id)

    stopped = store.close_turn(conv_id, STOPPED, note="*Interrompu.*", question_id=first.question_id)

    assert stopped is None
    assert [(t.user_email, t.status) for t in turns(conv_id)] == [(ALICE, "done"), (CAROL, "pending")]
    assert store.get_conversation(conv_id).messages[-1].content == "de Carol"


def test_a_stop_that_names_the_open_turn_stops_it_and_hands_back_what_waited():
    conv_id = running_conversation()
    store.queue_message(conv_id, "de Carol", CAROL)
    first = turns(conv_id)[0]

    stopped = store.close_turn(conv_id, STOPPED, note="*Interrompu.*", question_id=first.question_id)

    assert stopped.turn_id == first.id
    assert entries(conv_id) == [(CAROL, "de Carol", "returned")]
    assert not store.get_conversation(conv_id).needs_response


def test_a_turn_taken_for_someone_who_can_no_longer_write_is_marked_refused_not_to_be_played():
    conv_id = running_conversation()
    store.queue_message(conv_id, "de Bob", BOB)
    following = store.close_turn(conv_id, CLEAN).next
    exclude(conv_id, BOB)

    taken = store.take_turn("w1")

    assert (taken.id, taken.user, taken.refused) == (following.id, BOB, True)


def test_a_turn_taken_for_someone_who_can_write_is_played():
    conv_id = running_conversation()

    assert store.take_turn("w1").refused is False
    assert turns(conv_id)[0].status == "running"


def test_a_refused_turn_closes_with_its_note_and_the_queue_goes_on_past_it():
    conv_id = running_conversation()
    store.queue_message(conv_id, "de Bob", BOB)
    store.queue_message(conv_id, "d'Alice", ALICE)
    store.close_turn(conv_id, CLEAN)
    exclude(conv_id, BOB)
    refused = store.take_turn("w1")

    closed = store.close_turn(conv_id, REFUSED, refused.id, "*Non envoyé.*")

    assert (closed.next.user, closed.next.prompt) == (ALICE, "d'Alice")
    said = [m.content for m in store.get_conversation(conv_id).messages if m.type in ("user", "assistant")]
    assert said[-3:] == ["de Bob", "\n\n*Non envoyé.*\n\n", "d'Alice"]
    assert [(t.user_email, t.outcome) for t in turns(conv_id)] == [(ALICE, "clean"), (BOB, "refused"), (ALICE, None)]


@pytest.mark.parametrize("outcome", [STOPPED, LOST, FAILED])
def test_a_mention_handed_back_after_a_turn_from_the_page_still_has_a_follower_to_say_so(outcome):
    conv_id, _ = store.slack_thread_conversation("C0BACK", "1234567890.000200", ALICE)
    store.submit_turn(conv_id, store.start_turn(conv_id, "depuis la page", ALICE).id, "depuis la page")
    store.queue_message(conv_id, "mention", slack='{"messages": []}', author=ALICE, slack_user="U1")

    store.close_turn(conv_id, outcome, note="*Interrompu.*")

    assert entries(conv_id) == [(ALICE, "mention", "returned")]
    assert conv_id in store.slack_live_conversations()


def test_a_mention_of_someone_who_can_no_longer_write_is_handed_back_at_a_clean_end_not_left_waiting():
    conv_id, _ = store.slack_thread_conversation("C0AWAY", "1234567890.000300", ALICE)
    store.submit_turn(conv_id, store.start_turn(conv_id, "q0", ALICE, from_slack=True).id, "q0")
    store.queue_message(conv_id, "de Bob", slack='{"messages": []}', author=BOB, slack_user="U2")
    exclude(conv_id, BOB)

    assert store.close_turn(conv_id, CLEAN).next is None

    assert entries(conv_id) == [(BOB, "de Bob", "returned")]
    assert [e["content"] for e in store.turned_away(conv_id)] == ["de Bob"]
    assert not store.get_conversation(conv_id).needs_response


def send(conv_id: str, content: str, author: str) -> str:
    """Ce que fait la route d'envoi : mettre en attente si un tour tourne, sinon en ouvrir un."""
    for _ in range(2):
        if store.queue_message(conv_id, content, author) is not None:
            return "queued"
        if store.start_turn(conv_id, content, author) is not None:
            return "started"
    return "refused"


@pytest.mark.parametrize("round_", range(10))
def test_a_clean_end_and_two_sends_at_once_open_one_turn_and_lose_nothing(round_):
    conv_id = running_conversation()
    store.queue_message(conv_id, "de Bob, en attente", BOB)
    barrier, taken = threading.Barrier(3), {}

    def act(name, gesture):
        barrier.wait()
        taken[name] = gesture()

    threads = [
        threading.Thread(target=act, args=("close", lambda: store.close_turn(conv_id, CLEAN))),
        threading.Thread(target=act, args=("carol", lambda: send(conv_id, "de Carol", CAROL))),
        threading.Thread(target=act, args=("alice", lambda: send(conv_id, "d'Alice", ALICE))),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    rows = turns(conv_id)
    assert [t.status for t in rows].count("done") == 1 and len(rows) == 2
    assert rows[1].user_email == BOB
    assert (taken["carol"], taken["alice"]) == ("queued", "queued")
    assert questions(conv_id) == ["q0", "de Bob, en attente"]
    assert sorted(e[1] for e in entries(conv_id)) == ["d'Alice", "de Carol"]


@pytest.mark.parametrize("round_", range(10))
def test_a_clean_end_of_an_empty_queue_and_two_sends_at_once_leave_one_turn_at_most_and_nobody_in_limbo(round_):
    conv_id = running_conversation()
    barrier, taken = threading.Barrier(3), {}

    def act(name, gesture):
        barrier.wait()
        taken[name] = gesture()

    threads = [
        threading.Thread(target=act, args=("close", lambda: store.close_turn(conv_id, CLEAN))),
        threading.Thread(target=act, args=("bob", lambda: send(conv_id, "de Bob", BOB))),
        threading.Thread(target=act, args=("carol", lambda: send(conv_id, "de Carol", CAROL))),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    opened = [t for t in turns(conv_id) if t.status != "done"]
    waiting = [e[1] for e in entries(conv_id) if e[2] == "waiting"]
    assert "refused" not in (taken["bob"], taken["carol"])
    assert len(opened) == 1 and store.get_conversation(conv_id).needs_response
    assert sorted([*questions(conv_id)[1:], *waiting]) == ["de Bob", "de Carol"]
    assert len(questions(conv_id)) == 2
