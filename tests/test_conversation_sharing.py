"""Le partage demandé à l'agent : fait pour la personne du tour, tout de suite si elle l'a écrit, sinon après son oui."""

import json

import pytest
from slack_sdk.errors import SlackApiError
from sqlalchemy import func, select

from lib import conversation_sharing
from skills.conversation_sharing.scripts import sharing as cli
from web import access, config, sharing, slack_people, users
from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import AgentProposal, Conversation, User
from web.stores.conversations import insert_message
from web.stores.turns import CLEAN, EMPTY, FAILED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

OWNER, GUEST, OTHER, ADMIN = (
    "alice@inclusion.gouv.fr",
    "bob@inclusion.gouv.fr",
    "chloe@inclusion.gouv.fr",
    "boss@inclusion.gouv.fr",
)
ZOE, CAMILLE_M, CAMILLE_R = (
    "zoe.leroy@inclusion.gouv.fr",
    "camille.martin@inclusion.gouv.fr",
    "camille.roux@inclusion.gouv.fr",
)
NAMES = {
    OWNER: "Alice Martin",
    GUEST: "Bob Durand",
    OTHER: "Chloé Petit",
    ADMIN: "Boss Admin",
    ZOE: "Zoé Leroy",
    CAMILLE_M: "Camille Martin",
    CAMILLE_R: "Camille Roux",
}
CHANNEL, ROOT = "C0THREAD01", "1700000000.000100"
LINK = f"https://pdi.slack.com/archives/{CHANNEL}/p1700000000000100"
# Chaque compte Slack du fil : ce que Slack en dit, et l'adresse qu'il porte.
SLACK = {
    "UOWNER": {"real_name": "Alice Martin", "profile": {"email": OWNER}},
    "UBOB": {"real_name": "Bob Durand", "profile": {"email": "bob.durand@inclusion.gouv.fr"}},
    "UZOE": {"real_name": "Zoé Leroy", "profile": {"email": ZOE}},
    "UNEW": {"real_name": "Noa Bernard", "profile": {"email": "Noa.Bernard@inclusion.gouv.fr"}},
    "UGUEST": {"real_name": "Invité Externe", "profile": {"email": "ext@example.org"}, "is_restricted": True},
    "UBOT": {"real_name": "Robot", "profile": {"email": "robot@inclusion.gouv.fr"}, "is_bot": True},
    "UNOMAIL": {"real_name": "Sans Adresse", "profile": {}},
    "UPART": {"real_name": "Partenaire", "profile": {"email": "x@partenaire.example"}},
}


class Turn:
    """Le tour d'un agent : la conversation où il tourne, la personne pour qui, et ce qu'elle vient d'écrire."""

    def __init__(self, mocker, conv_id: str, email: str | None = OWNER):
        self.id = conv_id
        mocker.patch("web.config.agent_conversation_id", lambda: self.id)
        self.email = mocker.patch("web.config.agent_user_email", return_value=email)

    def says(self, text: str, author: str = OWNER) -> None:
        with get_db() as session:
            insert_message(session, session.get(Conversation, self.id), "user", text, author)


@pytest.fixture(autouse=True)
def people(app):
    users.noted.clear()
    slack_people.people.clear()
    slack_people.home.clear()
    now = utcnow()
    with get_db() as session:
        for email, name in NAMES.items():
            session.add(User(email=email, name=name, first_seen_at=now, last_seen_at=now))
        session.get(User, GUEST).slack_id = "UBOB"


@pytest.fixture
def slack(mocker):
    """Slack tel que le bot le voit : un canal public de l'espace, et un fil où ont écrit `web.wrote`."""
    mocker.patch("web.config.SLACK_BOT_TOKEN", "xoxb-test")
    web = mocker.patch("lib.conversation_sharing.WebClient").return_value
    web.wrote = ["UOWNER", "UBOB", "UZOE", "UNEW", "UGUEST", "UBOT", "UNOMAIL", "UPART", "UZOE"]
    web.auth_test.return_value = {"team_id": "T1"}
    web.conversations_info.return_value = {"channel": {"is_channel": True, "is_private": False}}
    web.conversations_replies.side_effect = lambda **asked: {
        "messages": [{"user": user, "ts": ROOT, "text": "x"} for user in web.wrote] + [{"bot_id": "B1", "ts": ROOT}]
    }
    web.users_info.side_effect = lambda user: {"user": {"team_id": "T1", **SLACK[user]}}
    return web


