"""Chaque geste d'écriture sur une conversation passe par la règle d'accès : l'inventaire, route par route."""

import re

import pytest
from sqlalchemy import select

from tests.identity import signed_in
from web import access, sharing
from web.can import REFUSED
from web.database import store
from web.db import get_db
from web.helpers import new_conv_id
from web.models import Conversation, Message, Turn
from web.stores.conversations import join
from web.stores.turns import CLEAN, FAILED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

OWNER, OTHER, ADMIN, GUEST = "alice@example.com", "bob@example.com", "boss@example.com", "chloe@example.com"
API = "/api/conversations/{}"

KNOWLEDGE = "/api/knowledge/conversations/{}"
WRITES = [
    pytest.param("GET", API + "/dashboards", {}, "exploration", id="tableaux de bord modifiés"),
    pytest.param("PATCH", API, {"json": {"title": "pirate"}}, "exploration", id="titre"),
    pytest.param("POST", API + "/generate-title", {}, "exploration", id="titre régénéré"),
    pytest.param("POST", API + "/messages", {"json": {"content": "q"}}, "exploration", id="envoyer"),
    pytest.param("POST", API + "/cancel", {}, "exploration", id="annuler"),
    pytest.param("PUT", API + "/tags", {"json": {"tags": []}}, "exploration", id="tags"),
    pytest.param("POST", API + "/files", {"files": {"file": ("a.txt", b"x")}}, "exploration", id="joindre un fichier"),
    pytest.param("POST", API + "/files/0/copy", {}, "exploration", id="copier un fichier"),
    pytest.param("POST", KNOWLEDGE + "/abandon", {}, "knowledge", id="abandonner une édition de fiche"),
    pytest.param("POST", KNOWLEDGE + "/commit", {}, "knowledge", id="valider une édition de fiche"),
]
AUTHOR_ONLY = [
    pytest.param("DELETE", API + "/queue/0", {}, id="reprendre un message en attente"),
    pytest.param("POST", API + "/queue/returned/ack", {"json": {"ids": []}}, id="accuser les messages rendus"),
]
OWNER_ONLY = [
    pytest.param("DELETE", API, {}, id="supprimer"),
    pytest.param("PUT", API + "/access", {"json": {"access": "open"}}, id="changer le réglage"),
    pytest.param("POST", API + "/members", {"data": {"email": OTHER}}, id="ajouter un membre"),
    pytest.param("DELETE", API + "/members/" + OTHER, {}, id="retirer un membre"),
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


def turn_identity(conv_id: str) -> str | None:
    """Au nom de qui joue le tour ouvert dans la conversation."""
    with get_db() as session:
        return session.scalar(select(Turn.user_email).where(Turn.conversation_id == conv_id, Turn.status != "done"))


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
def test_whoever_cannot_read_a_conversation_is_told_so_and_changes_nothing(client, method, path, kwargs, conv_type):
    conv = conversation(access.RESTRICTED, conv_type)

    assert answer(client, method, path, kwargs, conv.id, OTHER) == (403, {"error": REFUSED})
    assert untouched(conv.id)


@pytest.mark.parametrize("method, path, kwargs", [*OWNER_ONLY, *AUTHOR_ONLY])
def test_an_owner_s_gesture_on_an_unreadable_conversation_is_refused_without_naming_its_owner(
    client, method, path, kwargs
):
    conv = conversation(access.RESTRICTED)

    assert answer(client, method, path, kwargs, conv.id, OTHER) == (403, {"error": REFUSED})
    assert OWNER not in REFUSED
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


@pytest.mark.parametrize("level", ["private", "public", None])
def test_the_owner_is_offered_no_other_setting_than_the_three_levels(client, level):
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
        (access.SHARED, GUEST, True, False),
        (access.SHARED, OTHER, False, False),
        (access.OPEN, OTHER, True, False),
        (access.SHARED, ADMIN, False, False),
    ],
)
def test_the_page_shows_the_input_bar_to_whoever_can_write_and_the_sharing_controls_to_the_owner(
    client, level, email, writes, owns
):
    conv = store.create_conversation(user_id=OWNER)
    store.update_conversation(conv.id, access=level)
    with get_db() as session:
        join(session, session.get(Conversation, conv.id), GUEST)

    page = client.get(f"/c/{conv.id}", **signed_in(email)).text

    assert ('id="chatInput"' in page) is writes
    assert ("Lecture seule. Dupliquez la conversation pour continuer de votre côté." in page) is not writes
    assert ('id="forkFromNotice"' in page) is not writes
    assert ('id="editTitleBtn"' in page) is writes
    assert re.search(rf'id="convShareBtn"[^>]*data-access="{level}"', page)
    assert ('id="convShareAdd"' in page) is owns
    assert ("conv-share-remove" in page) is owns
    assert (re.search(r'<fieldset class="conv-share-levels"\s+disabled', page) is None) is owns
    assert ("data-mention-people" in page) is owns


