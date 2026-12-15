"""Tests de la file des messages en attente dans web/stores/conversations.py."""

import json
import threading
import uuid
from datetime import datetime

import pytest
from sqlalchemy import select

from web import access, sharing
from web.database import page_entries, store
from web.db import get_db
from web.models import Message
from web.stores.conversations import MEMBER_LINES
from web.stores.turns import CLEAN, FAILED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE = "alice@example.com"
BOB = "bob@example.com"
CAROL = "carol@example.com"


def make_conversation(running: bool = True, level: str = access.SHARED):
    conv = store.create_conversation(user_id=ALICE)
    store.add_message(conv.id, "user", "q0")
    store.update_conversation(conv.id, needs_response=running, access=level)
    return conv


def contents(conv_id: str, status: str) -> list[str]:
    return [e["content"] for e in store.pending_messages(conv_id) if e["status"] == status]


def test_queue_message_adds_to_a_running_conversation_in_order():
    conv = make_conversation()

    store.queue_message(conv.id, "q1")
    waiting = store.queue_message(conv.id, "q2")

    assert [e["content"] for e in waiting] == ["q1", "q2"]
    assert contents(conv.id, "waiting") == ["q1", "q2"]


@pytest.mark.parametrize("from_slack", [False, True], ids=["fin du tour", "tour suivant"])
def test_a_message_sent_from_the_queue_keeps_when_it_was_written_a_direct_one_has_none(from_slack):
    conv = make_conversation(level=access.OPEN)
    mention = {"slack": thread("a"), "author": BOB, "slack_user": "U2"} if from_slack else {}
    store.queue_message(conv.id, "q1", **mention)
    queued_at = store.pending_messages(conv.id)[0]["created_at"]
    store.close_turn(conv.id, CLEAN)
    if from_slack:
        store.next_turn(conv.id)

    with get_db() as session:
        kept = session.execute(
            select(Message.content, Message.queued_at).where(Message.conversation_id == conv.id).order_by(Message.id)
        ).all()
    assert [(c, at) for c, at in kept if c in ("q0", "q1")] == [("q0", None), ("q1", datetime.fromisoformat(queued_at))]


def test_queue_message_on_an_idle_conversation_stores_nothing():
    conv = make_conversation(running=False)

    assert store.queue_message(conv.id, "q1") is None
    assert store.pending_messages(conv.id) == []


def test_a_flushing_end_of_turn_sends_the_waiting_messages_and_keeps_the_turn_running():
    conv = make_conversation()
    store.queue_message(conv.id, "q1")
    store.queue_message(conv.id, "q2")

    following = store.close_turn(conv.id, CLEAN).next

    reloaded = store.get_conversation(conv.id)
    assert following.prompt == "q2"
    assert [(m.type, m.content) for m in reloaded.messages] == [("user", "q0"), ("user", "q1"), ("user", "q2")]
    assert following.question_id == reloaded.messages[-1].id
    assert reloaded.needs_response
    assert reloaded.pending_messages == []


@pytest.mark.parametrize(
    ("outcome", "returned"), [(CLEAN, []), (FAILED, ["q1"])], ids=["fin propre, file vide", "autre fin"]
)
def test_an_end_of_turn_that_sends_nothing_frees_the_conversation(outcome, returned):
    conv = make_conversation()
    if returned:
        store.queue_message(conv.id, "q1")

    assert store.close_turn(conv.id, outcome).next is None

    assert not store.get_conversation(conv.id).needs_response
    assert contents(conv.id, "returned") == returned


def test_returned_messages_stay_through_later_turns_until_acknowledged():
    conv = make_conversation()
    store.queue_message(conv.id, "q1")
    store.close_turn(conv.id, FAILED)
    store.update_conversation(conv.id, needs_response=True)
    store.queue_message(conv.id, "q2")

    store.close_turn(conv.id, CLEAN)

    assert contents(conv.id, "returned") == ["q1"]


