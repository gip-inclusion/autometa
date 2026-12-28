"""Tests des routes de la file d'attente dans web/routes/conversations.py."""

import pytest

from tests.identity import signed_in
from web import access, users
from web.database import store
from web.stores.turns import CLEAN, FAILED, STOPPED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE = "alice@example.com"
BOB = "bob@example.com"


def headers(email=ALICE):
    return signed_in(email)["headers"]


@pytest.fixture
def runner(mocker):
    mocker.patch("web.routes.conversations.generate_conversation_title")
    mocker.patch("web.routes.conversations.generate_conversation_tags")
    runner = mocker.patch("web.routes.conversations.runner")
    runner.submit = mocker.AsyncMock()
    runner.notify = mocker.AsyncMock()
    return runner


def running_conversation(*queued: str, conv_type: str = "exploration"):
    conv = store.create_conversation(user_id=ALICE, conv_type=conv_type)
    store.start_turn(conv.id, "q0")
    for text in queued:
        store.queue_message(conv.id, text)
    return conv


def send_later(client, conv_id, content):
    """Un envoi comme un autre : c'est le serveur qui sait si un tour tourne, pas la page."""
    return client.post(f"/api/conversations/{conv_id}/messages", headers=headers(), json={"content": content})


def test_a_message_sent_during_a_turn_waits(client, runner):
    conv = running_conversation()

    r = send_later(client, conv.id, "q1")

    assert r.status_code == 200
    assert r.json()["status"] == "queued"
    assert [e["content"] for e in r.json()["queue"]] == ["q1"]
    runner.submit.assert_not_called()
    runner.notify.assert_awaited_once_with(conv.id, "queue")


def test_a_message_sent_later_on_an_idle_conversation_starts_a_turn(client, runner):
    conv = store.create_conversation(user_id=ALICE)

    r = send_later(client, conv.id, "q0")

    assert r.json()["status"] == "started"
    runner.submit.assert_awaited_once()
    assert store.pending_messages(conv.id) == []


def test_a_page_without_a_stream_learns_that_a_turn_runs_and_which_question_is_the_last(client, runner):
    conv = store.create_conversation(user_id=ALICE)
    store.update_conversation(conv.id, access=access.OPEN)

    idle = client.get(f"/api/conversations/{conv.id}/turn", headers=headers(BOB)).json()
    question = store.start_turn(conv.id, "q0")
    running = client.get(f"/api/conversations/{conv.id}/turn", headers=headers(BOB)).json()

    assert (idle["running"], idle["question"]) == (False, 0)
    assert (running["running"], running["question"]) == (True, question.id)


def test_a_page_without_a_stream_learns_whether_the_last_question_is_to_ask_again(client, runner):
    conv = store.create_conversation(user_id=ALICE)

    def unanswered() -> bool:
        return client.get(f"/api/conversations/{conv.id}/turn", headers=headers()).json()["unanswered"]

    asked = [unanswered()]
    question = store.start_turn(conv.id, "q0")
    store.close_turn(conv.id, FAILED, note="*Une note.*")
    asked.append(unanswered())
    store.restart_turn(conv.id, question.id, ALICE)
    store.add_message(conv.id, "assistant", "Réponse")
    store.close_turn(conv.id, CLEAN)
    asked.append(unanswered())

    assert asked == [False, True, False]


def test_a_stop_names_the_question_its_page_showed_and_says_when_that_turn_no_longer_runs(client, runner, mocker):
    conv = running_conversation()
    runner.cancel = mocker.AsyncMock(return_value=False)

    r = client.post(f"/api/conversations/{conv.id}/cancel", headers=headers(), json={"question": 7})

    assert r.json() == {"status": "not_running"}
    runner.cancel.assert_awaited_once_with(conv.id, 7)


@pytest.mark.parametrize("sent", [{"content": b"pas du json"}, {"json": [7]}, {"json": {"question": "sept"}}])
def test_a_stop_whose_body_names_no_question_it_can_read_is_refused_and_stops_nothing(client, runner, mocker, sent):
    conv = running_conversation()
    runner.cancel = mocker.AsyncMock()

    r = client.post(f"/api/conversations/{conv.id}/cancel", headers=headers(), **sent)

    assert r.status_code == 400
    runner.cancel.assert_not_awaited()


def test_a_stop_reads_a_question_sent_as_text(client, runner, mocker):
    conv = running_conversation()
    runner.cancel = mocker.AsyncMock(return_value=True)

    r = client.post(f"/api/conversations/{conv.id}/cancel", headers=headers(), json={"question": "7"})

    assert r.json()["status"] == "cancelled"
    runner.cancel.assert_awaited_once_with(conv.id, 7)


