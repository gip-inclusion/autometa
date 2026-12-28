"""Tests des tours dans la base : un seul ouvert par conversation, pris une fois, clos une fois."""

import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update

from tests.conftest import truncate_all_tables
from web import access
from web.conversation_html import thread
from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import Conversation as ConvModel
from web.models import Turn as TurnModel
from web.stores.turns import BUDGET, CLEAN, EMPTY, FAILED, LIMIT, LOST, MEMORY, REFUSED, SHUTDOWN, STOPPED, Turn

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE = "alice@example.com"
BOB = "bob@example.com"


@pytest.fixture(autouse=True)
def empty_database():
    """Les tours à prendre et les tours perdus se cherchent dans toute la base : chaque test part d'une base vide."""
    truncate_all_tables()


def asked(question: str = "q0", owner: str | None = ALICE) -> tuple[str, int]:
    """Une conversation dont un tour vient de s'ouvrir sur cette question ; rend la conversation et la question."""
    conv = store.create_conversation(user_id=owner)
    return conv.id, store.start_turn(conv.id, question).id


def ready(question: str = "q0") -> tuple[str, int]:
    """Une conversation dont le tour est prêt à jouer."""
    conv_id, question_id = asked(question)
    store.submit_turn(conv_id, question_id, question)
    return conv_id, question_id


def turns(conv_id: str) -> list:
    """Les lignes des tours d'une conversation, du plus ancien au plus récent."""
    with get_db() as session:
        return session.execute(
            select(TurnModel.__table__).where(TurnModel.conversation_id == conv_id).order_by(TurnModel.id)
        ).all()


def age(conv_id: str, seconds: int, **columns) -> None:
    """Vieillit le tour ouvert d'une conversation, ou d'autres de ses dates."""
    past = utcnow() - timedelta(seconds=seconds)
    with get_db() as session:
        session.execute(
            update(TurnModel)
            .where(TurnModel.conversation_id == conv_id)
            .values(**{column: past for column in columns or {"created_at": True}})
        )