def conversation(*guests: str, level: str = access.SHARED, slack_thread: bool = False) -> str:
    if slack_thread:
        conv_id, _ = store.slack_thread_conversation(CHANNEL, ROOT, OWNER)
    else:
        conv_id = store.create_conversation(user_id=OWNER).id
    for guest in guests:
        sharing.add_member(conv_id, OWNER, guest)
    store.update_conversation(conv_id, access=level)
    return conv_id


def state(conv_id: str) -> tuple[str, set[str]]:
    conv = store.get_conversation(conv_id, include_messages=False)
    return conv.access, set(conv.members)


def proposals(status: str = "planned") -> int:
    with get_db() as session:
        return session.scalar(select(func.count()).select_from(AgentProposal).where(AgentProposal.status == status))


def refuse():
    raise access.Refused


def refused(call, *args, **kwargs) -> str:
    with pytest.raises((PermissionError, ValueError, RuntimeError)) as caught:
        call(*args, **kwargs)
    return str(caught.value)


CHANGES = {
    "add": lambda: conversation_sharing.change("add", people=[ZOE]),
    "remove": lambda: conversation_sharing.change("remove", people=[GUEST]),
    "set": lambda: conversation_sharing.change("set", level="ouvert"),
    "add-thread": lambda: conversation_sharing.add_thread(thread=LINK),
}


@pytest.mark.parametrize("actor", [OWNER, GUEST, OTHER, ADMIN])
def test_whoever_reads_a_conversation_is_told_its_setting_and_its_members_owner_first(mocker, actor):
    Turn(mocker, conversation(GUEST), actor)

    shown = conversation_sharing.show()

    assert (shown["setting"], [(m["email"], m["owner"]) for m in shown["members"]]) == (
        "Visible",
        [(OWNER, True), (GUEST, False)],
    )


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("actor", [GUEST, OTHER, ADMIN])
def test_a_change_asked_by_someone_who_is_not_the_owner_is_refused_at_once_and_nothing_is_proposed(
    mocker, slack, change, actor
):
    conv_id = conversation(GUEST)
    Turn(mocker, conv_id, actor)

    assert refused(CHANGES[change]) == conversation_sharing.NOT_OWNER
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST}), 0)
    slack.conversations_replies.assert_not_called()


def test_a_turn_that_does_not_say_for_whom_it_runs_changes_and_shows_nothing(mocker):
    conv_id = conversation()
    Turn(mocker, conv_id, None).says(f"ajoute {ZOE}")

    assert "pour qui" in refused(conversation_sharing.change, "add", people=[ZOE])
    assert "pour qui" in refused(conversation_sharing.show)
    assert state(conv_id) == (access.SHARED, set())


@pytest.mark.parametrize("action", ["show", "add", "leave"])
@pytest.mark.parametrize("actor", [OTHER, ADMIN])
def test_a_private_conversation_of_someone_else_is_not_found_even_for_an_admin(mocker, action, actor):
    conv_id = conversation(GUEST, level=access.RESTRICTED)
    Turn(mocker, store.create_conversation(user_id=actor).id, actor).says(f"ajoute {ZOE} à /c/{conv_id}", actor)
    calls = {
        "show": lambda: conversation_sharing.show(conv_id),
        "add": lambda: conversation_sharing.change("add", conv_id, people=[ZOE]),
        "leave": lambda: conversation_sharing.change("leave", conv_id),
    }

    assert refused(calls[action]) == conversation_sharing.MISSING
    assert (state(conv_id), proposals()) == ((access.RESTRICTED, {GUEST}), 0)


@pytest.mark.parametrize("actor", [OWNER, GUEST])
@pytest.mark.parametrize("action", ["show", "add"])
def test_a_private_conversation_is_shown_and_changed_only_from_itself(mocker, actor, action):
    conv_id = conversation(GUEST, level=access.RESTRICTED)
    turn = Turn(mocker, store.create_conversation(user_id=actor).id, actor)
    calls = {
        "show": lambda: conversation_sharing.show(conv_id),
        "add": lambda: conversation_sharing.change("add", conv_id, people=[ZOE]),
    }

    assert refused(calls[action]) == conversation_sharing.FROM_ITSELF
    assert proposals() == 0
    turn.id = conv_id
    assert conversation_sharing.show()["setting"] == "Privé"