@pytest.mark.parametrize("returned", [False, True], ids=["en attente", "rendu"])
def test_take_queued_hands_the_text_back_once(returned):
    conv = make_conversation()
    entry_id = store.queue_message(conv.id, "q1")[0]["id"]
    if returned:
        store.close_turn(conv.id, FAILED)

    assert store.take_queued(conv.id, entry_id, BOB) is None
    assert store.take_queued(conv.id, entry_id, ALICE) == "q1"
    assert store.take_queued(conv.id, entry_id, ALICE) is None
    assert store.pending_messages(conv.id) == []


def test_ack_returned_forgets_only_the_acknowledged_returned_messages():
    conv = make_conversation()
    store.queue_message(conv.id, "q1")
    store.queue_message(conv.id, "q2")
    store.close_turn(conv.id, FAILED)
    first, second = (e["id"] for e in store.pending_messages(conv.id))
    store.update_conversation(conv.id, needs_response=True)
    waiting = store.queue_message(conv.id, "q3")[0]["id"]

    assert store.ack_returned(conv.id, [first, waiting], BOB) == []
    taken = store.ack_returned(conv.id, [first, waiting], ALICE)

    assert [e["content"] for e in taken] == ["q1"]
    assert [e["id"] for e in store.pending_messages(conv.id)] == [second, waiting]


def test_returned_messages_go_to_one_acknowledgement_when_two_race():
    for _ in range(20):
        conv = make_conversation()
        store.queue_message(conv.id, "q1")
        store.close_turn(conv.id, FAILED)
        ids = [e["id"] for e in store.pending_messages(conv.id)]
        barrier = threading.Barrier(2)
        taken = []

        def ack(conv_id=conv.id, ids=ids, barrier=barrier, taken=taken):
            barrier.wait()
            taken.append(store.ack_returned(conv_id, ids, ALICE))

        threads = [threading.Thread(target=ack) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert sorted(len(t) for t in taken) == [0, 1]


@pytest.mark.parametrize("outcome", [FAILED, CLEAN], ids=["file rendue", "file envoyée"])
def test_a_message_queued_as_the_turn_ends_never_waits_on_an_idle_conversation(outcome):
    for _ in range(20):
        conv = make_conversation()
        barrier = threading.Barrier(2)

        def queue(conv_id=conv.id):
            barrier.wait()
            store.queue_message(conv_id, "q1")

        def end(conv_id=conv.id):
            barrier.wait()
            store.close_turn(conv_id, outcome)

        threads = [threading.Thread(target=queue), threading.Thread(target=end)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        reloaded = store.get_conversation(conv.id)
        assert reloaded.needs_response or not contents(conv.id, "waiting")


def test_a_fork_leaves_the_queue_behind():
    conv = make_conversation()
    store.queue_message(conv.id, "q1")

    fork = store.fork_conversation(conv.id, "bob@example.com")

    assert [e["content"] for e in store.get_conversation(conv.id).pending_messages] == ["q1"]
    assert fork.pending_messages == []


def kinds(conv_id: str) -> list[tuple[str, str]]:
    return [(m.type, m.content) for m in store.get_conversation(conv_id).messages]


def thread(*texts: str, through: str = "1700000000.0", note: str = "") -> str:
    messages = [{"author": "Louis", "at": "22/11 14:05", "text": text} for text in texts]
    return json.dumps({"messages": messages, "note": note, "left_out": "", "through": through}, ensure_ascii=False)


def test_queued_slack_mentions_leave_with_their_threads_as_one_message_and_the_agent_reads_thread_and_request():
    conv = make_conversation()
    store.queue_message(conv.id, "q1", slack=thread("a", through="1.0"), author=ALICE)
    store.queue_message(conv.id, "q2", slack=thread("b", "c", through="2.0", note="Canal privé."), author=ALICE)

    asked = store.close_turn(conv.id, CLEAN).next.prompt

    assert asked.startswith("Contexte :") and "\nq2\n" in asked
    assert [line for line in asked.split("\n") if line.startswith("> ")] == [
        "> Louis, 22/11 14:05 : a",
        "> Louis, 22/11 14:05 : b",
        "> Louis, 22/11 14:05 : c",
    ]
    stored = kinds(conv.id)[1:]
    assert [kind for kind, _ in stored] == ["user", "user", "slack_context"]
    assert stored[0] == ("user", "q1")
    assert stored[1] == ("user", "q2")
    kept = json.loads(stored[2][1])
    assert [m["text"] for m in kept["messages"]] == ["a", "b", "c"]
    assert (kept["through"], kept["note"]) == ("2.0", "Canal privé.")
    assert store.pending_messages(conv.id) == []


def test_a_mention_and_a_page_message_of_the_same_person_leave_together_and_the_agent_reads_the_thread():
    conv = make_conversation()
    store.queue_message(conv.id, "q1", slack=thread("a"), author=ALICE)
    store.queue_message(conv.id, "q2")

    asked = store.close_turn(conv.id, CLEAN).next.prompt

    assert [text for kind, text in kinds(conv.id) if kind == "user"] == ["q0", "q1", "q2"]
    assert asked.startswith("Contexte :") and asked.split("\n")[-2] == "q2"
    assert json.loads(kinds(conv.id)[-1][1])["messages"][0]["text"] == "a"


def test_a_mention_of_someone_else_at_the_head_leaves_in_their_name_and_the_site_message_behind_keeps_its_place():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "de Bob", slack=thread("a"), author=BOB, slack_user="U2")
    store.queue_message(conv.id, "d'Alice")

    following = store.close_turn(conv.id, CLEAN).next

    assert (following.user, following.from_slack) == (BOB, True)
    read = store.get_conversation(conv.id)
    assert (read.needs_response, read.turn_user) == (True, BOB)
    assert [e["content"] for e in store.pending_messages(conv.id) if e["status"] == "waiting"] == ["d'Alice"]


def test_the_others_are_told_only_of_people_whose_waiting_messages_will_leave():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "de Bob", BOB)
    store.queue_message(conv.id, "de Carol", CAROL)
    store.update_conversation(conv.id, access=access.SHARED)
    sharing.remove_member(conv.id, ALICE, BOB)

    assert store.others_waiting(conv.id, ALICE) == [{"name": "carol", "count": 1}]


