"""Le partage d'une conversation : qui invite, retire, quitte et règle ; qui en devient membre en écrivant ou nommé."""

import importlib.util
import re
import uuid
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from tests.identity import signed_in
from web import access, sharing, users
from web.catchup import build_catchup
from web.conversation_html import Live
from web.database import store
from web.db import get_db
from web.helpers import new_conv_id, utcnow
from web.models import ConversationMember, Message, User
from web.stores.turns import FAILED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

OWNER, GUEST, OTHER, ADMIN = "alice@example.com", "bob@example.com", "chloe@example.com", "boss@example.com"
NEWCOMER, ZOE = "dan@example.com", "zoe.leroy@example.com"
CAMILLE_M, CAMILLE_R = "camille.martin@example.com", "camille.roux@example.com"
NAMES = {
    OWNER: "Alice Martin",
    GUEST: "Bob Durand",
    OTHER: "Chloé Petit",
    ADMIN: "Boss Admin",
    NEWCOMER: "Dan Roux",
    ZOE: "Zoé Leroy",
    CAMILLE_M: "Camille Martin",
    CAMILLE_R: "Camille Roux",
}
API = "/api/conversations/{}"
MIGRATION = Path(__file__).parent.parent / "alembic/versions/c5e9a2d74f18_conversation_members.py"
PIPELINE_ID = "22222222-2222-2222-2222-222222222222"
JOBS_URL = "https://jobs.example.org"

MAY = {"invite": OWNER, "uninvite": OWNER, "leave": GUEST, "share": OWNER}
WAYS = ["site", "site, queued", "slack", "slack, queued"]


@pytest.fixture(autouse=True)
def outside(mocker, app):
    users.noted.clear()
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])
    mocker.patch("web.routes.conversations.generate_conversation_title")
    mocker.patch("web.routes.conversations.generate_conversation_tags")
    mocker.patch("lib.job_mentions.jobs").list_pipelines.return_value = []
    runner = mocker.patch("web.routes.conversations.runner")
    runner.submit = runner.notify = runner.cancel = mocker.AsyncMock()
    for email, name in NAMES.items():
        person(email, name)
    return runner


def person(email: str, name: str | None = None) -> None:
    now = utcnow()
    with get_db() as session:
        session.add(User(email=email, name=name, first_seen_at=now, last_seen_at=now))


def conversation(level: str = access.SHARED, *guests: str, slack: bool = False) -> str:
    if slack:
        conv_id, _ = store.slack_thread_conversation("C0SHARING", f"{uuid.uuid4().int % 10**10}.000100", OWNER)
    else:
        conv_id = store.create_conversation(user_id=OWNER).id
    for guest in guests:
        sharing.add_member(conv_id, OWNER, guest)
    store.update_conversation(conv_id, access=level)
    return conv_id


def send_when_free(client, conv_id: str, content: str) -> list[dict]:
    store.close_turn(conv_id, FAILED)
    return send(client, conv_id, OWNER, content).json()["added"]


def rows(conv_id: str) -> list[tuple[str, str]]:
    """Les lignes de la table pour cette conversation : qui, ajouté par qui, dans l'ordre d'arrivée."""
    member = ConversationMember
    with get_db() as session:
        found = session.execute(
            select(member.email, member.added_by)
            .where(member.conversation_id == conv_id)
            .order_by(member.added_at, member.email)
        )
        return [tuple(row) for row in found]


def lines(conv_id: str) -> list[tuple[str, str | None]]:
    """Ce que le fil garde, dans l'ordre : le type de chaque message et l'adresse qu'il porte."""
    return [(m.type, m.author_email) for m in store.get_conversation(conv_id).messages]


def state(conv_id: str) -> tuple[str, set[str]]:
    conv = store.get_conversation(conv_id, include_messages=False)
    return conv.access, set(conv.members)


def gestures(level: str) -> dict:
    """Chaque geste de partage : sa fonction, ses arguments, sa route, et ce qu'il laisse quand il est permis."""
    other = access.SHARED if level == access.OPEN else access.OPEN
    return {
        "invite": (
            sharing.add_member,
            (NEWCOMER,),
            ("POST", "/members", {"data": {"email": NEWCOMER}}),
            (level, {GUEST, NEWCOMER}),
        ),
        "uninvite": (sharing.remove_member, (GUEST,), ("DELETE", "/members/" + GUEST, {}), (level, set())),
        "leave": (sharing.leave, (), ("DELETE", "/membership", {}), (level, set())),
        "share": (sharing.set_access, (other,), ("PUT", "/access", {"json": {"access": other}}), (other, {GUEST})),
    }


def send(client, conv_id: str, email: str, content: str = "q", **more):
    return client.post(API.format(conv_id) + "/messages", json={"content": content, **more}, **signed_in(email))