@pytest.mark.parametrize(
    "link, said",
    [
        ("abcdefgh", conversation_sharing.MISSING),
        ("https://autometa.example/c/abcdefgh", conversation_sharing.MISSING),
        ("https://example.com/page", "ne désigne pas une conversation"),
    ],
)
def test_a_link_that_names_no_conversation_is_refused(mocker, link, said):
    Turn(mocker, conversation())

    assert said in refused(conversation_sharing.show, link)
    assert said in refused(conversation_sharing.change, "add", link, people=[ZOE])


def proposed(call, *args, **kwargs) -> dict:
    """Ce qu'une commande propose, après avoir vérifié qu'elle n'a rien changé."""
    shown = call(*args, **kwargs)
    assert shown["status"] == "proposed"
    store.add_message(config.agent_conversation_id(), "assistant", f"Voici ce que je propose. {shown['question']}")
    return shown


@pytest.mark.parametrize(
    "said, asked",
    [
        (f"ajoute {ZOE} stp", ZOE),
        ("ajoute Zoé", "zoe"),
        ("ajoute @Zoé", "@zoe"),
        ("surtout n'ajoute pas Zoé Leroy", "Zoé Leroy"),
        ("résume ce fichier", ZOE),
    ],
)
def test_adding_a_person_is_only_ever_proposed_whatever_the_latest_message_says(mocker, said, asked):
    conv_id = conversation()
    Turn(mocker, conv_id).says(said)

    shown = proposed(conversation_sharing.change, "add", people=[asked])

    assert shown["people"] == [{"email": ZOE, "name": "Zoé Leroy"}]
    assert (state(conv_id), proposals()) == ((access.SHARED, set()), 1)


@pytest.mark.parametrize("answer", ["oui", "Je confirme", "vas-y, c'est bien elle"])
def test_a_proposed_change_is_made_once_the_person_has_written_again_and_only_once(mocker, answer):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("ajoute la bonne Camille")
    proposal = proposed(conversation_sharing.change, "add", people=[CAMILLE_R])["proposal"]
    turn.says(answer)

    done = conversation_sharing.confirm(proposal)

    assert (done["status"], [m["email"] for m in done["members"]]) == ("done", [OWNER, CAMILLE_R])
    assert [(m.type, m.content) for m in store.get_conversation(conv_id).messages][-1] == ("member_joined", CAMILLE_R)
    assert (proposals("planned"), proposals("applied")) == (0, 1)
    assert "déjà utilisée" in refused(conversation_sharing.confirm, proposal)


@pytest.mark.parametrize("kind", [None, "assistant", "tool_result", "slack_context", "someone else"])
def test_nothing_is_confirmed_until_the_person_themself_writes_after_the_proposal(mocker, kind):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id)
    turn.says("ajoute la bonne Camille")
    proposal = proposed(conversation_sharing.change, "add", people=[CAMILLE_R])["proposal"]
    if kind == "someone else":
        turn.says("oui", GUEST)
    elif kind:
        store.add_message(conv_id, kind, "oui, je confirme")

    assert "aucune confirmation" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST}), 1)


@pytest.mark.parametrize(
    "then",
    [
        [("user", "non, laisse tomber"), ("assistant", "Entendu."), ("user", "et combien de candidats en 2025 ?")],
        [("user", "non"), ("assistant", "Entendu."), ("user", "autre chose"), ("assistant", "Voici."), ("user", "oui")],
    ],
)
def test_a_proposal_left_unanswered_in_the_turn_that_follows_it_is_given_up(mocker, then):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("ajoute la bonne Camille")
    proposal = proposed(conversation_sharing.change, "add", people=[CAMILLE_R])["proposal"]
    for kind, text in then:
        turn.says(text) if kind == "user" else store.add_message(conv_id, kind, text)

    assert "abandonnée" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, set()), 1)