def test_a_mention_arriving_while_nothing_runs_never_waits_and_one_that_could_not_leave_was_handed_back():
    conv_id, _ = store.slack_thread_conversation("C0IDLE", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.start_turn(conv_id, "q0", ALICE, from_slack=True)
    store.queue_message(conv_id, "de Bob", slack=thread("a"), author=BOB, slack_user="U2")
    store.update_conversation(conv_id, access=access.SHARED)
    sharing.remove_member(conv_id, ALICE, BOB)
    store.close_turn(conv_id, CLEAN)

    assert (contents(conv_id, "waiting"), contents(conv_id, "returned")) == ([], ["de Bob"])
    assert store.queue_message(conv_id, "d'Alice", slack=thread("b"), author=ALICE) is None
    assert store.start_turn(conv_id, "d'Alice", ALICE, from_slack=True) is not None


def test_waiting_requests_get_their_turn_in_the_order_they_came_each_under_its_author_s_identity():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "Bob 1", slack=thread("a", through="1.0"), author=BOB, slack_user="U2")
    store.queue_message(conv.id, "d'Alice")
    store.queue_message(conv.id, "Bob 2", slack=thread("b", through="2.0"), author="Bob@Example.com", slack_user="U2")

    turn = store.close_turn(conv.id, CLEAN).next

    assert (turn.user, turn.from_slack) == (BOB, True)
    assert turn.prompt.startswith("Contexte :") and turn.prompt.split("\n")[-2] == "Bob 1"
    assert [kind for kind, _ in kinds(conv.id)][-2:] == ["user", "slack_context"]
    assert turn.question_id == store.last_user_message_id(conv.id)
    read = store.get_conversation(conv.id)
    assert (read.needs_response, read.turn_user) == (True, BOB)

    following = store.close_turn(conv.id, CLEAN).next
    assert (following.prompt, following.user, kinds(conv.id)[-1]) == ("d'Alice", ALICE, ("user", "d'Alice"))
    assert store.get_conversation(conv.id).turn_user is None
    last = store.close_turn(conv.id, CLEAN).next
    assert (last.prompt.split("\n")[-2], last.user) == ("Bob 2", BOB)
    assert store.get_conversation(conv.id).turn_user == "Bob@Example.com"


