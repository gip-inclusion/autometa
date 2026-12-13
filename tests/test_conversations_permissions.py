"""Chaque geste d'écriture sur une conversation passe par la règle d'accès : l'inventaire, route par route."""

import pytest

from tests.identity import signed_in
from web import access
from web.database import store
from web.helpers import new_conv_id

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

OWNER, OTHER, ADMIN = "alice@example.com", "bob@example.com", "boss@example.com"
API = "/api/conversations/{}"

WRITES = [
    pytest.param("GET", API + "/dashboards", {}, "exploration", id="tableaux de bord modifiés"),
    pytest.param("PATCH", API, {"json": {"title": "pirate"}}, "exploration", id="titre"),
    pytest.param("POST", API + "/generate-title", {}, "exploration", id="titre régénéré"),
    pytest.param("POST", API + "/messages", {"json": {"content": "q"}}, "exploration", id="envoyer"),
    pytest.param(
        "POST", API + "/messages", {"json": {"content": "q", "queue": True}}, "exploration", id="mettre en attente"
    ),
    pytest.param("POST", API + "/cancel", {}, "exploration", id="annuler"),
    pytest.param("PUT", API + "/tags", {"json": {"tags": []}}, "exploration", id="tags"),
    pytest.param("POST", API + "/files", {"files": {"file": ("a.txt", b"x")}}, "exploration", id="joindre un fichier"),
    pytest.param("POST", API + "/files/0/copy", {}, "exploration", id="copier un fichier"),
]
OWNER_ONLY = [
    pytest.param("DELETE", API, {}, id="supprimer"),
    pytest.param("PUT", API + "/access", {"json": {"access": "open"}}, id="changer le réglage"),
]


@pytest.fixture(autouse=True)
def outside(mocker):
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])
    mocker.patch("web.routes.conversations.generate_conversation_title")
    mocker.patch("web.routes.conversations.generate_conversation_tags")
    mocker.patch("web.routes.conversations.job_mentions.build_context", return_value="")
    mocker.patch("web.routes.conversations.do_upload_file", side_effect=OSError("pas de stockage"))
    runner = mocker.patch("web.routes.conversations.runner")
    runner.submit = runner.notify = runner.cancel = mocker.AsyncMock()
    return runner


def conversation(level: str, conv_type: str = "exploration", slack_thread=None):
    conv = store.create_conversation(user_id=OWNER, conv_type=conv_type, slack_thread=slack_thread)
    store.update_conversation(conv.id, access=level, needs_response=True)
    return conv


def answer(client, method: str, path: str, kwargs: dict, conv_id: str, email: str) -> tuple[int, object]:
    r = client.request(method, path.format(conv_id), **kwargs, **signed_in(email))
    return r.status_code, r.json() if r.content else None


def untouched(conv_id: str) -> bool:
    conv = store.get_conversation(conv_id)
    return (conv.title, conv.messages, conv.pending_messages, conv.status) == (None, [], [], "active")


@pytest.mark.parametrize("method, path, kwargs, conv_type", WRITES)
def test_whoever_cannot_read_a_conversation_gets_the_answer_of_a_missing_one(client, method, path, kwargs, conv_type):
    conv = conversation(access.RESTRICTED, conv_type)

    refused = answer(client, method, path, kwargs, conv.id, OTHER)

    assert refused == answer(client, method, path, kwargs, new_conv_id(), OTHER)
    assert untouched(conv.id)


@pytest.mark.parametrize("method, path, kwargs", OWNER_ONLY)
def test_an_owner_s_gesture_on_an_unreadable_conversation_gets_the_answer_of_a_missing_one(
    client, method, path, kwargs
):
    conv = conversation(access.RESTRICTED)

    refused = answer(client, method, path, kwargs, conv.id, OTHER)

    assert refused == answer(client, method, path, kwargs, new_conv_id(), OTHER)
    assert store.get_conversation(conv.id).access == access.RESTRICTED


@pytest.mark.parametrize("method, path, kwargs, conv_type", WRITES)
@pytest.mark.parametrize("email", [OTHER, ADMIN])
def test_whoever_reads_without_the_right_to_write_is_refused(client, method, path, kwargs, conv_type, email):
    conv = conversation(access.SHARED, conv_type)

    status, _ = answer(client, method, path, kwargs, conv.id, email)

    assert status == 403
    assert untouched(conv.id)


