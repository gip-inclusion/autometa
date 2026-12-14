"""Private conversations and Slack: where a request is made, who becomes a member, what Slack is no longer told."""

import json

import pytest
from slack_sdk.errors import SlackClientError
from sqlalchemy import select

from tests.identity import signed_in
from tests.module_copy import module_copy
from tests.slack_ask_fakes import BASE, BOT, CHANNEL, OWNER, PEOPLE, instance, refused, reply, slack
from tests.test_slack_ask_follow import answered, followed, started
from tests.test_slack_ask_mention import EVENT
from tests.test_slack_dashboards import dashboard
from tests.test_slack_dashboards import known as known_dashboard
from tests.test_slack_listener import SHORT, conversation, link_shared, refresh_click
from web import access, config, sharing, slack_ask, slack_dashboards, slack_listener, users
from web.database import store
from web.db import get_db
from web.models import Conversation, ConversationMember, User
from web.stores.conversations import FROM_CHANNEL as FROM_CHANNEL_LINE
from web.stores.conversations import MEMBER_LINES
from web.stores.turns import FAILED

LOUIS, NOA, ADMIN = "louis@inclusion.gouv.fr", "noa@inclusion.gouv.fr", "admin@inclusion.gouv.fr"
PUBLIC = {"is_channel": True, "is_private": False}
PRIVATE = {"is_channel": True, "is_private": True}
EVERYONE = ["U1", "U2", "U3", "U4", "U5", "U6", "U7", "U8", "U9", "U10", BOT]
WITHHELD = "La réponse est dans Autometa, réservée aux membres de la conversation."
FROM_CHANNEL = "Ajoutés depuis le canal Slack à la création."


@pytest.fixture(autouse=True)
def heard(request, mocker):
    """Hors intégration, une personne apprise sans être venue n'est pas écrite : la table users demande une base."""
    if not request.node.get_closest_marker("integration"):
        return mocker.patch("web.users.heard_of")


@pytest.fixture(autouse=True)
def world(mocker, monkeypatch):
    mocker.patch.dict(PEOPLE, {"U10": {"real_name": "Sans adresse", "profile": {}}})
    return instance(mocker, monkeypatch)


def asked_in(mocker, world, members=(), event=None, info=PRIVATE):
    """A request in a channel that Slack describes with `info` and whose members it lists."""
    web = slack(mocker, [reply("U2", "avant", "1700000000.000100")], info)
    web.conversations_members.return_value = {"members": list(members)}
    conv_id, _, _ = slack_ask.begin(web, event or EVENT)
    return web, world.store.get_conversation(conv_id)


@pytest.mark.parametrize(
    ("hint", "info", "expected"),
    [
        ("im", PUBLIC, "direct"),
        ("mpim", PUBLIC, "direct"),
        ("group", PUBLIC, "private"),
        ("channel", PUBLIC, "public"),
        (None, PUBLIC, "public"),
        (None, PRIVATE, "private"),
        ("channel", PRIVATE, "private"),
        (None, {"is_group": True}, "private"),
        (None, {"is_im": True}, "direct"),
        (None, {"is_mpim": True, "is_group": True, "is_private": True}, "direct"),
        (None, PUBLIC | {"is_ext_shared": True}, "shared"),
        (None, PUBLIC | {"is_org_shared": True}, "shared"),
        ("channel", PUBLIC | {"is_pending_ext_shared": True}, "shared"),
        (None, PRIVATE | {"is_ext_shared": True}, "private"),
        (None, {}, "unknown"),
        (None, "missing_scope", "unknown"),
        ("channel", "channel_not_found", "unknown"),
    ],
)
def test_a_request_is_placed_by_what_slack_says_of_its_channel_and_unknown_in_doubt(mocker, hint, info, expected):
    web = slack(mocker, info=info if isinstance(info, dict) else None)
    if isinstance(info, str):
        web.conversations_info.side_effect = refused(mocker, info)
    elif not info:
        web.conversations_info.return_value = {"channel": {}}

    assert slack_ask.place(web, CHANNEL, hint) == expected


@pytest.mark.parametrize("info", [PUBLIC, PUBLIC | {"is_ext_shared": True}], ids=["ours alone", "shared outside"])
def test_a_request_in_a_public_channel_opens_a_conversation_open_to_all_with_no_members(mocker, world, info):
    web, conv = asked_in(mocker, world, EVERYONE, info=info)

    assert (conv.access, conv.user_id, conv.members) == (access.OPEN, OWNER, [])
    web.conversations_members.assert_not_called()