def write(client, way: str, conv_id: str, email: str) -> bool:
    """Écrit par le site ou par Slack, en ouvrant un tour ou derrière celui de la propriétaire ; vrai si c'est pris."""
    queued = way.endswith("queued")
    if queued:
        store.start_turn(conv_id, "q0", OWNER, from_slack=way.startswith("slack"))
    if way.startswith("site"):
        return send(client, conv_id, email, queue=queued).status_code == 200
    if queued:
        return store.queue_message(conv_id, "q", slack="{}", author=email, slack_user="U2") is not None
    return store.start_turn(conv_id, "q", email, from_slack=True) is not None


def fragment(client, conv_id: str, email: str) -> str:
    r = client.get(API.format(conv_id) + "/sharing", **signed_in(email))
    assert r.status_code == 200
    return r.text


def shown_members(html: str) -> list[str]:
    return re.findall(r'<li data-member="([^"]+)"', html)


@pytest.mark.parametrize("level", [access.SHARED, access.OPEN])
@pytest.mark.parametrize("gesture", MAY)
@pytest.mark.parametrize("actor", [OWNER, GUEST, OTHER, ADMIN])
def test_a_sharing_gesture_called_outside_a_request_is_done_for_whom_the_table_names_and_refused_to_the_others(
    level, gesture, actor
):
    conv_id = conversation(level, GUEST)
    function, args, _, after = gestures(level)[gesture]

    if actor == MAY[gesture]:
        assert function(conv_id, actor, *args) is True
    else:
        with pytest.raises(access.Refused):
            function(conv_id, actor, *args)

    assert state(conv_id) == (after if actor == MAY[gesture] else (level, {GUEST}))


@pytest.mark.parametrize("level", [access.SHARED, access.OPEN])
@pytest.mark.parametrize("gesture", MAY)
@pytest.mark.parametrize("actor", [OWNER, GUEST, OTHER, ADMIN])
def test_a_sharing_route_answers_whom_the_table_names_and_refuses_the_others_without_changing_anything(
    client, level, gesture, actor
):
    conv_id = conversation(level, GUEST)
    _, _, (method, path, body), after = gestures(level)[gesture]

    status = client.request(method, API.format(conv_id) + path, **body, **signed_in(actor)).status_code

    assert status == (200 if actor == MAY[gesture] else 403)
    assert state(conv_id) == (after if status == 200 else (level, {GUEST}))


@pytest.mark.parametrize("gesture", MAY)
def test_a_sharing_gesture_on_a_conversation_that_does_not_exist_does_nothing_and_is_not_found(client, gesture):
    function, args, (method, path, body), _ = gestures(access.SHARED)[gesture]
    missing = new_conv_id()

    assert function(missing, OWNER, *args) is False
    assert client.request(method, API.format(missing) + path, **body, **signed_in(OWNER)).status_code == 404
    assert sharing.members(missing, OWNER) is None
    assert sharing.add_mentioned(missing, OWNER, "@Zoe") == []


@pytest.mark.parametrize(
    "email, members",
    [
        (NEWCOMER, [(GUEST, OWNER), (NEWCOMER, OWNER)]),
        (NEWCOMER.upper(), [(GUEST, OWNER), (NEWCOMER, OWNER)]),
        (GUEST, [(GUEST, OWNER)]),
        (OWNER, [(GUEST, OWNER)]),
    ],
    ids=["someone new", "in capitals", "already a member", "the owner herself"],
)
def test_the_owner_adds_a_known_person_once_under_their_lowercase_address_and_never_herself(client, email, members):
    conv_id = conversation(access.SHARED, GUEST)

    r = client.post(API.format(conv_id) + "/members", data={"email": email}, **signed_in(OWNER))

    assert r.status_code == 200
    assert rows(conv_id) == members
    assert shown_members(r.text) == [OWNER, *(member for member, _ in members)]


def test_only_a_person_autometa_knows_is_added(client):
    conv_id = conversation()
    stranger = "inconnue@example.org"

    r = client.post(API.format(conv_id) + "/members", data={"email": stranger}, **signed_in(OWNER))

    assert (r.status_code, r.json()) == (422, {"error": "Personne inconnue"})
    with pytest.raises(sharing.UnknownPerson):
        sharing.add_member(conv_id, OWNER, stranger)
    assert rows(conv_id) == []


@pytest.mark.parametrize("address", [GUEST, GUEST.upper(), "bob%40example.com"])
def test_the_owner_removes_a_member_however_the_address_is_written(client, address):
    conv_id = conversation(access.SHARED, GUEST, NEWCOMER)

    r = client.request("DELETE", API.format(conv_id) + "/members/" + address, **signed_in(OWNER))

    assert r.status_code == 200
    assert rows(conv_id) == [(NEWCOMER, OWNER)]
    assert shown_members(r.text) == [OWNER, NEWCOMER]