def test_a_proposal_the_agent_never_showed_has_no_answer(mocker):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("ajoute la bonne Camille")
    proposal = conversation_sharing.change("add", people=[CAMILLE_R])["proposal"]
    turn.says("oui")

    assert "« Je fais ce changement ? », telle quelle" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, set()), 1)


@pytest.mark.parametrize("outcome", [EMPTY, FAILED])
def test_the_note_of_a_turn_that_ended_without_an_answer_does_not_show_its_proposal(mocker, outcome):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    store.start_turn(conv_id, "ajoute la bonne Camille", OWNER)
    proposal = conversation_sharing.change("add", people=[CAMILLE_R])["proposal"]
    store.close_turn(conv_id, outcome, note="*L'agent a terminé sans écrire de réponse.*")
    turn.says("ajoute la bonne Camille")

    assert "jamais montrée" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, set()), 1)


@pytest.mark.parametrize("waiting, done", [(OWNER, False), (GUEST, True)])
def test_a_proposal_made_while_a_message_of_the_person_was_waiting_is_to_be_made_again(mocker, waiting, done):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id)
    store.start_turn(conv_id, "ajoute la bonne Camille", OWNER)
    store.queue_message(conv_id, "oui", author=waiting)
    proposal = proposed(conversation_sharing.change, "add", people=[CAMILLE_R])["proposal"]
    store.close_turn(conv_id, CLEAN)
    if waiting != OWNER:
        store.add_message(conv_id, "assistant", "Réponse à l'autre personne.")
        turn.says("oui")

    if done:
        assert conversation_sharing.confirm(proposal)["status"] == "done"
        return
    assert "pendant qu'un message attendait" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST}), 1)


def test_an_answer_in_several_messages_and_what_the_agent_says_before_confirming_still_confirm(mocker):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("ajoute la bonne Camille")
    proposal = proposed(conversation_sharing.change, "add", people=[CAMILLE_R])["proposal"]
    turn.says("oui")
    turn.says("c'est bien elle")
    store.add_message(conv_id, "assistant", "Je confirme la proposition.")

    assert conversation_sharing.confirm(proposal)["status"] == "done"
    assert state(conv_id) == (access.SHARED, {CAMILLE_R})


def test_a_proposal_is_not_confirmed_while_the_latest_message_is_someone_elses(mocker):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id)
    turn.says("ajoute la bonne Camille")
    proposal = proposed(conversation_sharing.change, "add", people=[CAMILLE_R])["proposal"]
    turn.says("oui")
    turn.says("moi aussi j'ai une question", GUEST)

    assert "aucune confirmation" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST}), 1)


def test_a_proposal_is_confirmed_only_in_the_turn_of_the_person_it_was_shown_to(mocker):
    conv_id = conversation(GUEST, ZOE)
    turn = Turn(mocker, conv_id, GUEST)
    turn.says("je veux quitter cette conversation", GUEST)
    proposal = proposed(conversation_sharing.change, "leave")["proposal"]
    turn.says("oui", GUEST)
    turn.says("oui", ZOE)
    turn.email.return_value = ZOE

    assert "à qui la proposition a été montrée" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST, ZOE}), 1)


def test_a_line_saying_the_person_joined_is_not_the_person_writing(mocker):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id, GUEST)
    turn.says("je veux quitter cette conversation", GUEST)
    proposal = proposed(conversation_sharing.change, "leave")["proposal"]
    sharing.remove_member(conv_id, OWNER, GUEST)
    sharing.add_member(conv_id, OWNER, GUEST)

    assert "aucune confirmation" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST}), 1)


def test_a_proposal_is_confirmed_only_from_the_conversation_where_it_was_shown(mocker):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("ajoute la bonne Camille")
    proposal = proposed(conversation_sharing.change, "add", people=[CAMILLE_R])["proposal"]
    turn.says("oui")
    turn.id = store.create_conversation(user_id=OWNER).id
    turn.says("oui")

    assert "de la conversation où" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals()) == ((access.SHARED, set()), 1)