def test_a_question_sent_by_someone_else_is_theirs_and_its_turn_runs_in_their_name(client, outside):
    conv = store.create_conversation(user_id=OWNER)
    store.update_conversation(conv.id, access=access.OPEN)

    status, _ = answer(client, "POST", API + "/messages", {"json": {"content": "q"}}, conv.id, OTHER)

    assert status == 200
    kept = store.get_conversation(conv.id)
    assert [(m.type, m.author_email) for m in kept.messages] == [("member_joined", OTHER), ("user", OTHER)]
    assert (kept.turn_user, kept.user_id) == (OTHER, OWNER)
    assert turn_identity(conv.id) == OTHER
    outside.submit.assert_awaited_once()


@pytest.mark.parametrize("known, replayed_as", [(True, OTHER), (False, OWNER)])
def test_an_admin_s_relaunch_replays_the_last_question_in_its_author_s_name_or_else_the_owner_s(
    client, outside, known, replayed_as
):
    conv = store.create_conversation(user_id=OWNER)
    store.update_conversation(conv.id, access=access.OPEN)
    question = store.start_turn(conv.id, "sans réponse", OTHER)
    store.close_turn(conv.id, FAILED)
    store.update_conversation(conv.id, turn_user=None)
    if not known:
        with get_db() as session:
            session.get(Message, question.id).author_email = None

    r = client.post(f"/api/conversations/{conv.id}/relaunch", **signed_in(ADMIN))

    assert r.status_code == 200
    assert store.get_conversation(conv.id).turn_user == replayed_as
    assert turn_identity(conv.id) == replayed_as
    assert outside.submit.await_args.args[:3] == (conv.id, question.id, "sans réponse")


def asked(owner: str, author: str, level: str, removed: bool = False) -> str:
    """Une conversation de `owner` au réglage `level`, dont la dernière question, de `author`, attend sa réponse."""
    conv = store.create_conversation(user_id=owner)
    store.update_conversation(conv.id, access=access.OPEN)
    store.start_turn(conv.id, "sans réponse", author)
    store.close_turn(conv.id, FAILED)
    store.update_conversation(conv.id, access=level)
    if removed:
        sharing.remove_member(conv.id, owner, author)
    return conv.id


def copied_by_someone_else() -> str:
    """La copie par OTHER d'une conversation d'OWNER : elle est à OTHER, ses questions gardent OWNER pour auteur."""
    return store.fork_conversation(asked(OWNER, OWNER, access.SHARED), OTHER).id


@pytest.mark.parametrize(
    "stuck",
    [
        pytest.param(lambda: asked(OWNER, OTHER, access.SHARED, removed=True), id="retirée, écriture réservée"),
        pytest.param(lambda: asked(OWNER, OTHER, access.RESTRICTED, removed=True), id="retirée, conversation privée"),
        pytest.param(copied_by_someone_else, id="la copie d'une autre personne"),
    ],
)
def test_an_admin_s_relaunch_is_refused_when_the_question_s_author_can_no_longer_write(client, outside, stuck):
    conv_id = stuck()

    r = client.post(f"/api/conversations/{conv_id}/relaunch", **signed_in(ADMIN))

    assert (r.status_code, r.json()) == (
        409,
        {"error": "La personne qui a posé cette question ne peut plus écrire dans cette conversation."},
    )
    assert not store.get_conversation(conv_id).needs_response
    outside.submit.assert_not_called()