def test_the_panel_sets_the_level_with_a_form_and_gets_the_button_back_in_its_new_state(client, outside):
    conv_id = conversation(access.SHARED)
    panel = signed_in(OWNER)["headers"] | {"HX-Request": "true"}

    r = client.put(API.format(conv_id) + "/access", data={"access": "open"}, headers=panel)

    assert r.status_code == 200
    assert re.search(r'id="convShareBtn"[^>]*data-access="open"', r.text)
    assert state(conv_id)[0] == access.OPEN
    outside.notify.assert_awaited_once_with(conv_id, "queue")


@pytest.mark.parametrize("level", ["private", "public", ""])
def test_no_other_level_than_the_three_is_set_from_the_panel_or_outside_a_request(client, level):
    conv_id = conversation(access.SHARED)
    panel = signed_in(OWNER)["headers"] | {"HX-Request": "true"}

    r = client.put(API.format(conv_id) + "/access", data={"access": level}, headers=panel)

    assert r.status_code == 422
    with pytest.raises(ValueError, match=level):
        sharing.set_access(conv_id, OWNER, level)
    assert state(conv_id)[0] == access.SHARED


@pytest.mark.parametrize("way", WAYS)
def test_whoever_writes_in_an_open_conversation_becomes_a_member_and_keeps_writing_once_it_is_closed(client, way):
    conv_id = conversation(access.OPEN, slack=way.startswith("slack"))

    assert write(client, way, conv_id, OTHER)

    assert rows(conv_id) == [(OTHER, OTHER)]
    sharing.set_access(conv_id, OWNER, access.SHARED)
    assert access.can_write(store.get_conversation(conv_id, include_messages=False), OTHER)
    assert send(client, conv_id, OTHER, "encore", queue=True).status_code == 200
    assert state(conv_id) == (access.SHARED, {OTHER})


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("level", [access.SHARED, access.OPEN])
def test_the_owner_is_never_a_row_of_the_table_however_she_writes(client, way, level):
    conv_id = conversation(level, slack=way.startswith("slack"))

    assert write(client, way, conv_id, OWNER)

    assert rows(conv_id) == []


@pytest.mark.parametrize("way", WAYS)
def test_whoever_is_refused_to_write_does_not_become_a_member(client, way):
    conv_id = conversation(access.SHARED, slack=way.startswith("slack"))

    assert not write(client, way, conv_id, OTHER)

    assert rows(conv_id) == []


@pytest.mark.parametrize("level, again", [(access.OPEN, [(GUEST, GUEST)]), (access.SHARED, [])])
def test_a_removed_member_who_writes_again_is_a_member_again_only_while_the_conversation_is_open(client, level, again):
    conv_id = conversation(level, GUEST)
    sharing.remove_member(conv_id, OWNER, GUEST)

    status = send(client, conv_id, GUEST).status_code

    assert status == (200 if again else 403)
    assert rows(conv_id) == again


def test_a_member_who_leaves_has_the_whole_page_reloaded_and_no_longer_writes(client):
    conv_id = conversation(access.SHARED, GUEST, NEWCOMER)

    r = client.request("DELETE", API.format(conv_id) + "/membership", **signed_in(GUEST))

    assert (r.status_code, r.headers["HX-Refresh"]) == (200, "true")
    panel = client.get(API.format(conv_id) + "/sharing", **signed_in(GUEST)).text
    assert shown_members(panel) == [OWNER, NEWCOMER]
    assert 'id="convShareLeave"' not in panel
    assert rows(conv_id) == [(NEWCOMER, OWNER)]
    assert send(client, conv_id, GUEST).status_code == 403


def test_a_member_who_leaves_a_restricted_conversation_is_told_to_reload_the_page_they_no_longer_read(client):
    conv_id = conversation(access.RESTRICTED, GUEST)

    r = client.request("DELETE", API.format(conv_id) + "/membership", **signed_in(GUEST))

    assert rows(conv_id) == []
    assert r.headers.get("HX-Refresh") == "true"
    assert client.get(API.format(conv_id) + "/sharing", **signed_in(GUEST)).status_code == 403


def test_gestures_given_a_session_are_undone_together_when_its_transaction_is():
    conv_id = conversation(access.SHARED, GUEST, OTHER)

    with get_db() as session:
        sharing.add_member(conv_id, OWNER, NEWCOMER, session=session)
        sharing.remove_member(conv_id, OWNER, GUEST, session=session)
        sharing.leave(conv_id, OTHER, session=session)
        sharing.set_access(conv_id, OWNER, access.OPEN, session=session)
        session.rollback()

    assert state(conv_id) == (access.SHARED, {GUEST, OTHER})
    assert [kind for kind, _ in lines(conv_id) if kind in ("member_joined", "member_left")] == ["member_joined"] * 2


def test_a_conversation_made_private_in_a_given_session_leaves_the_purge_to_whoever_commits_it(mocker):
    conv_id = conversation(access.SHARED)
    forget = mocker.patch.object(sharing, "forget_elsewhere")

    with get_db() as session:
        sharing.set_access(conv_id, OWNER, access.RESTRICTED, session=session)
        session.rollback()
    sharing.set_access(conv_id, OWNER, access.RESTRICTED)

    forget.assert_called_once_with(conv_id)