@pytest.mark.parametrize("channel", ["D0123456789", "U0123456789"])
def test_a_direct_message_is_known_by_its_id_without_asking_slack(mocker, channel):
    web = slack(mocker)

    assert slack_ask.place(web, channel, None) == "direct"
    web.conversations_info.assert_not_called()


@pytest.mark.parametrize("event", [EVENT, EVENT | {"channel_type": "group"}], ids=["by info", "by hint"])
def test_a_request_in_a_private_channel_opens_a_private_conversation_of_those_admitted_who_see_the_channel(
    mocker, world, seen, heard, event
):
    invited = mocker.spy(world.store, "invite_at_creation")

    web, conv = asked_in(mocker, world, EVERYONE, event)

    assert (conv.access, conv.user_id, conv.needs_response) == (access.RESTRICTED, OWNER, True)
    assert conv.members == [LOUIS, NOA, ADMIN]
    assert invited.call_args.args[2] == OWNER
    assert {call.args for call in seen.call_args_list} == {(OWNER, "Camille Martin", "U1")}
    assert {call.args for call in heard.call_args_list} == {
        (OWNER, "Camille Martin", "U1"),
        (LOUIS, "Louis", "U2"),
        (NOA, "Noa", "U5"),
        (ADMIN, "Admin", "U6"),
    }
    web.conversations_members.assert_called_once()
    web.conversations_replies.assert_not_called()


def test_the_members_of_a_private_channel_are_taken_page_after_page(mocker, world):
    web = slack(mocker, info=PRIVATE)
    web.conversations_members.side_effect = [
        {"members": ["U1", "U2"], "response_metadata": {"next_cursor": "next"}},
        {"members": ["U5"], "response_metadata": {"next_cursor": ""}},
    ]

    conv_id, _, _ = slack_ask.begin(web, EVENT)

    assert [call.kwargs["cursor"] for call in web.conversations_members.call_args_list] == [None, "next"]
    assert world.store.get_conversation(conv_id).members == [LOUIS, NOA]


def test_a_member_of_a_private_channel_slack_rate_limits_is_read_again_after_the_wait_it_asks(mocker, world):
    web = slack(mocker, info=PRIVATE)
    web.conversations_members.return_value = {"members": ["U2", "U5"]}
    told, limited = web.users_info.side_effect, [refused(mocker, "ratelimited", retry_after="30")]

    def users_info(user):
        if user == "U5" and limited:
            raise limited.pop()
        return told(user)

    web.users_info.side_effect = users_info

    conv_id, _, _ = slack_ask.begin(web, EVENT)

    assert world.store.get_conversation(conv_id).members == [LOUIS, NOA]
    slack_ask.time.sleep.assert_called_once_with(30)


@pytest.mark.parametrize(
    ("listing", "members"),
    [("missing_scope", []), ("not_in_channel", []), (["U2", "U9", "U5"], [LOUIS, NOA])],
    ids=["no scope to list", "bot not in the channel", "one person unknown to Slack"],
)
def test_a_private_channel_slack_does_not_fully_tell_of_still_gets_its_private_conversation_and_its_answer(
    mocker, world, listing, members
):
    web = slack(mocker, info=PRIVATE)
    if isinstance(listing, str):
        web.conversations_members.side_effect = refused(mocker, listing)
    else:
        web.conversations_members.return_value = {"members": listing}

    conv_id, asked, email = slack_ask.begin(web, EVENT)

    conv = world.store.get_conversation(conv_id)
    assert (conv.access, conv.user_id, conv.members) == (access.RESTRICTED, OWNER, members)
    assert (asked, email, conv.needs_response) == ("combien de candidatures ?", OWNER, True)
    assert web.chat_postMessage.call_args.kwargs["text"] == "Autometa regarde…"


