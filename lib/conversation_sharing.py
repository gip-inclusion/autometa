"""Conversation sharing asked of the agent: who has access, and the changes made for the person the turn runs for."""

import re

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from sqlalchemy import select

from lib import agents
from web import access, config, sharing, slack_ask, slack_people, users
from web.db import get_db
from web.helpers import CONV_ID, validate_conv_id
from web.models import AgentProposal, Conversation, User

# The word shown for each setting, as the person writes it: the agent passes it, the page shows it.
LEVELS = {"prive": access.RESTRICTED, "visible": access.SHARED, "ouvert": access.OPEN}
SHOWN = {access.RESTRICTED: "Privé", access.SHARED: "Visible", access.OPEN: "Ouvert"}
# The line of the access table each change is judged by.
RULE = {"add": "invite", "remove": "uninvite", "set": "share", "leave": "leave"}
NOT_OWNER = "seule la personne propriétaire de cette conversation en change le partage"
NOT_MEMBER = "seul un membre ajouté à cette conversation la quitte, jamais sa propriétaire"
NO_ACCESS = "la personne pour qui tourne ce tour n'a pas accès à cette conversation"
MISSING = "conversation introuvable"
UNREAD = (
    "ce fil Slack n'est pas lu : Autometa ne lit que les fils des canaux publics de son espace, jamais ceux d'un "
    "canal privé, d'un canal partagé avec une autre organisation ou d'un message direct"
)

__all__ = ["add_thread", "change", "confirm", "needs_yes", "show"]


def actor() -> str:
    """The person the turn runs for: every change is theirs, judged as theirs."""
    email = config.agent_user_email()
    if not email:
        raise PermissionError("personne pour qui agir : ce tour ne dit pas pour qui il tourne")
    return email.lower()


def cited(link: str | None) -> str:
    """The conversation a link or an id names; the current one when none is given."""
    if not link:
        current = config.agent_conversation_id()
        if not current:
            raise ValueError("aucune conversation : donner son lien")
        return current
    link = link.strip()
    found = [link] if validate_conv_id(link) else re.findall(rf"/c/({CONV_ID.pattern})(?![\w-])", link)
    if not found:
        raise ValueError(f"ce lien ne désigne pas une conversation : {link}")
    return found[0]


def judged(conv_id: str, rule: str, who: str) -> dict:
    """What the conversation is, once the access table lets this person do this; refused otherwise."""
    with get_db() as session:
        try:
            conv = sharing.judged(session, conv_id, rule, who)
        except access.Refused:
            # Why: qui lit sans pouvoir changer apprend pourquoi ; qui ne lit pas n'apprend rien de la conversation.
            reads = access.can_read(session.get(Conversation, conv_id), who)
            raise PermissionError((NOT_MEMBER if rule == "leave" else NOT_OWNER) if reads else NO_ACCESS) from None
        if conv is None:
            raise ValueError(MISSING)
        return {
            "id": conv.id,
            "title": conv.title or "Sans titre",
            "level": conv.access,
            "owner": (conv.user_id or "").lower(),
            "members": sorted(conv.members),
            "slack": (conv.slack_channel, conv.slack_thread_ts) if conv.origin == "slack" else None,
        }


def show(link: str | None = None) -> dict:
    """The setting of a conversation and who writes in it, for whoever may read it."""
    who = actor()
    conv = judged(cited(link), "read", who)
    return {
        "conversation": conv["id"],
        "title": conv["title"],
        "setting": SHOWN[conv["level"]],
        "members": sharing.members(conv["id"], who),
    }


def person(query: str, who: str) -> dict:
    """The one known person a name, a mention or an address designates; refused when none or several do."""
    found = sharing.search(query.lstrip("@"), who)
    if len(found) != 1:
        several = " ; ".join(f"{p['name']} ({p['email']})" for p in found)
        raise ValueError(
            f"« {query} » désigne plusieurs personnes, demander laquelle : {several}"
            if found
            else f"« {query} » n'est pas une personne connue d'Autometa"
        )
    return found[0]


def spelled_out(who: dict, text: str, words: set[str]) -> bool:
    """Whether a message names this person: their address, their full name, or the word that designates them alone."""
    key = sharing.key
    alone = bool(who.get("handle")) and key(who["handle"]) in words
    return key(who["email"]) in text or (bool(who.get("name")) and key(who["name"]) in text) or alone


def needs_yes(asked: dict, said: str) -> bool:
    """Whether a change waits for the person's yes in a later message: whatever their latest message did not spell out."""
    text = sharing.key(said)
    words = set(re.findall(r"[\w.-]+", text))
    if asked["conversation"] != config.agent_conversation_id() and asked["conversation"] not in said:
        return True
    if asked["action"] == "set":
        return not any(word.startswith(asked["word"]) for word in words)
    return not all(spelled_out(who, text, words) for who in asked["people"])


def apply(asked: dict, who: str) -> dict:
    """Make the change as this person, through the functions that judge it under the conversation's lock."""
    conv_id = asked["conversation"]
    try:
        for one in asked["people"]:
            if asked["action"] == "add":
                if one.get("new"):
                    users.seen(one["email"], one["name"], one.get("slack_id"))
                done = sharing.add_member(conv_id, who, one["email"])
            else:
                done = sharing.remove_member(conv_id, who, one["email"])
            if not done:
                raise ValueError(MISSING)
        if asked["action"] == "set" and not sharing.set_access(conv_id, who, asked["level"]):
            raise ValueError(MISSING)
        if asked["action"] == "leave" and not sharing.leave(conv_id, who):
            raise ValueError(MISSING)
    except access.Refused:
        raise PermissionError(NOT_OWNER) from None
    except sharing.UnknownPerson as unknown:
        raise ValueError(f"{unknown} n'est plus une personne connue d'Autometa") from None
    if asked["action"] == "leave":
        return {"status": "done", "conversation": conv_id}
    return {"status": "done", **show(conv_id)}