def test_a_turn_runs_under_the_name_it_was_started_with_and_the_owner_by_default():
    conv = make_conversation(running=False, level=access.OPEN)

    store.start_turn(conv.id, "de Bob", BOB)
    store.queue_message(conv.id, "encore Bob", slack=thread("a"), author=BOB)

    assert store.get_conversation(conv.id).turn_user == BOB
    following = store.close_turn(conv.id, CLEAN).next
    assert (following.prompt.split("\n")[-2], following.user) == ("encore Bob", BOB)
    assert [text for kind, text in kinds(conv.id) if kind == "user"][-2:] == ["de Bob", "encore Bob"]
    store.close_turn(conv.id, FAILED)
    store.start_turn(conv.id, "d'Alice")
    assert store.get_conversation(conv.id).turn_user is None


def test_once_locked_and_removed_the_mentions_of_others_leave_the_queue_and_the_owners_stay():
    conv_id, _ = store.slack_thread_conversation("C0LOCK", f"{uuid.uuid4().int % 10**10}.000100", "Alice@example.com")
    store.start_turn(conv_id, "q0", ALICE, from_slack=True)
    store.queue_message(conv_id, "de Bob", slack=thread("a"), author=BOB, slack_user="U2")
    store.queue_message(conv_id, "d'Alice par Slack", slack=thread("b"), author=ALICE, slack_user="U1")
    assert store.turned_away(conv_id) == []

    store.queue_message(conv_id, "d'Alice sur le site")
    sharing.remove_member(conv_id, ALICE, BOB)
    away = store.turned_away(conv_id)

    assert [(e["content"], e["slack_user"]) for e in away] == [("de Bob", "U2")]
    assert [e["content"] for e in store.pending_messages(conv_id)] == ["d'Alice par Slack", "d'Alice sur le site"]
    assert store.turned_away(conv_id) == []


def test_conversations_from_slack_with_requests_waiting_are_found_after_a_restart():
    conv_id, _ = store.slack_thread_conversation("C0LIVE", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    page = make_conversation()
    store.queue_message(page.id, "du site")
    assert conv_id not in store.slack_live_conversations()

    store.start_turn(conv_id, "q0", ALICE, from_slack=True)
    store.queue_message(conv_id, "de Bob", slack=thread("a"), author=BOB)

    live = store.slack_live_conversations()
    assert conv_id in live and page.id not in live


def test_a_queued_mention_without_thread_still_keeps_how_far_the_thread_was_read():
    conv = make_conversation()
    store.queue_message(conv.id, "q1", slack=thread(through="5.0"), author=ALICE)

    assert store.close_turn(conv.id, CLEAN).next.prompt == "q1"

    assert kinds(conv.id)[1] == ("user", "q1")
    assert json.loads(store.slack_contexts(conv.id)[0])["through"] == "5.0"


def test_the_page_neither_sees_takes_nor_gets_back_a_mention_waiting_from_slack():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "de la page")
    store.queue_message(conv.id, "de Slack", slack=thread("a"), author=BOB, slack_user="U2")
    mention = next(e["id"] for e in store.pending_messages(conv.id) if e.get("slack"))

    waiting = page_entries(store.pending_messages(conv.id), "waiting", ALICE, ALICE)
    assert [e["content"] for e in waiting] == ["de la page"]
    assert page_entries(store.pending_messages(conv.id), "waiting", BOB, ALICE) == []
    assert page_entries(store.pending_messages(conv.id), "waiting", None, None) == []
    assert store.take_queued(conv.id, mention, BOB) is None
    store.close_turn(conv.id, FAILED)

    pending = store.pending_messages(conv.id)
    assert [e["content"] for e in page_entries(pending, "returned", ALICE, ALICE)] == ["de la page"]
    assert store.ack_returned(conv.id, [e["id"] for e in pending], BOB) == []
    assert [e["content"] for e in store.ack_returned(conv.id, [e["id"] for e in pending], ALICE)] == ["de la page"]
    assert [e["content"] for e in store.pending_messages(conv.id)] == ["de Slack"]
    assert store.take_queued(conv.id, mention) == "de Slack"
    assert store.pending_messages(conv.id) == []