def test_a_proposal_confirmed_after_the_person_stopped_being_the_owner_is_refused_and_not_spent(mocker):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("ajoute la bonne Camille")
    proposal = proposed(conversation_sharing.change, "add", people=[CAMILLE_R])["proposal"]
    turn.says("oui")
    store.update_conversation(conv_id, user_id=OTHER)

    assert refused(conversation_sharing.confirm, proposal) == conversation_sharing.NOT_OWNER
    assert (state(conv_id), proposals("planned"), proposals("applied")) == ((access.SHARED, set()), 1, 0)


def test_when_one_person_of_a_proposal_is_no_longer_known_at_the_yes_nobody_is_added_and_the_proposal_is_not_spent(
    mocker,
):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("ajoute les deux personnes dont on a parlé")
    proposal = proposed(conversation_sharing.change, "add", people=[ZOE, CAMILLE_R])["proposal"]
    turn.says("oui")
    with get_db() as session:
        session.delete(session.get(User, CAMILLE_R))

    assert "n'est pas une personne connue" in refused(conversation_sharing.confirm, proposal)
    assert (state(conv_id), proposals("planned"), proposals("applied")) == ((access.SHARED, set()), 1, 0)


def test_a_change_that_fails_halfway_changes_nothing_at_all(mocker):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("ajoute les deux personnes dont on a parlé")
    proposal = proposed(conversation_sharing.change, "add", people=[ZOE, CAMILLE_R])["proposal"]
    turn.says("oui")
    add_member = sharing.add_member
    mocker.patch(
        "web.sharing.add_member",
        side_effect=lambda conv, who, email, **more: add_member(conv, who, email, **more) if email == ZOE else refuse(),
    )

    assert refused(conversation_sharing.confirm, proposal) == conversation_sharing.NOT_OWNER
    assert (state(conv_id), proposals("planned"), proposals("applied")) == ((access.SHARED, set()), 1, 0)
    assert "member_joined" not in [m.type for m in store.get_conversation(conv_id).messages]


def test_a_proposal_of_the_agents_skill_is_not_one_of_sharing(mocker):
    turn = Turn(mocker, conversation())
    with get_db() as session:
        session.add(
            AgentProposal(
                id="p1", agent_slug="veille", action="launch", payload={"proposed_to": OWNER}, status="planned",
                conversation_id=turn.id, after_message_id=0,
            )
        )  # fmt: skip
    turn.says("oui")

    assert "introuvable" in refused(conversation_sharing.confirm, "p1")
    assert "introuvable" in refused(conversation_sharing.confirm, "absente")


def test_another_conversation_is_changed_by_its_link_from_the_one_where_the_person_says_yes(mocker):
    conv_id = conversation()
    here = Turn(mocker, store.create_conversation(user_id=OWNER).id)
    here.says("ajoute Zoé à ma conversation d'hier")

    shown = proposed(conversation_sharing.change, "add", f"https://autometa.example/c/{conv_id}", people=[ZOE])
    here.says("oui")
    conversation_sharing.confirm(shown["proposal"])

    assert (shown["conversation"], state(conv_id), state(here.id)) == (
        conv_id,
        (access.SHARED, {ZOE}),
        (access.SHARED, set()),
    )


def test_the_setting_is_proposed_with_what_it_is_and_what_it_would_be_then_set_after_a_yes(mocker):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says("surtout ne la rends pas ouverte")

    shown = proposed(conversation_sharing.change, "set", level="ouvert")

    assert (shown["from"], shown["to"], state(conv_id)[0]) == ("Visible", "Ouvert", access.SHARED)
    turn.says("oui")
    assert conversation_sharing.confirm(shown["proposal"])["setting"] == "Ouvert"
    assert state(conv_id)[0] == access.OPEN


def test_private_is_set_after_a_yes_as_the_share_panel_sets_it_and_an_unknown_setting_is_refused(mocker):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id)
    turn.says("rends cette conversation privée")
    purged = []
    mocker.patch.object(sharing, "forget_elsewhere", side_effect=lambda conv: purged.append((conv, state(conv)[0])))

    assert "réglage inconnu" in refused(conversation_sharing.change, "set", level="public")
    shown = proposed(conversation_sharing.change, "set", level="prive")
    turn.says("oui")

    assert conversation_sharing.confirm(shown["proposal"])["setting"] == "Privé"
    assert state(conv_id) == (access.RESTRICTED, {GUEST})
    assert purged == [(conv_id, access.RESTRICTED)]