@pytest.mark.parametrize(
    "author, level",
    [
        (OWNER, access.SHARED),
        (OWNER, access.RESTRICTED),
        (OTHER, access.OPEN),
        pytest.param(OTHER, access.SHARED, id="membre pour y avoir écrit, écriture réservée depuis"),
        pytest.param(OTHER, access.RESTRICTED, id="membre pour y avoir écrit, conversation privée depuis"),
    ],
)
def test_an_admin_s_relaunch_replays_the_question_of_whoever_can_still_write(client, outside, author, level):
    conv_id = asked(OWNER, author, level)

    r = client.post(f"/api/conversations/{conv_id}/relaunch", **signed_in(ADMIN))

    assert r.status_code == 200
    assert store.get_conversation(conv_id).turn_user == author
    assert turn_identity(conv_id) == author
    outside.submit.assert_awaited_once()


def test_a_relaunch_while_a_turn_runs_says_so_even_when_its_author_can_still_write(client, outside):
    conv_id = asked(OWNER, OWNER, access.SHARED)
    store.update_conversation(conv_id, needs_response=True)

    r = client.post(f"/api/conversations/{conv_id}/relaunch", **signed_in(ADMIN))

    assert (r.status_code, r.json()["code"]) == (409, "conversation_running")
    outside.submit.assert_not_called()


@pytest.mark.parametrize("answered", [True, False], ids=["answered since", "failed again"])
def test_an_admin_s_relaunch_is_refused_once_the_author_s_retry_was_answered(client, outside, answered):
    conv_id = asked(OWNER, OWNER, access.SHARED)
    store.start_turn(conv_id, "sans réponse", OWNER)
    store.close_turn(conv_id, CLEAN if answered else FAILED, note="Réponse")

    r = client.post(f"/api/conversations/{conv_id}/relaunch", **signed_in(ADMIN))

    assert r.status_code == (409 if answered else 200)
    assert ("n'est plus à relancer" in r.text) is answered
    assert outside.submit.await_count == (0 if answered else 1)


REPORT = {"title": "Rapport", "content": "contenu"}


@pytest.mark.parametrize(
    "level, email, status",
    [
        (access.RESTRICTED, OTHER, 403),
        (access.SHARED, OTHER, 403),
        (access.SHARED, ADMIN, 403),
        (access.OPEN, OTHER, 201),
        (access.SHARED, OWNER, 201),
    ],
)
def test_a_report_is_attached_to_a_conversation_only_by_whoever_can_write_in_it(client, level, email, status):
    conv = conversation(level)

    r = client.post("/api/reports", json=REPORT | {"source_conversation_id": conv.id}, **signed_in(email))

    assert r.status_code == status
    assert [m.type for m in store.get_conversation(conv.id).messages] == (["report"] if status == 201 else [])


def test_a_report_for_a_missing_conversation_is_not_found(client):
    r = client.post("/api/reports", json=REPORT | {"source_conversation_id": new_conv_id()}, **signed_in(OTHER))

    assert r.status_code == 404


@pytest.mark.parametrize("level", [access.SHARED, access.OPEN])
def test_an_admin_is_offered_to_relaunch_someone_else_s_stuck_conversation_whatever_its_setting(client, level):
    conv = store.create_conversation(user_id=OWNER)
    store.add_message(conv.id, "user", "sans réponse")
    store.update_conversation(conv.id, access=level)

    page = client.get(f"/c/{conv.id}", **signed_in(ADMIN)).text

    assert 'id="relaunchBtn"' in page
    assert 'id="chatInput"' not in page