def propose(asked: dict) -> dict:
    """Record a change and what to show of it; nothing is changed until the person's yes in a later message."""
    with get_db() as session:
        proposal = agents.propose(session, f"conversation:{asked['conversation']}", "share", asked)
        return {
            "status": "proposed",
            "proposal": proposal.id,
            **{k: v for k, v in asked.items() if k not in ("word", "level")},
            "next": "Montrer ce changement à la personne, chaque nom compris, et attendre son oui dans un message "
            "ultérieur ; alors seulement, `confirm` avec cette proposition.",
        }


def change(action: str, link: str | None = None, people: list[str] | None = None, level: str | None = None) -> dict:
    """Add or remove known people, set who reads and writes, or leave: at once when spelled out, else proposed."""
    who = actor()
    conv = judged(cited(link), RULE[action], who)
    asked = {"action": action, "conversation": conv["id"], "title": conv["title"], "people": []}
    if action == "set":
        offered = [word for word, value in LEVELS.items() if value in sharing.LEVELS]
        if level not in offered:
            raise ValueError(f"réglage inconnu : {level} ; possibles : {', '.join(offered)}")
        asked |= {"word": level, "level": LEVELS[level], "from": SHOWN[conv["level"]], "to": SHOWN[LEVELS[level]]}
    for query in people or []:
        one = person(query, who)
        inside = one["email"] in conv["members"]
        if action == "add" and inside:
            raise ValueError(f"{one['name']} est déjà membre")
        if action == "remove" and not inside:
            raise ValueError(f"{one['name']} n'est pas membre")
        asked["people"].append(one)
    current = config.agent_conversation_id()
    said = agents.last_user_message(current)[1] if current else ""
    return propose(asked) if needs_yes(asked, said) else apply(asked, who)


def thread_of(link: str | None, conv: dict) -> tuple[str, str]:
    """The channel and the root of a Slack thread, from its link; the conversation's own thread when none is given."""
    if not link:
        if not conv["slack"] or not conv["slack"][1]:
            raise ValueError("aucun fil Slack : cette conversation n'est pas née d'un fil, donner le lien du fil")
        return conv["slack"]
    found = re.search(r"/archives/([A-Z0-9]+)/p(\d{10})(\d{6})(?:\?(?:.*&)?thread_ts=(\d+\.\d+))?", link)
    if not found:
        raise ValueError(f"ce lien ne désigne pas un message Slack : {link}")
    return found[1], found[4] or f"{found[2]}.{found[3]}"


def thread_people(channel: str, thread_ts: str) -> tuple[list[dict], int]:
    """Who wrote in a thread of a public channel, as full members of the workspace; and how many others were left out."""
    if not config.SLACK_BOT_TOKEN:
        raise RuntimeError("Slack n'est pas branché sur cette instance d'Autometa")
    web = WebClient(token=config.SLACK_BOT_TOKEN, timeout=10)
    try:
        if not slack_ask.public(web, channel, None):
            raise PermissionError(UNREAD)
        authors = sorted({m["user"] for m in slack_ask.replies(web, channel, thread_ts) if m.get("user")})
        found = {user: slack_people.person(web, user) for user in authors}
    except SlackApiError as error:
        raise RuntimeError(f"Slack refuse de lire ce fil : {error.response.get('error')}") from None
    admitted = {user: who for user, who in found.items() if slack_ask.admitted(who)}
    with get_db() as session:
        # Why: l'adresse sous laquelle Autometa connaît déjà ce compte Slack prime sur celle que Slack donne aujourd'hui.
        known = dict(session.execute(select(User.slack_id, User.email).where(User.slack_id.in_(admitted))).all())
        people = []
        for user, who in admitted.items():
            email = known.get(user) or who["email"]
            row = session.get(User, email)
            name = (row and row.name) or who["real_name"] or who["name"]
            people.append({"email": email, "name": name, "slack_id": user, "new": row is None})
    return people, len(found) - len(admitted)


def add_thread(link: str | None = None, thread: str | None = None) -> dict:
    """Propose as members those who wrote in a Slack thread; the list is always shown before anyone is added."""
    conv = judged(cited(link), "invite", actor())
    people, left_out = thread_people(*thread_of(thread, conv))
    inside = {conv["owner"], *conv["members"]}
    asked = {
        "action": "add",
        "conversation": conv["id"],
        "title": conv["title"],
        "people": [p for p in people if p["email"] not in inside],
        "already_members": sum(p["email"] in inside for p in people),
        "left_out": left_out,
    }
    if not asked["people"]:
        return {"status": "nothing", **{k: asked[k] for k in ("conversation", "already_members", "left_out")}}
    return propose(asked)


def confirm(proposal_id: str) -> dict:
    """Make a proposed change, once the person it was shown to said yes in a later message; a proposal serves once."""
    who = actor()
    with get_db() as session:
        proposal = session.get(AgentProposal, proposal_id)
        if proposal is None or proposal.action != "share":
            raise ValueError(f"proposition {proposal_id} introuvable")
        agents.confirm(session, proposal)
        asked = dict(proposal.payload)
    return apply(asked, who)