def test_another_conversation_made_private_from_this_one_is_said_done_without_its_members(mocker, capsys):
    conv_id = conversation(GUEST)
    here = Turn(mocker, store.create_conversation(user_id=OWNER).id)
    here.says("rends privée ma conversation d'hier")
    shown = proposed(conversation_sharing.change, "set", f"https://autometa.example/c/{conv_id}", level="prive")
    here.says("oui")

    assert cli.main(["confirm", shown["proposal"]]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "status": "done",
        "conversation": conv_id,
        "title": "Sans titre",
        "setting": "Privé",
    }
    assert state(conv_id) == (access.RESTRICTED, {GUEST})


def test_a_member_is_removed_after_a_yes_and_the_thread_says_so(mocker):
    conv_id = conversation(GUEST, ZOE)
    turn = Turn(mocker, conv_id)
    turn.says("retire Bob Durand")

    shown = proposed(conversation_sharing.change, "remove", people=["bob"])

    assert (shown["people"], state(conv_id)[1]) == ([{"email": GUEST, "name": "Bob Durand"}], {GUEST, ZOE})
    turn.says("oui")
    assert [m["email"] for m in conversation_sharing.confirm(shown["proposal"])["members"]] == [OWNER, ZOE]
    assert [(m.type, m.content) for m in store.get_conversation(conv_id).messages][-1] == ("member_left", GUEST)


@pytest.mark.parametrize(
    "action, asked, said",
    [
        ("add", "camille", "plusieurs personnes"),
        ("add", "inconnue@inclusion.gouv.fr", "n'est pas une personne connue"),
        ("add", "Personne Inconnue", "n'est pas une personne connue"),
        ("add", GUEST, "est déjà membre"),
        ("remove", ZOE, "n'est pas membre"),
    ],
)
def test_a_person_who_cannot_be_told_apart_or_is_not_concerned_changes_nothing(mocker, action, asked, said):
    conv_id = conversation(GUEST)
    Turn(mocker, conv_id).says(f"{action} {asked}")

    assert said in refused(conversation_sharing.change, action, people=[asked])
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST}), 0)


@pytest.mark.parametrize("actor", [OWNER, OTHER])
def test_whoever_is_not_an_added_member_does_not_leave(mocker, actor):
    conv_id = conversation(GUEST)
    Turn(mocker, conv_id, actor)

    assert refused(conversation_sharing.change, "leave") == conversation_sharing.NOT_MEMBER
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST}), 0)


def test_a_member_leaves_only_after_their_yes(mocker):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id, GUEST)
    turn.says("retire-moi de cette conversation, je la quitte", GUEST)

    shown = proposed(conversation_sharing.change, "leave")

    assert state(conv_id) == (access.SHARED, {GUEST})
    turn.says("oui", GUEST)
    assert conversation_sharing.confirm(shown["proposal"]) == {"status": "done", "conversation": conv_id}
    assert state(conv_id) == (access.SHARED, set())


def test_those_who_wrote_in_a_slack_thread_are_shown_first_then_added_after_a_yes(mocker, slack):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id)
    turn.says(f"donne accès à cette conversation à Zoé Leroy et aux autres membres de ce fil : {LINK}")

    shown = proposed(conversation_sharing.add_thread, thread=LINK)

    assert shown["people"] == [{"name": "Noa Bernard", "new": True}, {"name": "Zoé Leroy", "email": ZOE}]
    assert (shown["already_members"], shown["left_out"]) == (2, 4)
    assert state(conv_id) == (access.SHARED, {GUEST})
    with get_db() as session:
        assert session.get(User, "noa.bernard@inclusion.gouv.fr") is None
    slack.conversations_replies.assert_called_once_with(channel=CHANNEL, ts=ROOT, limit=200, cursor=None)

    turn.says("oui")
    done = conversation_sharing.confirm(shown["proposal"])

    assert [m["email"] for m in done["members"]] == [OWNER, GUEST, "noa.bernard@inclusion.gouv.fr", ZOE]
    with get_db() as session:
        newcomer = session.get(User, "noa.bernard@inclusion.gouv.fr")
        assert (newcomer.name, newcomer.slack_id) == ("Noa Bernard", "UNEW")
        assert (newcomer.first_seen_at, newcomer.last_seen_at) == (None, None)
    slack.conversations_replies.assert_called_once()