def test_a_copy_takes_no_member_with_it_and_leaves_those_of_the_original(client):
    conv_id = conversation(access.OPEN, GUEST)
    send(client, conv_id, NEWCOMER)

    copy = client.post(API.format(conv_id) + "/fork", **signed_in(OTHER)).json()["id"]

    assert store.get_conversation(copy).user_id == OTHER
    assert rows(copy) == []
    assert rows(conv_id) == [(GUEST, OWNER), (NEWCOMER, NEWCOMER)]
    assert lines(conv_id) == [("member_joined", GUEST), ("member_joined", NEWCOMER), ("user", NEWCOMER)]
    assert lines(copy) == [("user", NEWCOMER)]


def by_the_panel(client, conv_id: str) -> None:
    sharing.add_member(conv_id, OWNER, GUEST)


def by_a_mention(client, conv_id: str) -> None:
    send(client, conv_id, OWNER, "avec @Bob ?")


def by_writing(client, conv_id: str) -> None:
    send(client, conv_id, GUEST)


def by_queueing(client, conv_id: str) -> None:
    store.start_turn(conv_id, "q0", OWNER)
    send(client, conv_id, GUEST, queue=True)


JOINED = ("member_joined", GUEST)


@pytest.mark.parametrize(
    "join, kept",
    [
        (by_the_panel, [JOINED]),
        (by_a_mention, [("user", OWNER), JOINED]),
        pytest.param(by_writing, [JOINED, ("user", GUEST)], id="by writing: the line comes before the message"),
        (by_queueing, [("user", OWNER), JOINED]),
    ],
)
def test_the_thread_keeps_a_line_for_whoever_joins_whichever_way(client, join, kept):
    conv_id = conversation(access.OPEN)

    join(client, conv_id)

    assert lines(conv_id) == kept
    assert store.get_conversation(conv_id).messages[kept.index(JOINED)].content == GUEST


@pytest.mark.parametrize(
    "join, way_out, by",
    [
        pytest.param(by_the_panel, "/members/" + GUEST, OWNER, id="removed"),
        pytest.param(by_a_mention, "/members/" + GUEST, OWNER, id="undone after a mention"),
        pytest.param(by_the_panel, "/membership", GUEST, id="left"),
    ],
)
def test_the_thread_keeps_a_line_for_whoever_stops_being_a_member(client, join, way_out, by):
    conv_id = conversation()
    join(client, conv_id)

    client.request("DELETE", API.format(conv_id) + way_out, **signed_in(by))

    assert lines(conv_id)[-2:] == [JOINED, ("member_left", GUEST)]


def queued_by_guest(conv_id: str, slack: bool = False) -> str:
    """Bob met un message en attente derrière le tour de la propriétaire ; rend l'identifiant de l'entrée."""
    if not store.get_conversation(conv_id, include_messages=False).needs_response:
        store.start_turn(conv_id, "q0", OWNER, from_slack=slack)
    store.queue_message(conv_id, "de Bob", GUEST, **({"slack": "{}", "slack_user": "U2"} if slack else {}))
    return store.pending_messages(conv_id)[-1]["id"]


def taken_back(client, conv_id: str, entry_id: str) -> None:
    client.delete(API.format(conv_id) + f"/queue/{entry_id}", **signed_in(GUEST))


def given_back_then_taken(client, conv_id: str, entry_id: str) -> None:
    store.close_turn(conv_id, FAILED)
    client.post(API.format(conv_id) + "/queue/returned/ack", json={"ids": [entry_id]}, **signed_in(GUEST))


def given_back_to_slack(client, conv_id: str, entry_id: str) -> None:
    store.close_turn(conv_id, FAILED)
    store.take_queued(conv_id, entry_id)


@pytest.mark.parametrize("withdraw", [taken_back, given_back_then_taken, given_back_to_slack])
def test_whoever_withdraws_the_only_message_that_made_them_a_member_is_one_no_longer_nor_said_to_have_joined(
    client, withdraw
):
    conv_id = conversation(access.OPEN, slack=withdraw is given_back_to_slack)

    withdraw(client, conv_id, queued_by_guest(conv_id, slack=withdraw is given_back_to_slack))

    assert (rows(conv_id), JOINED in lines(conv_id)) == ([], False)
    assert sharing.shared_with(GUEST, 10) == []


@pytest.mark.parametrize(
    "before",
    [
        pytest.param(lambda client, conv_id: send(client, conv_id, GUEST), id="wrote before"),
        pytest.param(lambda client, conv_id: sharing.add_member(conv_id, OWNER, GUEST), id="added by the owner"),
        pytest.param(lambda client, conv_id: queued_by_guest(conv_id), id="another message waiting"),
    ],
)
def test_withdrawing_a_message_leaves_a_member_who_wrote_was_added_or_still_has_one_waiting(client, before):
    conv_id = conversation(access.OPEN)
    before(client, conv_id)

    taken_back(client, conv_id, queued_by_guest(conv_id))

    assert [email for email, _ in rows(conv_id)] == [GUEST]
    assert lines(conv_id).count(JOINED) == 1


