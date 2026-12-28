"""Conversation sharing asked of the agent: who has access, and changes proposed, then made once the person says yes."""

import re

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from sqlalchemy import func, select, update

from lib import agents
from web import access, config, sharing, slack_ask, slack_people, users
from web.db import get_db
from web.helpers import CONV_ID, utcnow, validate_conv_id
from web.models import AgentProposal, Conversation, Message, User
from web.stores.conversations import author_of, with_status

# The word shown for each setting, as the person writes it: the agent passes it, the page shows it.
LEVELS = {"prive": access.RESTRICTED, "visible": access.SHARED, "ouvert": access.OPEN}
SHOWN = {access.RESTRICTED: "Privé", access.SHARED: "Visible", access.OPEN: "Ouvert"}
# The line of the access table each change is judged by.
RULE = {"add": "invite", "remove": "uninvite", "set": "share", "leave": "leave"}
NOT_OWNER = "seule la personne propriétaire de cette conversation en change le partage"
NOT_MEMBER = "seul un membre ajouté à cette conversation la quitte, jamais sa propriétaire"
FROM_ITSELF = "le partage d'une conversation privée se lit et se change depuis cette conversation, pas depuis une autre"
MISSING = "conversation introuvable"
UNREAD = (
    "ce fil Slack n'est pas lu : Autometa ne lit que les fils des canaux publics de son espace, jamais ceux d'un "
    "canal privé, d'un canal partagé avec une autre organisation ou d'un message direct"
)

__all__ = ["add_thread", "change", "confirm", "offered", "show"]


def offered() -> list[str]:
    """The settings a conversation can be given today, by the word shown for each."""
    return [word for word, level in LEVELS.items() if level in sharing.LEVELS]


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
        conv = session.get(Conversation, conv_id)
        # Why: l'agent ne lit pour la personne que ce qu'elle lit sans être admin, et une conversation qu'elle ne lit
        # pas se dit introuvable, comme une conversation qui n'existe pas.
        if conv is None or not access.can_read_as_anyone(conv, who):
            raise ValueError(MISSING)
        # Why: ce que la commande rend s'écrit dans la conversation du tour, que d'autres lisent peut-être.
        if conv.access == access.RESTRICTED and conv_id != config.agent_conversation_id():
            raise PermissionError(FROM_ITSELF)
        try:
            sharing.judged(session, conv_id, rule, who)
        except access.Refused:
            raise PermissionError(NOT_MEMBER if rule == "leave" else NOT_OWNER) from None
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


def apply(session, asked: dict, who: str) -> None:
    """Make the whole change as this person in one transaction, through the functions that judge it under the lock."""
    conv_id = asked["conversation"]
    for one in asked["people"]:
        email = one["email"]
        if asked["action"] == "remove":
            sharing.remove_member(conv_id, who, email, session=session)
            continue
        if one.get("new"):
            # Why: venue depuis la proposition sous une autre adresse, la personne est ajoutée sous celle-là.
            email = session.scalar(select(User.email).where(User.slack_id == one["slack_id"])) or email
            users.heard_of(email, one["name"], one["slack_id"], session=session)
        sharing.add_member(conv_id, who, email, session=session)
    if asked["action"] == "set":
        sharing.set_access(conv_id, who, asked["level"], session=session)
    if asked["action"] == "leave":
        sharing.leave(conv_id, who, session=session)


def propose(asked: dict) -> dict:
    """Record a change and what to show of it; nothing is changed until the person's yes in a later message."""
    with get_db() as session:
        # Why: la table des propositions est celle du skill agents ; ce nom n'est pas celui d'un agent, qui ne peut
        # pas porter de « : ».
        here = session.get(Conversation, config.agent_conversation_id() or "")
        waiting = here is not None and any(
            author_of(here, entry) == actor() for entry in with_status(here.pending_messages or [], "waiting")
        )
        proposal = agents.propose(
            session,
            f"conversation:{asked['conversation']}",
            "share",
            asked | {"while_waiting": waiting},
            "Je fais ce changement ?",
        )
        # Why: l'adresse d'une personne qu'Autometa ne connaît pas vient de Slack ; elle sert à l'ajout, pas à la liste.
        people = [
            {k: v for k, v in p.items() if k in ("name", "new" if p.get("new") else "email")} for p in asked["people"]
        ]
        return {
            "status": "proposed",
            "proposal": proposal.id,
            **{k: v for k, v in asked.items() if k not in ("level", "people")},
            "people": people,
            **agents.ask(proposal),
            "next": "Rien n'est changé. Montrer ce changement à la personne, chaque nom compris, et finir sur la "
            "question, telle quelle ; à son oui dans un message ultérieur, et seulement alors, `confirm` avec cette "
            "proposition.",
        }