@pytest.mark.parametrize(
    ("hint", "info"),
    [("im", PUBLIC), ("mpim", PUBLIC), (None, {"is_im": True}), (None, {"is_mpim": True}), (None, "channel_not_found")],
    ids=["direct message", "group message", "direct by info", "group by info", "Slack will not say"],
)
def test_a_request_in_a_direct_or_group_message_opens_a_private_conversation_of_the_asker_alone(
    mocker, world, hint, info
):
    web = slack(mocker, [reply("U2", "avant", "1700000000.000100")], info if isinstance(info, dict) else None)
    web.conversations_members.return_value = {"members": EVERYONE}
    if isinstance(info, str):
        web.conversations_info.side_effect = refused(mocker, info)

    conv_id, _, _ = slack_ask.begin(web, EVENT | {"channel_type": hint})

    conv = world.store.get_conversation(conv_id)
    assert (conv.access, conv.user_id, conv.members) == (access.RESTRICTED, OWNER, [])
    web.conversations_members.assert_not_called()
    web.conversations_replies.assert_not_called()


def test_a_later_request_in_the_thread_is_taken_from_a_member_and_refused_to_who_joined_the_channel_since(
    mocker, world
):
    web, conv = asked_in(mocker, world, ["U1", "U2", "U5"])
    world.store.close_turn(conv.id, FAILED)
    web.conversations_members.return_value = {"members": ["U1", "U2", "U5", "U6"]}

    newcomer = slack_ask.begin(web, EVENT | {"user": "U6", "ts": "1700000400.000100"})
    member = slack_ask.begin(web, EVENT | {"user": "U5", "ts": "1700000500.000100"})

    assert newcomer is None
    whispered = web.chat_postEphemeral.call_args.kwargs
    assert (whispered["user"], whispered["text"]) == ("U6", slack_ask.LOCKED.format(BASE, conv.id))
    assert member[0] == conv.id and member[2] == NOA
    assert world.store.get_conversation(conv.id).members == [LOUIS, NOA]
    web.conversations_members.assert_called_once()


GROUP, DIRECT = {"channel_type": "group"}, {"channel": "D0DIRECT", "channel_type": "im"}


@pytest.mark.parametrize(
    ("where", "taken_back", "info", "withheld"),
    [
        ({}, True, PUBLIC, True),
        ({}, True, PUBLIC | {"is_ext_shared": True}, True),
        ({}, True, "ratelimited", True),
        (GROUP, True, PRIVATE, False),
        (GROUP, True, "missing_scope", True),
        ({}, False, PUBLIC, False),
        (GROUP, False, PRIVATE, False),
        (GROUP, False, "missing_scope", True),
        (GROUP, False, TimeoutError("lu trop tard"), True),
        (GROUP, False, SlackClientError("injoignable"), True),
        (DIRECT, False, "channel_not_found", False),
    ],
    ids=["made private in a public channel", "made private in a channel shared outside"]
    + ["made private in a channel Slack will not describe now", "private channel taken back by its owner"]
    + ["private channel taken back that Slack will not describe", "still open", "born in a private channel"]
    + ["born in a private channel Slack will not describe now", "born in a private channel, Slack too slow"]
    + ["born in a private channel, Slack unreachable", "born in a direct message"],
)
def test_the_answer_of_a_private_conversation_stays_out_of_a_channel_others_read(
    mocker, world, where, taken_back, info, withheld
):
    web, conv_id, _ = started(mocker, world, EVENT | where)
    if taken_back:
        world.store.update_conversation(conv_id, access=access.RESTRICTED, slack_locked=True)
    if isinstance(info, str):
        web.conversations_info.side_effect = refused(mocker, info)
    elif isinstance(info, Exception):
        web.conversations_info.side_effect = info
    else:
        web.conversations_info.return_value = {"channel": info}
    web.conversations_info.reset_mock()

    followed(world, web, conv_id, lambda: answered(world, conv_id, ("assistant", "**42** candidatures.")) or "done:1")

    final = web.chat_update.call_args.kwargs
    said = json.dumps(final["blocks"], ensure_ascii=False)
    assert (final["text"] == WITHHELD, WITHHELD in said, "candidatures" in said) == (withheld, withheld, not withheld)
    assert f"<{BASE}/c/{conv_id}|" in said
    assert world.store.get_conversation(conv_id).slack_message_ts is None
    # Why: Slack is asked what the channel is for a private conversation, unless its id says a direct message.
    assert web.conversations_info.called is (where != DIRECT and (taken_back or where == GROUP))