def waits_for_a_lock() -> None:
    """Attend qu'une transaction de la base de test attende un verrou tenu par une autre."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with get_db() as session:
            if session.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
                )
            ):
                return
        time.sleep(0.02)
    raise TimeoutError("aucune transaction n'attend de verrou")


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        ("Voici la réponse.", "<p>Voici la réponse.</p>"),
        ("## Résultat\n\nTexte.", "<h2"),
        ("| a | b |\n|---|---|\n| 1 | 2 |", "<table"),
        ("---\ndate: 2026-01-05\n---\n## Résumé", '<div class="report-header">'),
    ],
    ids=["texte", "titre", "tableau", "rapport"],
)
def test_the_answer_of_a_relaunched_question_is_laid_out_apart_from_the_note_before_it(answer, shown):
    conv_id, question_id = asked()
    store.close_turn(conv_id, FAILED, note="*Une erreur.*")
    store.restart_turn(conv_id, question_id, ALICE)
    store.add_message(conv_id, "assistant", answer)
    store.close_turn(conv_id, CLEAN)

    html = "".join(block["html"] for block in thread(conv_id, store.get_thread_messages(conv_id))["blocks"])

    assert "<p><em>Une erreur.</em></p>" in html
    assert shown in html


def returned(conv_id: str) -> list[str]:
    return [e["content"] for e in store.pending_messages(conv_id) if e["status"] == "returned"]


def test_starting_a_turn_opens_it_in_the_name_of_the_owner_for_its_question():
    conv_id, question_id = asked()

    (turn,) = turns(conv_id)
    assert (turn.status, turn.user_email, turn.question_id, turn.prompt) == ("opening", ALICE, question_id, None)


def test_a_turn_started_for_an_author_runs_in_that_name():
    conv = store.create_conversation(user_id=ALICE, slack_thread=("C1", "1.0"))

    store.start_turn(conv.id, "q0", BOB)

    assert turns(conv.id)[0].user_email == BOB


def test_a_conversation_has_one_open_turn_at_a_time():
    conv_id, _ = asked()

    assert store.start_turn(conv_id, "q1") is None
    assert len(turns(conv_id)) == 1


def test_a_conversation_freed_without_closing_its_turn_opens_no_second_one():
    """L'ancien code, le temps d'un déploiement, libère une conversation sans connaître sa ligne de tour."""
    conv_id, _ = ready()
    store.update_conversation(conv_id, needs_response=False)

    assert store.start_turn(conv_id, "q1") is None
    assert len(turns(conv_id)) == 1


def test_submitting_its_prompt_makes_the_turn_ready_to_run():
    conv_id, question_id = asked()

    assert store.submit_turn(conv_id, question_id, "the prompt", {"traceparent": "t"})

    (turn,) = turns(conv_id)
    assert (turn.status, turn.prompt, turn.trace_headers) == ("pending", "the prompt", {"traceparent": "t"})


def test_a_prompt_arriving_for_a_question_whose_turn_was_stopped_never_reaches_the_next_turn():
    conv_id, stopped_question = asked("q0")
    store.close_turn(conv_id, STOPPED)
    resent = store.start_turn(conv_id, "q1").id

    assert not store.submit_turn(conv_id, stopped_question, "prompt of q0")
    assert store.submit_turn(conv_id, resent, "prompt of q1")

    assert turns(conv_id)[-1].prompt == "prompt of q1"


@pytest.mark.parametrize(("author", "runs_as"), [(None, ALICE), (BOB, BOB)], ids=["the owner", "another writer"])
def test_a_turn_is_named_when_it_opens_after_whoever_wrote_its_question(author, runs_as):
    conv = store.create_conversation(user_id=ALICE)
    store.update_conversation(conv.id, access="open")

    question = store.start_turn(conv.id, "q0", author)
    store.submit_turn(conv.id, question.id, "q0")

    assert turns(conv.id)[0].user_email == runs_as


def test_a_ready_turn_is_taken_once_with_what_the_runner_needs():
    conv_id, question_id = ready("q0")

    taken = store.take_turn("worker-1")

    assert (taken.conversation_id, taken.question_id, taken.prompt, taken.user) == (conv_id, question_id, "q0", ALICE)
    assert store.take_turn("worker-2") is None
    (turn,) = turns(conv_id)
    assert (turn.status, turn.worker) == ("running", "worker-1")


def test_a_turn_handed_back_by_a_worker_that_stops_is_taken_by_the_next_one():
    conv_id, _ = ready()
    store.hand_back(store.take_turn("stopping").id)

    (turn,) = turns(conv_id)
    assert (turn.status, turn.worker, turn.started_at, turn.heartbeat_at) == ("pending", None, None, None)
    assert store.take_turn("next").conversation_id == conv_id


def test_a_turn_stopped_before_its_worker_hands_it_back_stays_closed():
    conv_id, _ = ready()
    taken = store.take_turn("stopping")
    store.close_turn(conv_id, STOPPED)

    store.hand_back(taken.id)

    assert turns(conv_id)[0].status == "done"
    assert store.take_turn("next") is None


def test_turns_are_taken_oldest_first_and_an_unsubmitted_one_is_not_taken():
    asked("not submitted")
    first, _ = ready("q-first")
    second, _ = ready("q-second")

    assert [store.take_turn("w").conversation_id for _ in range(2)] == [first, second]
    assert store.take_turn("w") is None


def test_a_turn_of_a_conversation_the_worker_still_runs_waits():
    conv_id, _ = ready()

    assert store.take_turn("w", busy=[conv_id]) is None
    assert store.take_turn("w").conversation_id == conv_id


def test_workers_taking_at_the_same_time_never_take_the_same_turn():
    expected = {ready(f"q{i}")[0] for i in range(12)}
    taken: list[str] = []

    def take(worker: str) -> None:
        while (turn := store.take_turn(worker)) is not None:
            taken.append(turn.conversation_id)

    workers = [threading.Thread(target=take, args=(f"w{i}",)) for i in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    assert sorted(taken) == sorted(expected)


def test_a_clean_end_opens_the_turn_of_the_waiting_messages_ready_to_run_in_the_same_name():
    conv_id, _ = ready()
    running = store.take_turn("w")
    store.queue_message(conv_id, "q1")
    store.queue_message(conv_id, "q2")

    closed = store.close_turn(conv_id, CLEAN, running.id)

    conv = store.get_conversation(conv_id)
    assert [m.content for m in conv.messages] == ["q0", "q1", "q2"]
    assert (closed.turn_id, closed.next.prompt, closed.next.user) == (running.id, "q2", ALICE)
    assert closed.next.question_id == conv.messages[-1].id
    assert conv.needs_response and conv.pending_messages == []
    done, following = turns(conv_id)
    assert (done.status, done.outcome, done.prompt) == ("done", CLEAN, None)
    assert (following.id, following.status) == (closed.next.id, "pending")
    assert store.take_turn("w").id == closed.next.id


def test_in_a_conversation_without_owner_the_waiting_messages_leave_in_the_name_of_the_turn_that_ends():
    conv_id = store.create_conversation(user_id=None).id
    store.update_conversation(conv_id, access=access.OPEN)
    question_id = store.start_turn(conv_id, "q0", BOB).id
    store.submit_turn(conv_id, question_id, "q0")
    running = store.take_turn("w")
    store.queue_message(conv_id, "q1", BOB)

    closed = store.close_turn(conv_id, CLEAN, running.id)

    assert closed.next.user == BOB


def test_a_clean_end_with_nothing_waiting_frees_the_conversation():
    conv_id, _ = ready()
    running = store.take_turn("w")

    closed = store.close_turn(conv_id, CLEAN, running.id)

    assert closed.next is None
    assert not store.get_conversation(conv_id).needs_response


@pytest.mark.parametrize("outcome", [STOPPED, FAILED, LIMIT, BUDGET, SHUTDOWN, LOST])
def test_any_other_end_hands_the_waiting_messages_back_and_leaves_its_note(outcome):
    conv_id, _ = ready()
    running = store.take_turn("w")
    store.queue_message(conv_id, "q1")

    closed = store.close_turn(conv_id, outcome, running.id, note="*Interrompu.*")

    conv = store.get_conversation(conv_id)
    assert closed.next is None and not conv.needs_response
    assert returned(conv_id) == ["q1"]
    assert [(m.type, m.content) for m in conv.messages] == [("user", "q0"), ("assistant", "\n\n*Interrompu.*\n\n")]
    assert turns(conv_id)[0].outcome == outcome


def test_the_note_of_a_turn_stands_apart_from_the_code_the_answer_ended_on():
    conv_id, _ = ready()
    running = store.take_turn("w")
    store.add_message(conv_id, "assistant", "```sql\nselect 1\n```")

    store.close_turn(conv_id, STOPPED, running.id, note="*Interrompu.*")

    answer = thread(conv_id, store.get_thread_messages(conv_id))["blocks"][-1]
    assert "<p><em>Interrompu.</em></p>" in answer["html"]


@pytest.mark.parametrize(
    ("outcome", "to_retry"),
    [
        (CLEAN, False),
        (STOPPED, False),
        (LIMIT, False),
        (BUDGET, False),
        (MEMORY, False),
        (REFUSED, False),
        (EMPTY, True),
        (FAILED, True),
        (SHUTDOWN, True),
        (LOST, True),
    ],
)
def test_a_question_is_offered_again_only_when_its_turn_failed_without_being_stopped(outcome, to_retry):
    conv_id, _ = ready()
    assert not store.ended_to_retry(conv_id)

    store.close_turn(conv_id, outcome, store.take_turn("w").id)

    assert store.ended_to_retry(conv_id) is to_retry


def test_the_outcome_of_a_question_is_that_of_the_last_turn_played_for_it():
    conv_id, question_id = ready()
    assert store.outcome_of(conv_id, question_id) is None
    store.close_turn(conv_id, FAILED, store.take_turn("w").id)
    store.restart_turn(conv_id, question_id, store.get_conversation(conv_id).user_id)
    store.close_turn(conv_id, CLEAN)
    store.start_turn(conv_id, "q1")
    store.close_turn(conv_id, STOPPED)

    assert store.outcome_of(conv_id, question_id) == CLEAN


def test_a_question_asked_after_a_failed_turn_withdraws_the_offer():
    conv_id, _ = ready()
    store.close_turn(conv_id, FAILED, store.take_turn("w").id)

    store.start_turn(conv_id, "q1")

    assert not store.ended_to_retry(conv_id)


def test_a_turn_closed_by_stop_cannot_close_or_send_the_queue_of_the_turn_started_since():
    conv_id, _ = ready("q0")
    stopped = store.take_turn("w")
    store.close_turn(conv_id, STOPPED)
    resent = store.start_turn(conv_id, "q1")
    store.queue_message(conv_id, "q2")

    assert store.close_turn(conv_id, CLEAN, stopped.id) is None

    conv = store.get_conversation(conv_id)
    assert conv.needs_response
    assert [e["content"] for e in conv.pending_messages] == ["q2"]
    assert turns(conv_id)[-1].question_id == resent.id and turns(conv_id)[-1].status == "opening"


def test_a_stop_naming_a_question_closes_only_the_turn_of_that_question():
    conv_id, shown = ready("q0")
    store.take_turn("w")
    store.queue_message(conv_id, "q1")
    chained = store.close_turn(conv_id, CLEAN).next

    assert store.close_turn(conv_id, STOPPED, note="*Interrompu.*", question_id=shown) is None
    assert store.get_conversation(conv_id).needs_response
    assert store.close_turn(conv_id, STOPPED, question_id=chained.question_id).turn_id == chained.id


def test_the_next_turn_waits_until_the_worker_of_a_stopped_turn_has_let_its_engine_go():
    conv_id, _ = ready("q0")
    stopped = store.take_turn("w1")
    store.close_turn(conv_id, STOPPED)
    resent = store.start_turn(conv_id, "q1")
    store.submit_turn(conv_id, resent.id, "q1")

    assert store.take_turn("w2") is None

    store.release_turn(stopped.id)
    assert store.take_turn("w2").question_id == resent.id


def test_a_stop_landing_while_a_worker_takes_the_turn_still_holds_the_next_one(mocker):
    conv_id, _ = ready("q0")
    locked, go_on = threading.Event(), threading.Event()

    def taken(*fields, **named):
        # Why: `take_turn` rend son tour une fois la ligne verrouillée, avant de valider sa prise.
        locked.set()
        go_on.wait(10)
        return Turn(*fields, **named)

    mocker.patch("web.stores.turns.Turn", side_effect=taken)
    taking = threading.Thread(target=store.take_turn, args=("w1",))
    taking.start()
    assert locked.wait(10), "take_turn n'a pas rendu de tour"
    stopping = threading.Thread(target=store.close_turn, args=(conv_id, STOPPED))
    stopping.start()
    waits_for_a_lock()
    go_on.set()
    taking.join()
    stopping.join()
    resent = store.start_turn(conv_id, "q1")
    store.submit_turn(conv_id, resent.id, "q1")

    assert store.take_turn("w2") is None


def test_a_stopped_turn_whose_worker_went_silent_does_not_hold_the_next_one():
    conv_id, _ = ready("q0")
    store.take_turn("w1")
    store.close_turn(conv_id, STOPPED)
    age(conv_id, 31, heartbeat_at=True)
    resent = store.start_turn(conv_id, "q1")
    store.submit_turn(conv_id, resent.id, "q1")

    assert store.take_turn("w2").question_id == resent.id


def test_a_worker_still_beating_for_a_stopped_turn_keeps_holding_the_next_one():
    conv_id, _ = ready("q0")
    stopped = store.take_turn("w1")
    store.close_turn(conv_id, STOPPED)
    age(conv_id, 31, heartbeat_at=True)
    resent = store.start_turn(conv_id, "q1")
    store.submit_turn(conv_id, resent.id, "q1")

    assert store.beat([stopped.id]) == set()
    assert store.take_turn("w2") is None


def test_a_turn_the_sweep_gave_back_holds_the_next_one_once_its_worker_beats_again():
    conv_id, _ = ready("q0")
    silent = store.take_turn("w1")
    age(conv_id, 31, heartbeat_at=True)
    store.close_turn(conv_id, LOST, silent.id, "*Interrompu (redémarrage serveur).*")
    store.beat([silent.id])
    resent = store.start_turn(conv_id, "q1")
    store.submit_turn(conv_id, resent.id, "q1")

    assert store.take_turn("w2") is None


@pytest.mark.parametrize("closed_by_its_worker", [True, False])
def test_a_turn_closed_by_its_own_worker_or_never_taken_holds_nothing(closed_by_its_worker):
    conv_id, _ = ready("q0")
    if closed_by_its_worker:
        store.close_turn(conv_id, FAILED, store.take_turn("w1").id)
    else:
        store.close_turn(conv_id, STOPPED)
    resent = store.start_turn(conv_id, "q1")
    store.submit_turn(conv_id, resent.id, "q1")

    assert store.take_turn("w2").question_id == resent.id


def test_closing_an_idle_conversation_closes_nothing():
    conv = store.create_conversation(user_id=ALICE)

    assert store.close_turn(conv.id, FAILED, note="*Interrompu.*") is None
    assert store.get_conversation(conv.id).messages == []


def test_a_conversation_running_without_a_turn_row_is_still_freed():
    conv = store.create_conversation(user_id=ALICE)
    store.add_message(conv.id, "user", "q0")
    store.update_conversation(conv.id, needs_response=True)
    store.queue_message(conv.id, "q1")

    closed = store.close_turn(conv.id, LOST)

    assert closed.turn_id is None
    assert not store.get_conversation(conv.id).needs_response
    assert returned(conv.id) == ["q1"]


def test_a_clean_end_opens_the_turn_of_another_person_s_slack_mention_ready_to_run_in_their_name():
    conv = store.create_conversation(user_id=ALICE, slack_thread=("C1", "2.0"))
    store.update_conversation(conv.id, access="open")
    store.start_turn(conv.id, "q0", ALICE, from_slack=True)
    store.queue_message(conv.id, "q1", slack='{"messages": []}', author=BOB, slack_user="U2")

    opened = store.close_turn(conv.id, CLEAN).next

    assert (opened.user, opened.from_slack) == (BOB, True)
    assert store.take_turn("w").id == opened.id


def test_replaying_a_question_opens_a_turn_for_it_unless_one_runs():
    conv_id, question_id = asked()
    store.close_turn(conv_id, FAILED)

    assert store.restart_turn(conv_id, question_id, ALICE)
    assert not store.restart_turn(conv_id, question_id, ALICE)
    assert (turns(conv_id)[-1].question_id, turns(conv_id)[-1].status) == (question_id, "opening")


def test_a_heartbeat_tells_which_turns_are_still_open():
    alive_conv, _ = ready()
    alive = store.take_turn("w")
    closed_conv, _ = ready()
    closed = store.take_turn("w")
    store.close_turn(closed_conv, STOPPED)
    age(alive_conv, 100, heartbeat_at=True)

    assert store.beat([alive.id, closed.id]) == {alive.id}
    assert store.lost_turns([], 30, 60, 900) == []


def test_lost_turns_are_the_silent_the_never_submitted_and_the_untracked_ones():
    silent, _ = ready()
    silent_turn = store.take_turn("w")
    age(silent, 31, heartbeat_at=True)
    unsubmitted, _ = asked()
    age(unsubmitted, 61, created_at=True)
    fresh_running, _ = ready()
    store.take_turn("w")
    asked("fresh opening")
    ready("pending turns are not lost, they wait for a worker")
    untracked = store.create_conversation(user_id=ALICE)
    store.update_conversation(untracked.id, needs_response=True)
    with get_db() as session:
        session.execute(
            update(ConvModel).where(ConvModel.id == untracked.id).values(updated_at=utcnow() - timedelta(days=1))
        )

    lost = store.lost_turns([], 30, 60, 900)

    assert sorted(lost, key=str) == sorted(
        [
            (silent, silent_turn.id, "running"),
            (unsubmitted, turns(unsubmitted)[0].id, "opening"),
            (untracked.id, None, None),
        ],
        key=str,
    )
    assert (silent, silent_turn.id, "running") not in store.lost_turns([silent_turn.id], 30, 60, 900)


def test_a_conversation_whose_turn_runs_is_not_untracked_however_long_it_has_written_nothing():
    conv_id, _ = ready()
    store.take_turn("w")
    with get_db() as session:
        session.execute(
            update(ConvModel).where(ConvModel.id == conv_id).values(updated_at=utcnow() - timedelta(days=1))
        )

    assert store.lost_turns([], 30, 60, 30) == []


def test_deleting_a_conversation_deletes_its_turns():
    conv_id, _ = ready()

    store.delete_conversation(conv_id)

    assert turns(conv_id) == []
