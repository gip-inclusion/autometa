"""Asking to enter a private conversation: one Slack message to its owner, who is never named to the asker."""

import httpx
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from tests.identity import signed_in
from web import access, sharing, users
from web.database import store
from web.environment import Environment
from web.helpers import new_conv_id

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

OWNER, OWNER_NAME, OWNER_SLACK = "odile.garnier@example.org", "Odile Garnier", "U0OWNER"
ASKER, OTHER, MEMBER, ADMIN = "bob@example.org", "chloe@example.org", "dan@example.org", "boss@example.org"
UNLISTED = "olga.unlisted@example.org"
BASE, TOKEN, TITLE = "https://autometa.example.org", "xoxb-test", "Budget 2027"
SENT, NOT_SENT = "Demande envoyée.", "La demande n'a pas pu être envoyée"


@pytest.fixture(autouse=True)
def slack(mocker, app):
    """A production instance with a bot token, whose Slack takes every message."""
    users.noted.clear()
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])
    mocker.patch("web.config.ENV", Environment.PROD)
    mocker.patch("web.config.SLACK_BOT_TOKEN", TOKEN)
    mocker.patch("web.config.BASE_URL", BASE)
    users.seen(OWNER, OWNER_NAME, OWNER_SLACK)
    post = mocker.patch("web.access_requests.slack.post_message", return_value="1700000000.000100")
    lookup = mocker.patch("web.access_requests.slack.user_id_by_email", return_value=None)
    return mocker.MagicMock(post=post, lookup=lookup)


def conversation(level: str = access.RESTRICTED, owner: str | None = OWNER, title: str = TITLE) -> str:
    conv_id = store.create_conversation(user_id=owner).id
    store.update_conversation(conv_id, access=level, title=title)
    return conv_id


def ask(client, conv_id: str, email: str = ASKER):
    return client.post(f"/api/conversations/{conv_id}/access-requests", **signed_in(email), follow_redirects=False)


def texts(slack) -> list[tuple[str, str]]:
    """Each message Slack was given: to whom, and what it says."""
    assert all(call.args[0] == TOKEN for call in slack.post.call_args_list)
    return [call.args[1:] for call in slack.post.call_args_list]


@pytest.mark.parametrize(
    ("known", "named"),
    [(("Bob Durand", "U0ASKER"), "<@U0ASKER>"), (("Bob Durand", None), "Bob Durand"), (None, "bob")],
    ids=["slack id", "name", "address only"],
)
def test_the_owner_gets_one_message_naming_the_asker_and_the_asker_learns_nothing_of_the_owner(
    client, slack, known, named
):
    conv_id = conversation()
    if known:
        users.seen(ASKER, *known)

    page = ask(client, conv_id)

    [(to, text)] = texts(slack)
    assert to == OWNER_SLACK
    assert text.startswith(f"{named} demande l'accès")
    assert f"« {TITLE} »" in text
    assert f"<{BASE}/c/{conv_id}#partage|" in text
    assert page.status_code == 200
    assert SENT in page.text
    assert not [word for word in ("odile", "garnier", TITLE.lower()) if word in page.text.lower()]
    slack.lookup.assert_not_called()


def test_asking_twice_sends_one_message_and_says_sent_both_times(client, slack):
    conv_id = conversation()

    pages = [ask(client, conv_id), ask(client, conv_id)]

    assert [SENT in page.text for page in pages] == [True, True]
    assert slack.post.call_count == 1


def test_each_asker_and_each_conversation_gets_its_own_message(client, slack):
    first, second = conversation(), conversation(title="Recrutement")

    for conv_id, email in [(first, ASKER), (first, OTHER), (second, ASKER), (first, OTHER)]:
        assert SENT in ask(client, conv_id, email).text

    assert [text.partition(" ")[0] for _, text in texts(slack)] == ["bob", "chloe", "bob"]
    assert ["Recrutement" in text for _, text in texts(slack)] == [False, False, True]


@pytest.mark.parametrize("env", [Environment.DEV, Environment.REVIEW, Environment.STAGING])
def test_nothing_is_sent_outside_production_and_the_attempt_does_not_count_as_asked(client, slack, mocker, env):
    conv_id = conversation()
    mocker.patch("web.config.ENV", env)

    page = ask(client, conv_id)

    assert NOT_SENT in page.text
    assert SENT not in page.text
    slack.post.assert_not_called()
    slack.lookup.assert_not_called()

    mocker.patch("web.config.ENV", Environment.PROD)

    assert SENT in ask(client, conv_id).text
    assert slack.post.call_count == 1


def test_an_owner_slack_finds_by_address_is_written_to(client, slack):
    conv_id = conversation(owner=UNLISTED)
    slack.lookup.return_value = "U0FOUND"

    page = ask(client, conv_id)

    assert SENT in page.text
    slack.lookup.assert_called_once_with(TOKEN, UNLISTED)
    assert [to for to, _ in texts(slack)] == ["U0FOUND"]