@pytest.mark.parametrize("info", [PUBLIC, "missing_scope"], ids=["public in fact", "Slack still will not say"])
def test_a_conversation_born_where_slack_would_not_say_the_channel_keeps_its_answer_out_of_the_thread(
    mocker, world, info
):
    web = slack(mocker)
    web.conversations_info.side_effect = refused(mocker, "missing_scope")
    conv_id, _, _ = slack_ask.begin(web, EVENT)
    assert world.store.get_conversation(conv_id).access == access.RESTRICTED
    if isinstance(info, str):
        web.conversations_info.side_effect = refused(mocker, info)
    else:
        web.conversations_info.side_effect, web.conversations_info.return_value = None, {"channel": info}

    followed(world, web, conv_id, lambda: answered(world, conv_id, ("assistant", "**42** candidatures.")) or "done:1")

    final = web.chat_update.call_args.kwargs
    assert final["text"] == WITHHELD
    assert "candidatures" not in json.dumps(final["blocks"], ensure_ascii=False)


def test_a_channel_slack_rate_limits_is_asked_again_after_the_wait_it_asks(mocker):
    web = slack(mocker, info=PUBLIC)
    web.conversations_info.side_effect = [refused(mocker, "ratelimited", retry_after="2"), {"channel": PRIVATE}]
    waited = module_copy(mocker, slack_ask, "time", sleep=mocker.MagicMock()).sleep

    assert slack_ask.place(web, CHANNEL, None) == "private"
    waited.assert_called_once_with(2)


def test_a_channel_slack_keeps_rate_limiting_is_held_unknown_after_one_wait(mocker):
    web = slack(mocker, info=PUBLIC)
    web.conversations_info.side_effect = refused(mocker, "ratelimited", retry_after="45")
    waited = module_copy(mocker, slack_ask, "time", sleep=mocker.MagicMock()).sleep

    assert slack_ask.place(web, CHANNEL, None) == "unknown"
    waited.assert_called_once_with(5)
    assert web.conversations_info.call_count == 2


def shown_in_slack(mocker, level):
    """A conversation of this level, as the listener reads it."""
    mocker.patch.object(config, "BASE_URL", BASE)
    mocker.patch.object(slack_listener.store, "get_thread_messages", return_value=[])
    mocker.patch.object(slack_listener.store, "get_conversation", return_value=conversation(access=level))


@pytest.mark.parametrize("path", [f"/c/{SHORT}", f"/c/{SHORT}/412"], ids=["conversation", "permalink"])
@pytest.mark.parametrize("work_objects", [False, True])
def test_a_link_to_a_private_conversation_gets_a_card_that_only_says_it_is_private(mocker, path, work_objects):
    shown_in_slack(mocker, access.RESTRICTED)
    mocker.patch.object(config, "SLACK_WORK_OBJECTS", work_objects)
    url = BASE + path

    found = slack_listener.cards([url])

    said = json.dumps(found[url]["blocks"], ensure_ascii=False)
    assert found[url]["entity"] is None
    assert len(found[url]["blocks"]) == 1 and ":lock: *Conversation privée*" in said
    assert not [word for word in ("Candidatures", "amille", "2026", "nov.", "Actualiser") if word in said]


def test_slack_is_given_the_same_private_card_for_a_pasted_link_and_for_a_refreshed_one(mocker, monkeypatch):
    shown_in_slack(mocker, access.RESTRICTED)
    monkeypatch.setattr(slack_listener, "allowed", lambda web, request: True)
    monkeypatch.setattr(slack_listener, "refreshed", {})
    url = f"{BASE}/c/{SHORT}"
    client = mocker.MagicMock()

    slack_listener.handle(client, link_shared([url]))
    slack_listener.handle(client, refresh_click(url))

    pasted, refreshed = (call.kwargs["unfurls"][url] for call in client.web_client.chat_unfurl.call_args_list)
    assert pasted == refreshed
    assert "Conversation privée" in json.dumps(pasted, ensure_ascii=False)
    assert "Candidatures" not in json.dumps(pasted, ensure_ascii=False)


def test_a_link_to_a_shared_conversation_keeps_its_card(mocker):
    shown_in_slack(mocker, access.SHARED)
    url = f"{BASE}/c/{SHORT}"

    assert "Candidatures par région" in json.dumps(slack_listener.cards([url])[url], ensure_ascii=False)


@pytest.mark.parametrize(("level", "panes"), [(access.RESTRICTED, 0), (access.SHARED, 2)])
def test_the_details_pane_of_a_private_conversation_says_it_is_not_found(mocker, level, panes):
    shown_in_slack(mocker, level)
    mocker.patch.object(slack_listener.slack_entities, "details", return_value=[])

    assert len(slack_listener.panes(f"{BASE}/c/{SHORT}")) == panes