def test_no_line_is_written_for_who_was_a_member_already_for_the_owner_or_for_who_was_not_a_member(client):
    conv_id = conversation(access.OPEN, GUEST)

    sharing.add_member(conv_id, OWNER, GUEST)
    sharing.add_member(conv_id, OWNER, OWNER)
    send(client, conv_id, GUEST, "avec @Bob ?")
    send_when_free(client, conv_id, "et @Bob ?")
    sharing.remove_member(conv_id, OWNER, OTHER)

    assert lines(conv_id) == [JOINED, ("user", GUEST), ("user", OWNER)]


def test_the_page_tells_its_reader_who_joined_and_who_is_gone_by_name_or_else_by_the_start_of_the_address(client):
    person("sacha@example.com")
    conv_id = conversation(access.SHARED, GUEST, "sacha@example.com")
    sharing.remove_member(conv_id, OWNER, GUEST)

    page = client.get(f"/c/{conv_id}", **signed_in(OTHER)).text

    said = re.findall(r'<div class="event-block event-member_\w+"[^>]*><span>([^<]+)</span>', page)
    assert said == [
        "Bob Durand a rejoint la conversation.",
        "sacha a rejoint la conversation.",
        "Bob Durand ne fait plus partie de la conversation.",
    ]


def test_an_open_page_gets_the_line_from_the_next_stream_it_opens(client):
    conv_id = conversation()
    send(client, conv_id, OWNER)
    store.close_turn(conv_id, FAILED)
    held = store.get_conversation(conv_id).messages[-1].id
    sharing.add_member(conv_id, OWNER, GUEST)

    shown = Live(conv_id, held, OTHER).look(False)

    assert [(b["kind"], str(b["html"])) for b in shown["blocks"]] == [
        ("member_joined", "<span>Bob Durand a rejoint la conversation.</span>")
    ]


def test_the_engine_is_given_no_line_and_the_first_question_after_one_is_still_the_first(client, outside, mocker):
    title = mocker.patch("web.routes.conversations.generate_conversation_title")
    conv_id = conversation(access.OPEN, GUEST)

    send(client, conv_id, OWNER, "une question")
    store.add_message(conv_id, "assistant", "une réponse")
    store.close_turn(conv_id, FAILED)
    first = outside.submit.await_args.args
    send(client, conv_id, OTHER, "une autre")
    store.close_turn(conv_id, FAILED)
    client.post(API.format(conv_id) + "/relaunch", **signed_in(ADMIN))

    assert [kind for kind, _ in lines(conv_id)] == ["member_joined", "user", "assistant", "member_joined", "user"]
    title.assert_called_once_with("une question", conv_id)
    assert (first[2], outside.submit.await_args.args[2]) == ("une question", "une autre")
    assert build_catchup(store.get_messages_since(conv_id, 0)) == [
        {"role": "user", "content": "une question"},
        {"role": "assistant", "content": "une réponse"},
        {"role": "user", "content": "une autre"},
    ]
    assert store.get_conversation(conv_id).title == "une question"


def test_a_copy_resumes_its_engine_from_the_message_before_a_line_the_original_had_seen_through(client, mocker):
    mocker.patch("web.stores.conversations.session_sync.copy_session", return_value=True)
    conv_id = conversation(access.OPEN)
    send(client, conv_id, OWNER)
    store.close_turn(conv_id, FAILED)
    send(client, conv_id, GUEST)
    line = store.get_conversation(conv_id).messages[1]
    store.update_conversation(conv_id, session_id="sess-src")
    store.set_engine_state(conv_id, "cli", session_id="sess-src", seen_through=line.id)

    copy = store.fork_conversation(conv_id, OTHER)

    assert (line.type, [m.type for m in copy.messages]) == ("member_joined", ["user", "user"])
    assert store.get_engine_state(copy.id, "cli")["seen_through"] == copy.messages[0].id


@pytest.mark.parametrize("asked, offered", [(True, True), (False, False)])
def test_an_admin_is_offered_the_relaunch_of_a_question_left_unanswered_even_when_a_line_follows_it(
    client, asked, offered
):
    conv_id = conversation()
    if asked:
        send(client, conv_id, OWNER, "sans réponse, avec @Bob")
        store.close_turn(conv_id, FAILED)
    sharing.add_member(conv_id, OWNER, NEWCOMER)
    sharing.remove_member(conv_id, OWNER, NEWCOMER)

    page = client.get(f"/c/{conv_id}", **signed_in(ADMIN)).text

    assert lines(conv_id)[-1] == ("member_left", NEWCOMER)
    assert ('id="relaunchBtn"' in page) == offered