@pytest.mark.parametrize("method, path, kwargs, conv_type", WRITES)
@pytest.mark.parametrize(
    "level, email",
    [(access.RESTRICTED, OWNER), (access.SHARED, OWNER), (access.OPEN, OWNER), (access.OPEN, OTHER)],
)
def test_whoever_can_write_is_let_through(client, method, path, kwargs, conv_type, level, email):
    conv = conversation(level, conv_type)

    status, body = answer(client, method, path, kwargs, conv.id, email)

    assert status != 403
    assert (status, body) != answer(client, method, path, kwargs, new_conv_id(), email)


@pytest.mark.parametrize("method, path, kwargs", OWNER_ONLY)
@pytest.mark.parametrize("level", [access.SHARED, access.OPEN])
def test_an_owner_s_gesture_is_refused_to_whoever_else_can_write(client, method, path, kwargs, level):
    conv = conversation(level)

    status, _ = answer(client, method, path, kwargs, conv.id, OTHER)

    assert status == 403
    assert store.get_conversation(conv.id).access == level


def test_an_admin_deletes_any_conversation_and_changes_no_setting(client):
    conv = conversation(access.SHARED)

    assert answer(client, "PUT", API + "/access", {"json": {"access": "open"}}, conv.id, ADMIN)[0] == 403
    assert answer(client, "DELETE", API, {}, conv.id, ADMIN)[0] == 200
    assert store.get_conversation(conv.id) is None


@pytest.mark.parametrize("level", [access.OPEN, access.SHARED])
def test_the_owner_opens_and_closes_the_conversation(client, level):
    conv = conversation(access.SHARED)

    status, body = answer(client, "PUT", API + "/access", {"json": {"access": level}}, conv.id, OWNER)

    assert (status, body) == (200, {"access": level})
    kept = store.get_conversation(conv.id)
    assert (kept.access, kept.slack_locked) == (level, False)


@pytest.mark.parametrize("level", ["restricted", "public", None])
def test_the_owner_is_offered_no_other_setting_than_shared_and_open(client, level):
    conv = conversation(access.SHARED)

    status, _ = answer(client, "PUT", API + "/access", {"json": {"access": level}}, conv.id, OWNER)

    assert status == 422
    assert store.get_conversation(conv.id).access == access.SHARED


def test_setting_a_conversation_from_slack_takes_it_back_from_its_thread(client):
    conv = conversation(access.OPEN, slack_thread=("C0123456789", "1700000000.000100"))

    answer(client, "PUT", API + "/access", {"json": {"access": "open"}}, conv.id, OWNER)

    kept = store.get_conversation(conv.id)
    assert (kept.access, kept.slack_locked) == (access.OPEN, True)


@pytest.mark.parametrize(
    "level, email, writes, owns",
    [
        (access.SHARED, OWNER, True, True),
        (access.OPEN, OWNER, True, True),
        (access.SHARED, OTHER, False, False),
        (access.OPEN, OTHER, True, False),
        (access.SHARED, ADMIN, False, False),
    ],
)
def test_the_page_shows_the_input_bar_to_whoever_can_write_and_the_setting_to_the_owner(
    client, level, email, writes, owns
):
    conv = store.create_conversation(user_id=OWNER)
    store.update_conversation(conv.id, access=level)

    page = client.get(f"/c/{conv.id}", **signed_in(email)).text

    assert ('id="chatInput"' in page) is writes
    assert ("Consultation seule" in page) is not writes
    assert ('id="editTitleBtn"' in page) is writes
    assert ('id="convAccessBtn"' in page) is owns
    assert ('id="convAccessLabel"' in page) is (level == access.OPEN)


def test_a_question_sent_by_someone_else_is_theirs_and_its_turn_runs_in_their_name(client, outside):
    conv = store.create_conversation(user_id=OWNER)
    store.update_conversation(conv.id, access=access.OPEN)

    status, _ = answer(client, "POST", API + "/messages", {"json": {"content": "q"}}, conv.id, OTHER)

    assert status == 200
    kept = store.get_conversation(conv.id)
    assert [(m.type, m.author_email) for m in kept.messages] == [("user", OTHER)]
    assert (kept.turn_user, kept.user_id) == (OTHER, OWNER)
    assert outside.submit.await_args.args[3] == OTHER