@pytest.mark.parametrize(("level", "cited"), [(access.RESTRICTED, False), (access.SHARED, True), (access.OPEN, True)])
def test_the_pane_of_a_dashboard_does_not_cite_a_private_conversation_it_came_from(mocker, level, cited):
    mocker.patch.object(config, "BASE_URL", BASE)
    known_dashboard(mocker)
    origin = conversation(title="Budget confidentiel", access=level)
    mocker.patch.object(slack_dashboards.store, "get_conversation", return_value=origin)

    fields = slack_dashboards.pane(dashboard(), None)

    assert ("origin" in [field["key"] for field in fields]) is cited
    assert ("Budget confidentiel" in json.dumps(fields, ensure_ascii=False)) is cited
    assert (f"/c/{SHORT}" in json.dumps(fields, ensure_ascii=False)) is cited


@pytest.fixture
def real_store(mocker, app):
    users.noted.clear()
    mocker.patch.object(slack_ask, "store", store)
    return store


@pytest.mark.integration
def test_members_taken_from_the_channel_are_there_from_the_creation_under_one_line_of_the_thread(
    mocker, real_store, client
):
    web = slack(mocker, info=PRIVATE)
    web.conversations_members.return_value = {"members": EVERYONE}

    conv_id, _, _ = slack_ask.begin(web, EVENT)
    sharing.add_member(conv_id, OWNER, "louis@inclusion.gouv.fr")
    users.seen("zoe@example.org", "Zoé Leroy")
    sharing.add_member(conv_id, OWNER, "zoe@example.org")

    member = ConversationMember
    with get_db() as session:
        created = session.get(Conversation, conv_id).created_at
        rows = session.execute(
            select(member.email, member.added_by, member.added_at == created)
            .where(member.conversation_id == conv_id)
            .order_by(member.added_at, member.email)
        ).all()
        known = dict(session.execute(select(User.email, User.slack_id)).all())
        came = set(session.scalars(select(User.email).where(User.last_seen_at.is_not(None))))
    conv = real_store.get_conversation(conv_id)
    assert (conv.access, conv.user_id) == (access.RESTRICTED, OWNER)
    assert [tuple(row) for row in rows] == [
        (ADMIN, OWNER, True),
        (LOUIS, OWNER, True),
        (NOA, OWNER, True),
        ("zoe@example.org", OWNER, False),
    ]
    assert known == {OWNER: "U1", LOUIS: "U2", NOA: "U5", ADMIN: "U6", "zoe@example.org": None}
    assert came == {OWNER, "zoe@example.org"}
    lines = [m.content for m in conv.messages if m.type in MEMBER_LINES]
    assert lines == [FROM_CHANNEL_LINE, "zoe@example.org"]
    assert {person["email"]: person["from_channel"] for person in sharing.members(conv_id, OWNER)} == {
        OWNER: False,
        ADMIN: True,
        LOUIS: True,
        NOA: True,
        "zoe@example.org": False,
    }


@pytest.mark.integration
def test_the_thread_says_in_one_line_that_the_members_of_the_channel_joined(real_store, client):
    conv_id, _ = real_store.slack_thread_conversation("G0PRIVATE", "1700000000.000100", OWNER, private=True)
    real_store.invite_at_creation(conv_id, [NOA, LOUIS], OWNER)

    page = client.get(f"/c/{conv_id}", headers=signed_in(OWNER)["headers"] | {"Accept": "text/html"})

    assert page.text.count("Les membres du canal Slack ont rejoint la conversation.") == 1
    assert "a rejoint la conversation." not in page.text


@pytest.mark.integration
@pytest.mark.parametrize("from_channel", [True, False])
def test_the_share_panel_says_which_members_came_from_the_slack_channel(real_store, client, from_channel):
    conv_id, _ = real_store.slack_thread_conversation("G0PRIVATE", "1700000000.000100", OWNER, private=True)
    users.seen(NOA, "Noa")
    if from_channel:
        real_store.invite_at_creation(conv_id, [NOA], OWNER)
    else:
        sharing.add_member(conv_id, OWNER, NOA)

    panel = client.get(f"/api/conversations/{conv_id}/sharing", **signed_in(OWNER))

    assert panel.status_code == 200
    assert f'data-member="{NOA}"' in panel.text
    assert (FROM_CHANNEL in panel.text) is from_channel
    assert ("ri-slack-line text-muted" in panel.text) is from_channel