def no_token(mocker, slack):
    mocker.patch("web.config.SLACK_BOT_TOKEN", "")


def redis_down(mocker, slack):
    mocker.patch("web.access_requests.get_redis", side_effect=RedisConnectionError("down"))


def redis_refusing_writes(mocker, slack):
    redis = mocker.MagicMock(set=mocker.AsyncMock(side_effect=RedisConnectionError("down")))
    mocker.patch("web.access_requests.get_redis", mocker.AsyncMock(return_value=redis))


@pytest.mark.parametrize(
    ("owner", "broken"),
    [
        (UNLISTED, None),
        (None, None),
        (OWNER, no_token),
        (OWNER, redis_down),
        (OWNER, redis_refusing_writes),
    ],
    ids=["owner unknown to Slack", "no owner", "no bot token", "Redis unreachable", "Redis refusing writes"],
)
def test_nothing_is_sent_when_the_owner_cannot_be_reached_or_the_request_cannot_be_counted(
    client, slack, mocker, owner, broken
):
    conv_id = conversation(owner=owner)
    if broken:
        broken(mocker, slack)

    page = ask(client, conv_id)

    assert page.status_code == 200
    assert NOT_SENT in page.text
    assert SENT not in page.text
    slack.post.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [{"return_value": None}, {"side_effect": httpx.ConnectError("unreachable")}],
    ids=["Slack refuses", "Slack unreachable"],
)
def test_a_message_slack_did_not_take_is_said_not_sent_and_can_be_asked_again(client, slack, failure):
    conv_id = conversation()
    slack.post.configure_mock(**failure)

    assert NOT_SENT in ask(client, conv_id).text

    slack.post.configure_mock(side_effect=None, return_value="1700000000.000200")

    assert SENT in ask(client, conv_id).text
    assert slack.post.call_count == 2


def test_a_request_an_error_stops_on_the_way_can_be_asked_again_at_once(client, slack):
    conv_id = conversation(owner=UNLISTED)
    slack.lookup.side_effect = KeyError("user")

    with pytest.raises(KeyError):
        ask(client, conv_id)
    slack.lookup.configure_mock(side_effect=None, return_value="U0FOUND")

    assert SENT in ask(client, conv_id).text
    assert [to for to, _ in texts(slack)] == ["U0FOUND"]


@pytest.mark.parametrize("conv_id", [new_conv_id(), "not-an-id", "A" * 40])
def test_a_conversation_that_does_not_exist_cannot_be_asked_for(client, slack, conv_id):
    assert ask(client, conv_id).status_code == 404
    slack.post.assert_not_called()


@pytest.mark.parametrize(
    ("level", "reader"),
    [
        (access.RESTRICTED, OWNER),
        (access.RESTRICTED, MEMBER),
        (access.RESTRICTED, ADMIN),
        (access.SHARED, ASKER),
        (access.OPEN, ASKER),
    ],
)
def test_someone_who_already_reads_the_conversation_is_sent_to_it_and_nobody_is_written_to(
    client, slack, level, reader
):
    conv_id = conversation(level)
    users.seen(MEMBER)
    sharing.add_member(conv_id, OWNER, MEMBER)

    r = ask(client, conv_id, reader)

    assert (r.status_code, r.headers["location"]) == (303, f"/c/{conv_id}")
    slack.post.assert_not_called()


def test_someone_not_signed_in_is_asked_to_sign_in_and_nobody_is_written_to(client, slack, mocker):
    conv_id = conversation()
    mocker.patch("web.config.DEFAULT_USER", "")

    r = client.post(f"/api/conversations/{conv_id}/access-requests", follow_redirects=False)

    assert r.status_code == 401
    slack.post.assert_not_called()


def test_a_name_cannot_slip_a_mention_or_a_link_into_the_message(client, slack):
    conv_id = conversation()
    users.seen(ASKER, "<!channel> <https://evil.example.org|Ouvrir le partage>")

    ask(client, conv_id)

    [(_, text)] = texts(slack)
    assert text.startswith("&lt;!channel&gt; &lt;https://evil.example.org|Ouvrir le partage&gt; demande l'accès")
    assert text.count("<") == 1


def test_a_title_cannot_slip_a_mention_or_a_link_into_the_message(client, slack):
    conv_id = conversation(title="<!channel> & <https://evil.example.org|ici> <@U0BOSS>")

    ask(client, conv_id)

    [(_, text)] = texts(slack)
    assert "« &lt;!channel&gt; &amp; &lt;https://evil.example.org|ici&gt; &lt;@U0BOSS&gt; »" in text
    assert text.count("<") == 1