def test_deleting_a_conversation_removes_its_members(client):
    conv_id, kept = conversation(access.SHARED, GUEST, NEWCOMER), conversation(access.SHARED, GUEST)

    assert client.request("DELETE", API.format(conv_id), **signed_in(OWNER)).status_code == 200

    assert rows(conv_id) == []
    assert rows(kept) == [(GUEST, OWNER)]
    assert sharing.shared_with(GUEST, limit=5) == [{"id": kept, "title": None}]


@pytest.mark.parametrize(
    "content, added",
    [
        ("avec @Zoe et @bob, qu'en dites-vous ?", [GUEST, ZOE]),
        ("@zoé ?", [ZOE]),
        ("@ZOE.", [ZOE]),
        ("@Camille ?", []),
        ("@camille.martin ?", [CAMILLE_M]),
        ("@Camille.Roux, @camille.martin", [CAMILLE_M, CAMILLE_R]),
        ("@zoe.leroy ?", []),
        ("@inconnu ?", []),
        ("écrire à contact@zoe ou à zoe.leroy@example.com", []),
        ("@alice se parle", []),
        ("@dan déjà là", []),
        ("personne", []),
    ],
)
def test_the_owner_adds_whoever_her_message_names_by_their_only_handle(client, content, added):
    conv_id = conversation(access.SHARED, NEWCOMER)

    r = send(client, conv_id, OWNER, content)

    assert r.status_code == 200
    assert sorted(r.json()["added"], key=lambda p: p["email"]) == [{"email": e, "name": NAMES[e]} for e in added]
    assert sorted(rows(conv_id)) == sorted([(NEWCOMER, OWNER), *((email, OWNER) for email in added)])


def test_a_name_with_no_ascii_form_is_reached_by_the_address_not_by_any_word_without_one(client):
    person("li.wei@example.com", "李伟 Wei")
    conv_id = conversation()

    assert send(client, conv_id, OWNER, "@日本 ?").json()["added"] == []
    assert send_when_free(client, conv_id, "@li.wei ?") == [{"email": "li.wei@example.com", "name": "李伟 Wei"}]


def test_a_message_that_waits_adds_whoever_it_names_as_soon_as_it_is_queued(client):
    conv_id = conversation()
    store.start_turn(conv_id, "q0")

    r = send(client, conv_id, OWNER, "et @Zoe ?", queue=True)

    assert (r.json()["status"], r.json()["added"]) == ("queued", [{"email": ZOE, "name": "Zoé Leroy"}])
    assert rows(conv_id) == [(ZOE, OWNER)]


@pytest.mark.parametrize("queue", [False, True], ids=["started", "queued"])
def test_a_message_already_taken_is_not_given_back_when_adding_the_people_it_names_fails(client, mocker, queue):
    conv_id = conversation()
    if queue:
        store.start_turn(conv_id, "q0")
    mocker.patch.object(sharing, "add_mentioned", side_effect=OperationalError("INSERT", {}, OSError("base perdue")))

    r = send(client, conv_id, OWNER, "et @Zoe ?", queue=queue)

    assert (r.status_code, r.json()["status"], r.json()["added"]) == (200, "queued" if queue else "started", [])
    conv = store.get_conversation(conv_id)
    taken = [m.content for m in conv.messages if m.type == "user"] + [e["content"] for e in conv.pending_messages]
    assert (taken, conv.needs_response) == ([*(["q0"] if queue else []), "et @Zoe ?"], True)


@pytest.mark.parametrize("writer, queue", [(GUEST, False), (GUEST, True), (OTHER, False), (ADMIN, True)])
def test_a_name_in_the_message_of_anyone_but_the_owner_adds_nobody(client, writer, queue):
    conv_id = conversation(access.OPEN, GUEST)
    if queue:
        store.start_turn(conv_id, "q0")

    r = send(client, conv_id, writer, "avec @Zoe ?", queue=queue)

    assert (r.status_code, r.json()["added"]) == (200, [])
    assert sharing.add_mentioned(conv_id, writer, "avec @Zoe ?") == []
    assert state(conv_id)[1] == {GUEST, writer}


def test_a_message_naming_a_job_and_a_person_adds_the_person_and_still_carries_the_context_of_the_job(
    client, outside, mocker
):
    mocker.patch("lib.job_mentions.agent_slug", return_value=None)
    jobs = mocker.patch("lib.job_mentions.jobs")
    jobs.list_pipelines.return_value = [{"id": PIPELINE_ID, "name": "veille-dora", "system_prompt": "Analyse Dora."}]
    jobs.list_runs.return_value = []
    conv_id = conversation()
    content = "@Zoe regarde ce que donne @veille-dora"

    r = send(client, conv_id, OWNER, content)

    assert r.json()["added"] == [{"email": ZOE, "name": "Zoé Leroy"}]
    prompt = outside.submit.await_args.args[2]
    assert PIPELINE_ID in prompt
    assert "Analyse Dora." in prompt
    assert prompt.endswith(content)
    assert [m.content for m in store.get_conversation(conv_id).messages] == [content, ZOE]