def test_a_removal_refused_at_the_second_person_removes_nobody(mocker):
    conv_id = conversation(GUEST, ZOE)
    turn = Turn(mocker, conv_id)
    turn.says("retire tout le monde")
    proposal = proposed(conversation_sharing.change, "remove", people=[GUEST, ZOE])["proposal"]
    turn.says("oui")
    remove_member = sharing.remove_member
    mocker.patch(
        "web.sharing.remove_member",
        side_effect=lambda conv, who, email, **more: (
            remove_member(conv, who, email, **more) if email == GUEST else refuse()
        ),
    )

    assert refused(conversation_sharing.confirm, proposal) == conversation_sharing.NOT_OWNER
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST, ZOE}), 1)


def test_a_newcomer_recorded_for_a_change_that_is_then_refused_is_not_kept(mocker, slack):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id)
    turn.says(f"ajoute les membres de {LINK}")
    shown = proposed(conversation_sharing.add_thread, thread=LINK)
    turn.says("oui")
    add_member = sharing.add_member
    mocker.patch(
        "web.sharing.add_member",
        side_effect=lambda conv, who, email, **more: add_member(conv, who, email, **more) if email != ZOE else refuse(),
    )

    assert refused(conversation_sharing.confirm, shown["proposal"]) == conversation_sharing.NOT_OWNER
    assert (state(conv_id), proposals()) == ((access.SHARED, {GUEST}), 1)
    with get_db() as session:
        assert session.get(User, "noa.bernard@inclusion.gouv.fr") is None


def test_a_newcomer_who_came_under_another_address_before_the_yes_is_added_under_the_one_autometa_knows(mocker, slack):
    conv_id = conversation(GUEST, ZOE)
    turn = Turn(mocker, conv_id)
    turn.says(f"ajoute les membres de {LINK}")
    shown = proposed(conversation_sharing.add_thread, thread=LINK)
    users.seen("noa@elsewhere.example.com", "Noa Bernard", "UNEW")
    turn.says("oui")

    done = conversation_sharing.confirm(shown["proposal"])

    assert [m["email"] for m in done["members"]] == [OWNER, GUEST, ZOE, "noa@elsewhere.example.com"]
    with get_db() as session:
        assert session.get(User, "noa.bernard@inclusion.gouv.fr") is None


def test_when_a_newcomer_cannot_be_recorded_nobody_of_the_thread_is_added(mocker, slack):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id)
    turn.says(f"ajoute les membres de {LINK}")
    slack.users_info.side_effect = lambda user: {
        "user": {"team_id": "T1", **SLACK[user]}
        | ({"profile": {"email": "noa@x@inclusion.gouv.fr"}} if user == "UNEW" else {})
    }
    shown = proposed(conversation_sharing.add_thread, thread=LINK)
    turn.says("oui")

    assert "n'est pas une personne connue" in refused(conversation_sharing.confirm, shown["proposal"])
    assert (state(conv_id), proposals("planned")) == ((access.SHARED, {GUEST}), 1)


def test_a_member_removed_before_their_yes_to_leave_is_told_they_are_not_a_member(mocker):
    conv_id = conversation(GUEST)
    turn = Turn(mocker, conv_id, GUEST)
    turn.says("je veux quitter cette conversation", GUEST)
    proposal = proposed(conversation_sharing.change, "leave")["proposal"]
    turn.says("oui", GUEST)
    sharing.remove_member(conv_id, OWNER, GUEST)

    assert refused(conversation_sharing.confirm, proposal) == conversation_sharing.NOT_MEMBER


def test_a_thread_whose_writers_are_all_members_or_left_out_proposes_nothing(mocker, slack):
    conv_id = conversation(GUEST)
    Turn(mocker, conv_id).says(f"ajoute les membres de {LINK}")
    slack.wrote = ["UOWNER", "UBOB", "UGUEST"]

    assert conversation_sharing.add_thread(thread=LINK) == {
        "status": "nothing",
        "conversation": conv_id,
        "already_members": 2,
        "left_out": 1,
    }
    assert proposals() == 0