def change(action: str, link: str | None = None, people: list[str] | None = None, level: str | None = None) -> dict:
    """Propose to add or remove known people, to set who reads and writes, or to leave; nothing is changed yet."""
    who = actor()
    conv = judged(cited(link), RULE[action], who)
    asked = {"action": action, "conversation": conv["id"], "title": conv["title"], "people": []}
    if action == "set":
        if level not in offered():
            raise ValueError(f"réglage inconnu : {level} ; possibles : {', '.join(offered())}")
        asked |= {"level": LEVELS[level], "from": SHOWN[conv["level"]], "to": SHOWN[LEVELS[level]]}
    for query in people or []:
        one = person(query, who)
        inside = one["email"] in conv["members"]
        if action == "add" and inside:
            raise ValueError(f"{one['name']} est déjà membre")
        if action == "remove" and not inside:
            raise ValueError(f"{one['name']} n'est pas membre")
        asked["people"].append({"email": one["email"], "name": one["name"]})
    return propose(asked)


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
        if slack_ask.place(web, channel, None) != "public":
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
    """Make a proposed change once the person it was shown to answered in the turn that follows; a proposal serves once."""
    who, asked = actor(), {}
    try:
        with get_db() as session:
            proposal = session.get(AgentProposal, proposal_id)
            if proposal is None or proposal.action != "share":
                raise ValueError(f"proposition {proposal_id} introuvable")
            if proposal.conversation_id != config.agent_conversation_id():
                raise PermissionError("la confirmation vient de la conversation où la proposition a été montrée")
            if (proposal.payload.get("proposed_to") or "").lower() != who:
                raise PermissionError("seule la personne à qui la proposition a été montrée la confirme")
            # Why: que la réponse soit un oui, c'est l'agent qui le lit ; le code vérifie ce qui ne demande pas de
            # comprendre : la proposition a été montrée, et la personne y répond, elle-même, au tour qui suit. Ces
            # contrôles sont à remplacer par `agents.confirm` quand il sera structurel sur cette branche aussi.
            here = Message.conversation_id == proposal.conversation_id
            kind = func.coalesce(Message.type, Message.role)
            written = session.execute(
                select(Message.id, Message.author_email)
                .where(here, kind == "user", Message.id > proposal.after_message_id)
                .order_by(Message.id)
            ).all()
            theirs = [m.id for m in written if m.author_email == who]
            if not theirs or written[-1].author_email != who:
                raise PermissionError("aucune confirmation : attendre un message ultérieur de la personne")
            # Why: un message qui attendait quand la proposition a été faite part à la fin du tour : il se lirait
            # comme une réponse à une proposition que la personne n'avait pas vue.
            if proposal.payload.get("while_waiting"):
                raise ValueError(
                    f"proposition {proposal_id} faite pendant qu'un message attendait : la proposer à nouveau"
                )
            replies = select(Message.id).where(here, kind == "assistant")
            # Why: le serveur écrit aussi des messages de l'agent, sa note sous un tour sans réponse par exemple ;
            # seule la question de la proposition dit que l'agent l'a montrée.
            shown = session.scalars(
                select(Message.content)
                .where(here, kind == "assistant", Message.id > proposal.after_message_id, Message.id < theirs[0])
                .order_by(Message.id)
            )
            question = proposal.payload["question"]
            if agents.words(question) not in agents.words("\n".join(shown)):
                raise ValueError(
                    f"proposition {proposal_id} jamais montrée à la personne : la proposer à nouveau et finir le tour "
                    f"sur « {question} », telle quelle"
                )
            # Why: une réponse de l'agent entre le premier message de la personne venu après la proposition et son
            # dernier dit qu'un de ses tours est passé sans oui.
            if session.scalar(replies.where(Message.id > theirs[0], Message.id < theirs[-1]).limit(1)):
                raise ValueError(
                    f"proposition {proposal_id} abandonnée : elle n'a pas eu de oui au tour suivant ; en refaire une"
                )
            spent = session.scalar(
                update(AgentProposal)
                .where(AgentProposal.id == proposal_id, AgentProposal.status == "planned")
                .values(status="applied", decided_by=who, decided_at=utcnow())
                .returning(AgentProposal.id)
            )
            if spent is None:
                raise ValueError(f"proposition {proposal_id} déjà utilisée")
            asked = dict(proposal.payload)
            apply(session, asked, who)
    except access.Refused:
        raise PermissionError(NOT_MEMBER if asked["action"] == "leave" else NOT_OWNER) from None
    except sharing.UnknownPerson as unknown:
        raise ValueError(f"{unknown} n'est pas une personne connue d'Autometa : rien n'a été changé") from None
    if asked.get("level") == access.RESTRICTED:
        sharing.forget_elsewhere(asked["conversation"])
    if asked["action"] == "leave":
        return {"status": "done", "conversation": asked["conversation"]}
    # Why: devenue privée, une autre conversation ne se lit plus d'ici ; seul ce que la proposition montrait est dit.
    if asked.get("level") == access.RESTRICTED and asked["conversation"] != config.agent_conversation_id():
        return {
            "status": "done",
            "conversation": asked["conversation"],
            "title": asked["title"],
            "setting": asked["to"],
        }
    return {"status": "done", **show(asked["conversation"])}