@pytest.mark.parametrize(
    "url, known, added",
    [
        pytest.param(JOBS_URL, lambda: [{"id": PIPELINE_ID, "name": "zoe"}], [], id="a job bears the word"),
        pytest.param(JOBS_URL, httpx.ConnectError("injoignable"), [], id="jobs unreachable"),
        pytest.param(
            "",
            AssertionError("no call without a jobs service"),
            [{"email": ZOE, "name": "Zoé Leroy"}],
            id="no jobs service",
        ),
    ],
)
def test_a_word_that_names_a_job_names_the_job_and_adds_nobody(client, mocker, url, known, added):
    mocker.patch("web.config.AUTOMETA_JOBS_URL", url)
    mocker.patch("lib.job_mentions.jobs").list_pipelines.side_effect = known
    conv_id = conversation()
    store.start_turn(conv_id, "q0")

    assert send(client, conv_id, OWNER, "et @Zoe ?").json()["added"] == added
    assert [email for email, _ in rows(conv_id)] == [p["email"] for p in added]


@pytest.mark.parametrize(
    "query, found",
    [
        ("zo", {ZOE}),
        ("ZOÉ", {ZOE}),
        ("leroy", {ZOE}),
        ("  cam ", {CAMILLE_M, CAMILLE_R}),
        ("camille.r", {CAMILLE_R}),
        ("roux", {CAMILLE_R, NEWCOMER}),
        ("martin", {CAMILLE_M}),
        ("camille ro", {CAMILLE_R}),
        ("roux cam", {CAMILLE_R}),
        ("camille dupont", set()),
        ("ali", set()),
        ("alice@example.com", set()),
        ("oux", set()),
        ("", set()),
        ("   ", set()),
    ],
)
def test_people_are_found_by_the_start_of_any_word_of_their_name_or_of_their_address_never_the_asker(
    client, query, found
):
    r = client.get("/api/users", params={"q": query}, **signed_in(OWNER))

    assert r.status_code == 200
    assert {p["email"] for p in r.json()["users"]} == found


def test_a_person_is_named_by_their_first_name_when_alone_to_bear_it_and_by_the_start_of_their_address_otherwise(
    client,
):
    person("erin@example.com")
    person("jean+test@example.com")
    person("jean.petit@example.com", "Jean-Marc Petit")

    found = [
        p
        for query in ("e", "j", "cam", "zo")
        for p in client.get("/api/users", params={"q": query}, **signed_in(OWNER)).json()["users"]
    ]

    assert {p["email"]: (p["name"], p["handle"]) for p in found} == {
        "erin@example.com": ("erin", "erin"),
        "jean+test@example.com": ("jean+test", None),
        "jean.petit@example.com": ("Jean-Marc Petit", "Jean-Marc"),
        CAMILLE_M: ("Camille Martin", "camille.martin"),
        CAMILLE_R: ("Camille Roux", "camille.roux"),
        ZOE: ("Zoé Leroy", "Zoé"),
    }


def listed_titles(client, email: str, **params) -> list[str]:
    page = client.get("/conversations", params={"show": "shared", **params}, **signed_in(email))
    assert page.status_code == 200
    return re.findall(r'class="conv-item-title">([^<]*)<', page.text)


def titled(title: str, owner: str, *guests: str) -> str:
    conv_id = store.create_conversation(user_id=owner).id
    store.update_conversation(conv_id, title=title)
    for guest in guests:
        sharing.add_member(conv_id, owner, guest)
    return conv_id


@pytest.mark.parametrize("params, titles", [({}, ["Invitée ailleurs", "Invitée ici"]), ({"q": "ici"}, ["Invitée ici"])])
def test_shared_with_me_lists_the_conversations_of_others_i_am_a_member_of(client, params, titles):
    titled("Invitée ici", OWNER, GUEST)
    titled("Invitée ailleurs", OTHER, GUEST, NEWCOMER)
    titled("La mienne ici", GUEST, OWNER)
    titled("Sans moi ici", OWNER, NEWCOMER)

    assert sorted(listed_titles(client, GUEST, **params)) == titles
    assert sorted(c.title for c in store.list_conversations(member=GUEST)) == ["Invitée ailleurs", "Invitée ici"]


def test_the_sidebar_shows_shared_with_me_only_to_who_is_a_member_of_someone_else_s_conversation(client):
    conv_id = titled("Invitée ici", OWNER, GUEST)

    pages = {email: client.get("/conversations", **signed_in(email)).text for email in (OWNER, GUEST, OTHER)}

    shared = {email: re.search(r'<ul[^>]*id="sidebar-shared".*?</ul>', page, re.S) for email, page in pages.items()}
    assert (shared[OWNER], shared[OTHER]) == (None, None)
    assert f'href="/c/{conv_id}"' in shared[GUEST].group()
    assert "Invitée ici" in shared[GUEST].group()