def test_a_send_that_loses_the_race_for_a_new_turn_waits_for_the_one_that_won(client, runner, mocker):
    conv = store.create_conversation(user_id=ALICE)
    queue_message, tries = store.queue_message, []

    def another_tab_starts_right_after(conv_id, content, author=None, dashboard=None):
        found = queue_message(conv_id, content, author, dashboard)
        if not tries:
            store.start_turn(conv_id, "d'un autre onglet", ALICE)
        tries.append(found)
        return found

    mocker.patch("web.routes.conversations.store.queue_message", side_effect=another_tab_starts_right_after)

    r = send_later(client, conv.id, "q1")

    assert (r.status_code, r.json()["status"]) == (200, "queued")
    assert [e["content"] for e in store.pending_messages(conv.id)] == ["q1"]
    assert tries[0] is None


def test_the_queue_holds_at_most_20000_characters(client, runner):
    conv = running_conversation("x" * 15_000)

    r = send_later(client, conv.id, "y" * 5_001)

    assert r.status_code == 409
    assert r.json()["code"] == "queue_full"
    assert len(store.pending_messages(conv.id)) == 1


def test_a_knowledge_conversation_does_not_queue(client, runner):
    conv = running_conversation(conv_type="knowledge")

    r = send_later(client, conv.id, "q1")

    assert r.status_code == 409
    assert r.json()["code"] == "conversation_running"


@pytest.mark.parametrize("returned", [False, True], ids=["en attente", "rendu"])
def test_taking_a_message_back_hands_its_text(client, runner, returned):
    conv = running_conversation("q1")
    entry_id = store.pending_messages(conv.id)[0]["id"]
    if returned:
        store.close_turn(conv.id, FAILED)

    r = client.delete(f"/api/conversations/{conv.id}/queue/{entry_id}", headers=headers())

    assert r.json() == {"content": "q1"}
    assert store.pending_messages(conv.id) == []
    runner.notify.assert_awaited_once_with(conv.id, "queue")


def test_a_message_already_sent_cannot_be_taken_back(client, runner):
    conv = running_conversation("q1")
    entry_id = store.pending_messages(conv.id)[0]["id"]
    store.close_turn(conv.id, CLEAN)

    r = client.delete(f"/api/conversations/{conv.id}/queue/{entry_id}", headers=headers())

    assert r.status_code == 409
    assert r.json()["code"] == "already_sent"


def test_acknowledged_returned_messages_are_handed_out_once_then_forgotten(client, runner):
    conv = running_conversation("q1")
    store.close_turn(conv.id, FAILED)
    entry_id = store.pending_messages(conv.id)[0]["id"]
    url = f"/api/conversations/{conv.id}/queue/returned/ack"

    first = client.post(url, headers=headers(), json={"ids": [entry_id]})
    second = client.post(url, headers=headers(), json={"ids": [entry_id]})

    assert [e["content"] for e in first.json()["returned"]] == ["q1"]
    assert second.json() == {"returned": []}
    assert store.pending_messages(conv.id) == []


@pytest.mark.parametrize(
    ("method", "path"), [("DELETE", "/queue/{entry}"), ("POST", "/queue/returned/ack")], ids=["reprendre", "acquitter"]
)
def test_only_its_author_takes_a_waiting_message_back(client, runner, method, path):
    conv = running_conversation("q1")
    store.update_conversation(conv.id, access=access.OPEN)
    store.close_turn(conv.id, FAILED)
    entry_id = store.pending_messages(conv.id)[0]["id"]

    url = f"/api/conversations/{conv.id}{path.format(entry=entry_id)}"
    r = client.request(method, url, headers=headers(BOB), json={"ids": [entry_id]})

    assert (r.status_code, r.json().get("returned", [])) in [(409, []), (200, [])]
    assert "q1" not in r.text
    assert len(store.pending_messages(conv.id)) == 1


def test_a_message_queued_by_someone_else_is_theirs_alone_to_see(client, runner):
    conv = running_conversation("d'Alice")
    store.update_conversation(conv.id, access=access.OPEN)

    queued = client.post(f"/api/conversations/{conv.id}/messages", headers=headers(BOB), json={"content": "de Bob"})

    assert [e["content"] for e in queued.json()["queue"]] == ["de Bob"]
    seen = {who: client.get(f"/api/conversations/{conv.id}", headers=headers(who)).json() for who in (ALICE, BOB)}
    assert [e["content"] for e in seen[ALICE]["queue"]] == ["d'Alice"]
    assert [e["content"] for e in seen[BOB]["queue"]] == ["de Bob"]
    assert (seen[ALICE]["can_write"], seen[BOB]["can_write"], seen[BOB]["is_owner"]) == (True, True, False)