def test_a_conversation_opened_from_slack_keeps_its_thread_and_is_found_by_it():
    conv_id, created = store.slack_thread_conversation("C0QUEUE", "1700000000.000100", ALICE)
    store.update_conversation(conv_id, slack_message_ts="1700000001.000200")

    read = store.get_conversation(conv_id)

    assert created is True
    assert (read.origin, read.slack_channel, read.slack_thread_ts) == ("slack", "C0QUEUE", "1700000000.000100")
    assert store.slack_conversation("C0QUEUE", "1700000000.000100") == conv_id
    assert store.slack_conversation("C0QUEUE", "1700000000.999999") is None
    assert conv_id in store.slack_live_conversations()
    assert store.get_conversation(make_conversation().id).origin == "web"


def test_a_slack_thread_never_has_two_conversations_even_asked_for_at_once():
    thread_ts = f"{uuid.uuid4().int % 10**10}.000100"
    barrier, found = threading.Barrier(4), []

    def ask():
        barrier.wait()
        found.append(store.slack_thread_conversation("C0RACE", thread_ts, ALICE))

    threads = [threading.Thread(target=ask) for _ in range(4)]
    for one in threads:
        one.start()
    for one in threads:
        one.join()

    assert len({conv_id for conv_id, _ in found}) == 1
    assert sorted(created for _, created in found) == [False, False, False, True]


def test_direct_conversations_without_thread_are_as_many_as_asked():
    first = store.create_conversation(user_id=ALICE, slack_thread=("D0DIRECT", None))
    second = store.create_conversation(user_id=ALICE, slack_thread=("D0DIRECT", None))

    assert first.id != second.id
    assert store.get_conversation(first.id).origin == "slack"


def test_two_requests_at_once_on_an_idle_conversation_give_one_turn():
    conv = make_conversation(running=False)
    barrier, started = threading.Barrier(2), []

    def ask(text):
        barrier.wait()
        started.append(store.start_turn(conv.id, text))

    threads = [threading.Thread(target=ask, args=(text,)) for text in ("une", "deux")]
    for one in threads:
        one.start()
    for one in threads:
        one.join()

    assert sum(turn is not None for turn in started) == 1
    assert len([kind for kind, _ in kinds(conv.id) if kind == "user"]) == 2