READS = [
    pytest.param("GET", API, id="la conversation"),
    pytest.param("GET", "/c/{}", id="la page"),
    pytest.param("GET", API + "/tags", id="les tags"),
    pytest.param("GET", API + "/turn", id="l'état du tour"),
    pytest.param("GET", API + "/sharing", id="le partage"),
    pytest.param("GET", API + "/files", id="les pièces jointes"),
    pytest.param("GET", API + "/similar", id="les conversations similaires"),
    pytest.param("GET", API + "/messages/0/value", id="la valeur d'un appel d'outil"),
]


@pytest.mark.parametrize("method, path", READS)
def test_a_restricted_conversation_is_read_by_its_owner_and_admins_and_refused_to_the_others(client, method, path):
    conv = conversation(access.RESTRICTED)

    statuses = {
        email: client.request(method, path.format(conv.id), **signed_in(email)).status_code
        for email in (OWNER, OTHER, ADMIN)
    }

    assert statuses[OTHER] == 403
    assert 403 not in (statuses[OWNER], statuses[ADMIN])


def test_a_refused_page_says_so_in_a_browser_without_naming_the_owner(client):
    conv = conversation(access.RESTRICTED)

    page = client.get(f"/c/{conv.id}", headers=signed_in(OTHER)["headers"] | {"Accept": "text/html"})

    assert page.status_code == 403
    assert "Accès refusé" in page.text
    assert OWNER not in page.text


@pytest.mark.parametrize("method, path", READS)
def test_a_conversation_that_does_not_exist_is_never_refused(client, method, path):
    assert (
        client.request(method, path.format(new_conv_id()), **signed_in(OTHER), follow_redirects=False).status_code
        != 403
    )


def test_the_stream_of_a_restricted_conversation_is_refused_to_the_others(client):
    conv = conversation(access.RESTRICTED)

    assert client.get(f"/api/conversations/{conv.id}/stream", **signed_in(OTHER)).status_code == 403


@pytest.mark.parametrize(
    "level, copier, copied_as",
    [
        (access.SHARED, OTHER, access.SHARED),
        (access.OPEN, OTHER, access.SHARED),
    ],
)
def test_the_copy_of_a_conversation_takes_the_default_setting(client, level, copier, copied_as):
    conv = conversation(level)

    copy = client.post(f"/api/conversations/{conv.id}/fork", **signed_in(copier)).json()["id"]

    assert store.get_conversation(copy).access == copied_as
    assert client.get(f"/api/conversations/{copy}", **signed_in("zoe@example.com")).status_code == (
        403 if copied_as == access.RESTRICTED else 200
    )


@pytest.mark.parametrize(
    "flagged_by, email, status",
    [(None, OTHER, 403), (OTHER, OTHER, 403), (None, OWNER, 200), (OWNER, OWNER, 200), (OTHER, ADMIN, 200)],
)
def test_the_flag_of_a_restricted_conversation_is_removed_only_by_whoever_can_read_it(
    client, flagged_by, email, status
):
    conv = conversation(access.RESTRICTED)
    if flagged_by:
        store.flag_conversation(conv.id, flagged_by, "hors sujet")

    r = client.delete(f"/api/conversations/{conv.id}/flag", **signed_in(email))

    assert r.status_code == status
    assert store.get_conversation(conv.id).flag_user_id == (None if status == 200 else flagged_by)
    if status == 403:
        assert r.json() == {"error": REFUSED}


@pytest.mark.parametrize("email, status", [(OTHER, 403), (OWNER, 200), (ADMIN, 200)])
def test_a_restricted_conversation_is_flagged_only_by_whoever_can_read_it(client, mocker, email, status):
    alert = mocker.patch("web.routes.conversations.threading").Thread
    conv = conversation(access.RESTRICTED)

    r = client.post(f"/api/conversations/{conv.id}/flag", data={"reason": "hors sujet"}, **signed_in(email))

    assert r.status_code == status
    assert store.get_conversation(conv.id).flag_user_id == (email if status == 200 else None)
    assert alert.called is (status == 200)


def test_flagging_a_conversation_that_does_not_exist_is_not_found(client):
    r = client.post(f"/api/conversations/{new_conv_id()}/flag", data={"reason": "x"}, **signed_in(OTHER))

    assert r.status_code == 404