def test_the_sidebar_stops_showing_a_conversation_to_who_left_it(client):
    conv_id = titled("Invitée ici", OWNER, GUEST)

    sharing.leave(conv_id, GUEST)

    assert 'id="sidebar-shared"' not in client.get("/conversations", **signed_in(GUEST)).text
    assert listed_titles(client, GUEST) == []


@pytest.mark.parametrize(
    "level, guests, count",
    [
        (access.SHARED, (), None),
        (access.SHARED, (GUEST,), "2"),
        (access.SHARED, (GUEST, NEWCOMER), "3"),
        (access.RESTRICTED, (GUEST,), "2"),
        (access.OPEN, (), None),
        (access.OPEN, (GUEST, NEWCOMER), None),
    ],
)
def test_the_button_counts_who_writes_only_when_they_are_several_and_the_conversation_is_not_open(
    client, level, guests, count
):
    conv_id = conversation(level, *guests)

    html = fragment(client, conv_id, OWNER)

    shown = re.search(r'id="convShareCount"[^>]*>\D*(\d+)', html)
    assert (shown and shown.group(1)) == count
    assert re.search(rf'id="convShareBtn"[^>]*data-access="{level}"', html)
    assert shown_members(html) == [OWNER, *guests]


@pytest.mark.parametrize(
    "reader, sets, removes, leaves",
    [(OWNER, True, 2, False), (GUEST, False, 0, True), (OTHER, False, 0, False), (ADMIN, False, 0, False)],
)
def test_the_panel_gives_its_controls_to_the_owner_and_only_a_way_out_to_a_member(
    client, reader, sets, removes, leaves
):
    conv_id = conversation(access.SHARED, GUEST, NEWCOMER)

    html = fragment(client, conv_id, reader)

    assert ('id="convShareAdd"' in html) is sets
    assert (re.search(r'<fieldset class="conv-share-levels"\s+disabled', html) is None) is sets
    assert html.count("conv-share-remove") == removes
    assert html.count('id="convShareLeave"') == leaves
    assert shown_members(html) == [OWNER, GUEST, NEWCOMER]
    assert 'id="convShareLink"' in html
    assert html.count("(vous)") == (reader in (OWNER, GUEST))


def test_the_page_lets_only_the_owner_or_whoever_starts_a_conversation_name_people_in_a_message(client):
    conv_id = conversation(access.OPEN, GUEST)

    pages = {email: client.get(f"/c/{conv_id}", **signed_in(email)).text for email in (OWNER, GUEST, OTHER)}
    new = client.get("/explorations/new", **signed_in(GUEST), follow_redirects=True).text

    assert {email: "data-mention-people" in page for email, page in pages.items()} == {
        OWNER: True,
        GUEST: False,
        OTHER: False,
    }
    assert 'id="chatInput"' in new
    assert "data-mention-people" in new


def someone(name: str) -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@example.com"


def first_message(conv_id: str, author: str) -> datetime:
    with get_db() as session:
        return session.scalar(
            select(func.min(Message.timestamp)).where(
                Message.conversation_id == conv_id, Message.author_email == author
            )
        )


def backfill() -> None:
    """Rejoue la reprise de la migration sur une base où personne n'est encore membre de rien."""
    spec = importlib.util.spec_from_file_location("members_migration", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with get_db() as session:
        session.query(ConversationMember).delete()
        session.execute(text(migration.WROTE_IN_AN_OPEN_ONE))


def test_the_backfill_makes_members_of_who_wrote_in_a_conversation_open_today_since_their_first_message():
    alice, bob, chloe, dan = someone("Alice"), someone("bob"), someone("chloe"), someone("dan")
    opened = store.create_conversation(user_id=alice).id
    store.update_conversation(opened, access=access.OPEN)
    for author in (alice, bob, bob):
        store.start_turn(opened, "une question", author)
        store.add_message(opened, "assistant", "réponse")
        store.close_turn(opened, FAILED)
    closed = store.create_conversation(user_id=alice).id
    store.update_conversation(closed, access=access.OPEN)
    store.start_turn(closed, "de Bob, quand elle était ouverte", bob)
    store.close_turn(closed, FAILED)
    store.update_conversation(closed, access=access.SHARED)
    copy = store.fork_conversation(opened, chloe).id
    store.update_conversation(copy, access=access.OPEN)
    for author in (chloe, dan):
        store.start_turn(copy, "dans la copie", author)
        store.close_turn(copy, FAILED)

    backfill()

    member = ConversationMember
    with get_db() as session:
        found = session.execute(
            select(member.conversation_id, member.email, member.added_by, member.added_at).where(
                member.conversation_id.in_([opened, closed, copy])
            )
        ).all()
    assert sorted(tuple(row) for row in found) == sorted([
        (opened, bob, bob, first_message(opened, bob)),
        (copy, dan, dan, first_message(copy, dan)),
    ])