def test_the_living_message_is_forgotten_only_if_it_is_still_the_one_completed():
    conv_id, _ = store.slack_thread_conversation("C0QUEUE", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.update_conversation(conv_id, slack_message_ts="2.0")

    assert store.clear_slack_message(conv_id, "1.0") is False
    assert store.get_conversation(conv_id).slack_message_ts == "2.0"
    assert store.clear_slack_message(conv_id, "2.0") is True
    assert store.get_conversation(conv_id).slack_message_ts is None
    assert conv_id not in store.slack_live_conversations()


def test_the_threads_kept_by_a_conversation_are_read_in_order_and_from_a_message_on():
    conv = make_conversation(running=False)
    store.add_message(conv.id, "slack_context", "un")
    later = store.add_message(conv.id, "user", "q")
    store.add_message(conv.id, "slack_context", "deux")

    assert store.slack_contexts(conv.id) == ["un", "deux"]
    assert store.slack_contexts(conv.id, later.id) == ["deux"]


def test_once_closed_and_removed_the_mention_of_another_person_neither_waits_nor_starts_nor_gets_a_turn():
    conv_id, _ = store.slack_thread_conversation("C0SHUT", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.start_turn(conv_id, "q0", ALICE, from_slack=True)
    store.queue_message(conv_id, "de Bob, avant la fermeture", slack=thread("a"), author=BOB, slack_user="U2")
    store.update_conversation(conv_id, access=access.SHARED)
    sharing.remove_member(conv_id, ALICE, BOB)

    assert store.queue_message(conv_id, "de Bob", slack=thread("b"), author=BOB, slack_user="U2") is None
    assert store.queue_message(conv_id, "d'Alice", slack=thread("c"), author="Alice@Example.com") is not None
    assert store.close_turn(conv_id, CLEAN).next.prompt.split("\n")[-2] == "d'Alice"

    assert store.close_turn(conv_id, FAILED).next is None
    assert store.start_turn(conv_id, "de Bob", BOB) is None
    assert store.start_turn(conv_id, "d'Alice", ALICE) is not None


def test_the_owner_writing_from_the_site_locks_a_conversation_from_slack_only_when_the_message_is_taken():
    conv_id, _ = store.slack_thread_conversation("C0TAKEN", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.start_turn(conv_id, "q0", BOB)

    assert store.start_turn(conv_id, "refusé, un tour tourne") is None
    assert store.get_conversation(conv_id).slack_locked is False
    assert store.get_conversation(conv_id).access == access.OPEN
    assert store.queue_message(conv_id, "du site, en attente") is not None
    taken = store.get_conversation(conv_id)
    assert (taken.slack_locked, taken.access) == (True, access.SHARED)

    other, _ = store.slack_thread_conversation("C0TAKEN", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.start_turn(other, "par Slack", ALICE, from_slack=True)
    store.close_turn(other, FAILED)
    assert store.get_conversation(other).slack_locked is False
    store.start_turn(other, "d'un autre, du site", BOB)
    store.close_turn(other, FAILED)
    assert store.get_conversation(other).slack_locked is False
    store.start_turn(other, "du site", ALICE)
    taken = store.get_conversation(other)
    assert (taken.slack_locked, taken.access) == (True, access.SHARED)
    page = make_conversation(running=False)
    store.start_turn(page.id, "q")
    assert store.get_conversation(page.id).slack_locked is False


def test_queueing_gives_the_page_its_own_messages_never_a_mention_waiting_from_slack():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "de Bob", slack=thread("a"), author=BOB, slack_user="U2")

    assert [e["content"] for e in store.queue_message(conv.id, "du site")] == ["du site"]
    assert store.queue_message(conv.id, "de Bob encore", slack=thread("b"), author=BOB, slack_user="U2") == []


def test_only_conversations_with_a_living_message_or_requests_really_waiting_are_followed_again():
    conv_id, _ = store.slack_thread_conversation("C0WAIT", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.start_turn(conv_id, "q0", ALICE)
    store.queue_message(conv_id, "du site")
    store.close_turn(conv_id, FAILED)

    assert store.pending_messages(conv_id)[0]["status"] == "returned"
    assert conv_id not in store.slack_live_conversations()


def test_a_conversation_from_slack_is_born_open_and_one_from_the_site_shared():
    conv_id, _ = store.slack_thread_conversation("C0BORN", f"{uuid.uuid4().int % 10**10}.000100", ALICE)

    assert store.get_conversation(conv_id).access == access.OPEN
    assert make_conversation().access == access.SHARED


def test_a_conversation_reopened_by_its_owner_stays_open_when_she_writes_again():
    conv_id, _ = store.slack_thread_conversation("C0AGAIN", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.start_turn(conv_id, "du site", ALICE)
    store.close_turn(conv_id, FAILED)
    store.update_conversation(conv_id, access=access.OPEN)

    store.start_turn(conv_id, "encore du site", ALICE)

    assert store.get_conversation(conv_id).access == access.OPEN
    assert store.queue_message(conv_id, "de Bob", slack=thread("a"), author=BOB, slack_user="U2") is not None


@pytest.mark.parametrize(("level", "taken"), [(access.OPEN, True), (access.SHARED, False), (access.RESTRICTED, False)])
def test_the_setting_is_judged_again_when_the_message_is_taken(level, taken):
    idle, running = make_conversation(running=False, level=level), make_conversation(level=level)

    assert (store.start_turn(idle.id, "de Bob", BOB) is not None) is taken
    assert (store.queue_message(running.id, "de Bob", BOB) is not None) is taken
    assert store.start_turn(make_conversation(running=False, level=level).id, "d'Alice", ALICE) is not None


def test_each_person_sees_and_takes_back_only_what_they_wrote_on_the_page():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "d'Alice")

    assert [e["content"] for e in store.queue_message(conv.id, "de Bob", BOB)] == ["de Bob"]

    pending = store.pending_messages(conv.id)
    assert [e.get("author") for e in pending] == [None, BOB]
    assert [e["content"] for e in page_entries(pending, "waiting", "Bob@Example.com", ALICE)] == ["de Bob"]
    assert store.take_queued(conv.id, pending[1]["id"], ALICE) is None
    assert store.take_queued(conv.id, pending[1]["id"], BOB) == "de Bob"


def asked_in_turn(conv_id: str) -> list[tuple[list[str], str | None, str | None]]:
    """Chaque tour que les fins propres ouvrent jusqu'à ce que la file soit vide : ses questions, leur auteur, son nom."""
    turns, seen = [], store.last_user_message_id(conv_id)
    while following := store.close_turn(conv_id, CLEAN).next:
        sent = [m for m in store.get_messages_since(conv_id, seen) if m.type == "user"]
        seen = following.question_id
        assert (following.prompt, following.user) == (sent[-1].content, sent[-1].author_email)
        turns.append(([m.content for m in sent], sent[-1].author_email, store.get_conversation(conv_id).turn_user))
    return turns


@pytest.mark.parametrize(
    ("queued", "turns"),
    [
        ([("de Bob", BOB), ("d'Alice", None)], [(["de Bob"], BOB, BOB), (["d'Alice"], ALICE, None)]),
        (
            [("de Carol", CAROL), ("de Bob", BOB), ("d'Alice", ALICE)],
            [(["de Carol"], CAROL, CAROL), (["de Bob"], BOB, BOB), (["d'Alice"], ALICE, ALICE)],
        ),
        (
            [("Bob 1", BOB), ("Bob 2", BOB), ("de Carol", CAROL), ("Bob 3", BOB)],
            [(["Bob 1", "Bob 2"], BOB, BOB), (["de Carol"], CAROL, CAROL), (["Bob 3"], BOB, BOB)],
        ),
    ],
    ids=["deux personnes", "trois personnes", "messages d'affilée d'une personne"],
)
def test_waiting_messages_leave_in_the_order_they_were_sent_one_turn_per_author_under_their_name(queued, turns):
    conv = make_conversation(level=access.OPEN)
    for text, author in queued:
        store.queue_message(conv.id, text, author)

    assert asked_in_turn(conv.id) == turns

    read = store.get_conversation(conv.id)
    assert [m.content for m in read.messages if m.type not in MEMBER_LINES] == ["q0", *(text for text, _ in queued)]
    assert (read.needs_response, read.pending_messages) == (False, [])


def test_an_end_that_is_not_clean_hands_each_waiting_message_back_to_its_own_author():
    conv = make_conversation(level=access.OPEN)
    for text, author in (("de Bob", BOB), ("d'Alice", None), ("de Carol", CAROL)):
        store.queue_message(conv.id, text, author)

    assert store.close_turn(conv.id, FAILED).next is None

    pending = store.pending_messages(conv.id)
    assert store.get_conversation(conv.id).needs_response is False
    assert {
        reader: [e["content"] for e in page_entries(pending, "returned", reader, ALICE)]
        for reader in (ALICE, BOB, CAROL)
    } == {ALICE: ["d'Alice"], BOB: ["de Bob"], CAROL: ["de Carol"]}


def test_the_question_of_a_message_that_waited_is_its_author_s():
    conv = make_conversation(running=False, level=access.OPEN)
    store.start_turn(conv.id, "q1", BOB)
    store.queue_message(conv.id, "q2", BOB)

    assert store.close_turn(conv.id, CLEAN).next.user == BOB

    read = store.get_conversation(conv.id)
    assert [(m.content, m.author_email) for m in read.messages][-2:] == [("q1", BOB), ("q2", BOB)]
    assert read.turn_user == BOB


def test_someone_who_can_no_longer_write_has_their_waiting_message_handed_back_not_sent():
    conv = make_conversation(running=False, level=access.OPEN)
    store.start_turn(conv.id, "q1", BOB)
    store.queue_message(conv.id, "q2", BOB)
    store.update_conversation(conv.id, access=access.SHARED)
    sharing.remove_member(conv.id, ALICE, BOB)

    assert store.close_turn(conv.id, CLEAN).next is None

    assert [m.content for m in store.get_conversation(conv.id).messages if m.type == "user"] == ["q0", "q1"]
    assert contents(conv.id, "returned") == ["q2"]


def test_messages_left_waiting_while_nothing_runs_leave_in_a_turn_of_the_first_author():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "de Bob", BOB)
    store.queue_message(conv.id, "d'Alice")
    store.update_conversation(conv.id, needs_response=False)

    turn = store.next_turn(conv.id)

    assert (turn.prompt, turn.user) == ("de Bob", BOB)
    assert store.next_turn(conv.id) is None
    assert contents(conv.id, "waiting") == ["d'Alice"]
    read = store.get_conversation(conv.id)
    assert (read.needs_response, read.turn_user, read.messages[-1].content) == (True, BOB, "de Bob")
    assert store.next_turn(make_conversation(running=False).id) is None


def test_the_queue_goes_past_someone_who_can_no_longer_write_to_the_next_author():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "de Bob", BOB)
    store.queue_message(conv.id, "d'Alice")
    store.update_conversation(conv.id, access=access.SHARED)
    sharing.remove_member(conv.id, ALICE, BOB)

    following = store.close_turn(conv.id, CLEAN).next
    assert (following.prompt, following.user, kinds(conv.id)[-1]) == ("d'Alice", ALICE, ("user", "d'Alice"))

    read = store.get_conversation(conv.id)
    assert (read.needs_response, read.turn_user) == (True, None)
    assert [e["content"] for e in page_entries(read.pending_messages, "returned", BOB, ALICE)] == ["de Bob"]
    assert contents(conv.id, "waiting") == []


def test_a_site_message_queued_while_open_still_leaves_first_in_its_author_s_name_once_closed():
    conv = make_conversation(level=access.OPEN)
    store.queue_message(conv.id, "de Bob", BOB)
    store.queue_message(conv.id, "d'Alice")
    store.update_conversation(conv.id, access=access.SHARED)

    assert asked_in_turn(conv.id) == [(["de Bob"], BOB, BOB), (["d'Alice"], ALICE, None)]
    assert contents(conv.id, "returned") == []


def test_a_site_message_of_someone_who_can_no_longer_write_comes_back_even_while_slack_follows_the_conversation():
    conv_id, _ = store.slack_thread_conversation("C0BACK", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.start_turn(conv_id, "q0", ALICE, from_slack=True)
    store.update_conversation(conv_id, slack_message_ts="1.0")
    store.queue_message(conv_id, "de Bob, du site", BOB)
    store.queue_message(conv_id, "de Bob, par Slack", slack=thread("a"), author=BOB, slack_user="U2")
    store.update_conversation(conv_id, access=access.SHARED)
    sharing.remove_member(conv_id, ALICE, BOB)

    assert store.close_turn(conv_id, CLEAN).next is None

    assert contents(conv_id, "returned") == ["de Bob, du site", "de Bob, par Slack"]
    assert contents(conv_id, "waiting") == []
    assert [e["content"] for e in store.turned_away(conv_id)] == ["de Bob, par Slack"]


@pytest.mark.parametrize(
    "close",
    [
        lambda conv_id: store.update_conversation(conv_id, access=access.SHARED),
        lambda conv_id: store.queue_message(conv_id, "d'Alice sur le site"),
    ],
    ids=["closed", "locked_from_the_site"],
)
def test_a_mention_queued_while_open_still_gets_its_turn_in_its_author_s_name_once_closed(close):
    conv_id, _ = store.slack_thread_conversation("C0MEMBER", f"{uuid.uuid4().int % 10**10}.000100", ALICE)
    store.start_turn(conv_id, "q0", ALICE, from_slack=True)
    store.queue_message(conv_id, "de Bob", slack=thread("a"), author=BOB, slack_user="U2")

    close(conv_id)

    assert store.get_conversation(conv_id).access == access.SHARED
    assert store.turned_away(conv_id) == []
    turn = store.close_turn(conv_id, CLEAN).next
    assert (turn.prompt.split("\n")[-2], turn.user, turn.from_slack) == ("de Bob", BOB, True)