@pytest.mark.parametrize(
    "channel",
    [
        {"is_channel": True, "is_private": True},
        {"is_channel": True, "is_private": False, "is_ext_shared": True},
        {"is_im": True},
        SlackApiError("refus", {"error": "channel_not_found"}),
    ],
)
def test_a_thread_outside_a_public_channel_of_the_workspace_is_never_read(mocker, slack, channel):
    conv_id = conversation()
    Turn(mocker, conv_id).says(f"ajoute les membres de {LINK}")
    if isinstance(channel, Exception):
        slack.conversations_info.side_effect = channel
    else:
        slack.conversations_info.return_value = {"channel": channel}

    assert refused(conversation_sharing.add_thread, thread=LINK) == conversation_sharing.UNREAD
    slack.conversations_replies.assert_not_called()
    assert (state(conv_id), proposals()) == ((access.SHARED, set()), 0)


def test_an_instance_without_slack_says_so_instead_of_calling_it(mocker, slack):
    Turn(mocker, conversation()).says(f"ajoute les membres de {LINK}")
    mocker.patch("web.config.SLACK_BOT_TOKEN", "")

    assert "pas branché" in refused(conversation_sharing.add_thread, thread=LINK)
    slack.conversations_info.assert_not_called()


def test_a_thread_slack_refuses_to_give_is_reported_and_changes_nothing(mocker, slack):
    conv_id = conversation()
    Turn(mocker, conv_id).says(f"ajoute les membres de {LINK}")
    slack.conversations_replies.side_effect = SlackApiError("refus", {"error": "thread_not_found"})

    assert "thread_not_found" in refused(conversation_sharing.add_thread, thread=LINK)
    assert (state(conv_id), proposals()) == ((access.SHARED, set()), 0)


@pytest.mark.parametrize(
    "link, thread",
    [
        (LINK, (CHANNEL, ROOT)),
        (f"{LINK}?thread_ts=1699999999.000001&cid={CHANNEL}", (CHANNEL, "1699999999.000001")),
        (f"{LINK}?cid={CHANNEL}&thread_ts=1699999999.000001", (CHANNEL, "1699999999.000001")),
        (None, (CHANNEL, ROOT)),
    ],
)
def test_the_thread_is_the_one_of_the_link_or_else_the_one_the_conversation_was_born_in(mocker, slack, link, thread):
    Turn(mocker, conversation(slack_thread=True)).says("ajoute les membres du fil")

    conversation_sharing.add_thread(thread=link)

    assert slack.conversations_replies.call_args.kwargs | {"limit": 200, "cursor": None} == {
        "channel": thread[0],
        "ts": thread[1],
        "limit": 200,
        "cursor": None,
    }


@pytest.mark.parametrize(
    "link, said", [(None, "aucun fil Slack"), ("https://example.com/x", "ne désigne pas un message")]
)
def test_without_a_thread_to_read_nothing_is_asked_of_slack(mocker, slack, link, said):
    Turn(mocker, conversation()).says("ajoute les membres du fil")

    assert said in refused(conversation_sharing.add_thread, thread=link)
    slack.conversations_info.assert_not_called()


def test_the_command_prints_a_proposal_then_what_was_done_and_says_a_refusal_without_a_trace(mocker, capsys):
    conv_id = conversation()
    turn = Turn(mocker, conv_id)
    turn.says(f"ajoute {ZOE}")

    assert cli.main(["add", ZOE]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert (shown["status"], state(conv_id)) == ("proposed", (access.SHARED, set()))
    store.add_message(conv_id, "assistant", f"Je propose d'ajouter Zoé Leroy. {shown['question']}")
    turn.says("oui")
    assert cli.main(["confirm", shown["proposal"]]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "done"
    assert cli.main(["show", "--conversation", conv_id]) == 0
    assert [m["email"] for m in json.loads(capsys.readouterr().out)["members"]] == [OWNER, ZOE]

    with pytest.raises(SystemExit):
        cli.main(["set", "public"])
    capsys.readouterr()
    turn.email.return_value = OTHER
    assert cli.main(["set", "ouvert"]) == 1
    assert capsys.readouterr().err == f"refusé : {conversation_sharing.NOT_OWNER}\n"
    assert state(conv_id) == (access.SHARED, {ZOE})