def test_everyone_reading_learns_who_else_has_messages_waiting_and_how_many_never_their_text(client, runner):
    conv = running_conversation("d'Alice")
    store.update_conversation(conv.id, access=access.OPEN)
    users.seen(BOB, "Bob Morane")
    for text in ("Bob 1", "Bob 2"):
        store.queue_message(conv.id, text, BOB)

    seen = {
        who: client.get(f"/api/conversations/{conv.id}", headers=headers(who)).json()
        for who in (ALICE, BOB, "reader@example.com")
    }

    assert seen[ALICE]["others_waiting"] == [{"name": "Bob Morane", "count": 2}]
    assert seen[BOB]["others_waiting"] == [{"name": "alice", "count": 1}]
    assert seen["reader@example.com"]["others_waiting"] == [
        {"name": "alice", "count": 1},
        {"name": "Bob Morane", "count": 2},
    ]
    assert "Bob 1" not in str(seen[ALICE]) and "d'Alice" not in str(seen[BOB])
    assert [e["content"] for e in seen[BOB]["queue"]] == ["Bob 1", "Bob 2"]
    assert seen["reader@example.com"]["queue"] == []


@pytest.mark.parametrize(("email", "visible"), [(ALICE, True), (BOB, False)], ids=["propriétaire", "lecteur"])
def test_only_the_owner_sees_the_queue(client, runner, email, visible):
    conv = running_conversation("q1", "q2")
    store.close_turn(conv.id, FAILED)
    store.update_conversation(conv.id, needs_response=True)
    store.queue_message(conv.id, "q3")

    body = client.get(f"/api/conversations/{conv.id}", headers=headers(email)).json()

    assert [e["content"] for e in body["queue"]] == (["q3"] if visible else [])
    assert [e["content"] for e in body["returned"]] == (["q1", "q2"] if visible else [])


def test_stop_hands_the_waiting_messages_back(client):
    conv = running_conversation("q1")

    r = client.post(f"/api/conversations/{conv.id}/cancel", headers=headers())

    assert r.json()["status"] == "cancelled"
    assert [e["content"] for e in r.json()["returned"]] == ["q1"]


def slack_conversation(running: bool = True):
    conv_id, _ = store.slack_thread_conversation("C0API", f"{id(object())}.000100", ALICE)
    if running:
        store.start_turn(conv_id, "q0", ALICE, from_slack=True)
    return conv_id


def test_writing_from_the_site_in_a_conversation_from_slack_locks_it_once_the_message_is_taken(client, runner):
    conv_id = slack_conversation(running=False)

    first = client.post(f"/api/conversations/{conv_id}/messages", headers=headers(), json={"content": "du site"})

    assert first.status_code == 200
    taken = store.get_conversation(conv_id)
    assert (taken.slack_locked, taken.access) == (True, access.SHARED)
    runner.notify.assert_awaited_once_with(conv_id, "queue")


def test_a_message_the_site_refuses_does_not_lock_a_conversation_from_slack(client, runner):
    conv_id = slack_conversation()

    missing = client.post(f"/api/conversations/{conv_id}/messages", headers=headers(), json={})

    assert missing.status_code == 400
    assert store.get_conversation(conv_id).slack_locked is False


def test_queueing_from_the_site_answers_with_the_site_messages_and_counts_only_them(client, runner):
    conv_id = slack_conversation()
    store.queue_message(conv_id, "x" * 19_000, slack="{}", author=BOB, slack_user="U2")

    queued = send_later(client, conv_id, "y" * 5_000)

    assert queued.status_code == 200
    assert [len(e["content"]) for e in queued.json()["queue"]] == [5_000]
    assert "slack" not in str(queued.json())


def test_a_conversation_from_slack_is_not_relaunched_even_by_an_admin(client, runner, mocker):
    mocker.patch("web.config.ADMIN_USERS", [ALICE])
    conv_id = slack_conversation(running=False)
    store.start_turn(conv_id, "de Bob", BOB)
    store.close_turn(conv_id, FAILED)

    relaunched = client.post(f"/api/conversations/{conv_id}/relaunch", headers=headers())

    assert relaunched.status_code == 409
    assert "venue de Slack ne se relance pas" in relaunched.json()["error"]
    runner.submit.assert_not_awaited()
    assert store.get_conversation(conv_id).needs_response is False


def test_the_page_of_a_conversation_from_slack_never_shows_or_hands_back_the_mentions_waiting(client, runner, mocker):
    conv_id = slack_conversation()
    store.queue_message(conv_id, "de Slack", slack="{}", author=BOB, slack_user="U2")
    send_later(client, conv_id, "du site")

    runner.cancel = mocker.AsyncMock(side_effect=lambda conv, question: store.close_turn(conv, STOPPED))

    shown = client.get(f"/api/conversations/{conv_id}", headers=headers()).json()
    stopped = client.post(f"/api/conversations/{conv_id}/cancel", headers=headers()).json()

    assert [e["content"] for e in shown["queue"]] == ["du site"]
    assert [e["content"] for e in stopped["returned"]] == ["du site"]
    mention = next(e["id"] for e in store.pending_messages(conv_id) if e.get("slack"))
    taken = client.delete(f"/api/conversations/{conv_id}/queue/{mention}", headers=headers())
    assert taken.status_code == 409
    assert [e["content"] for e in store.pending_messages(conv_id) if e.get("slack")] == ["de Slack"]
