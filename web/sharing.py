"""Le partage d'une conversation, réglage et membres : chaque geste juge lui-même sa ligne de la table d'accès."""

import logging
from collections import Counter

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from lib import failure_detection, tag_suggestions
from lib.ascii_text import fold
from lib.job_mentions import job_names, mentioned_names
from web import access
from web.db import get_db, within
from web.helpers import utcnow
from web.models import Conversation, ConversationMember, User
from web.stores.conversations import join, lock_conversation, member_line

logger = logging.getLogger(__name__)

LEVELS = (access.RESTRICTED, access.SHARED, access.OPEN)


class UnknownPerson(LookupError):
    """L'adresse n'est pas celle d'une personne connue d'Autometa."""


def key(text: str) -> str:
    return fold(text).lower()


def local_part(email: str) -> str:
    return email.partition("@")[0]


def directory(session) -> list[dict]:
    """Chaque personne connue : adresse, nom à afficher, et le mot qui la désigne après un `@` quand il en existe un."""
    users = session.execute(select(User.email, User.name).order_by(User.name, User.email)).all()
    first_names = [name.split()[0] if name and name.split() else None for _, name in users]
    # Why: un prénom ne désigne quelqu'un que s'il est seul à le porter ; sinon, la partie locale de son adresse.
    words = [{key(w) for w in (first, local_part(email)) if w} for (email, _), first in zip(users, first_names)]
    counts = Counter(word for theirs in words for word in theirs)
    people = []
    for (email, name), first in zip(users, first_names):
        # Why: un mot sans forme ASCII (« 李伟 ») se réduit à rien, et ne distinguerait personne.
        handles = [h for h in (first, local_part(email)) if h and key(h) and counts[key(h)] == 1]
        # Why: seul un mot que la mention sait lire en entier (lib.job_mentions.MENTION) peut désigner quelqu'un.
        handle = next((h for h in handles if mentioned_names(f"@{h}") == [h]), None)
        people.append({"email": email, "name": name or local_part(email), "handle": handle})
    return people


def search(query: str, asker: str) -> list[dict]:
    """Les personnes connues dont le nom ou l'adresse porte chaque mot de `query` en début de mot ; jamais qui cherche."""
    wanted = key(query).split()
    if not wanted:
        return []
    with get_db() as session:
        people = directory(session)
    found = [
        p
        for p in people
        if p["email"] != asker.lower()
        and all(any(word.startswith(w) for word in [*key(p["name"]).split(), key(p["email"])]) for w in wanted)
    ]
    return found[:20]


def judged(session, conv_id: str, action: str, actor: str | None) -> Conversation | None:
    """La conversation si `actor` a droit à ce geste, verrouillée s'il la change ; rien si elle n'existe pas."""
    conv = session.get(Conversation, conv_id) if action == "read" else lock_conversation(session, conv_id)
    if conv and not access.RULES[(action, "conversation")](conv, actor):
        raise access.Refused
    return conv


def members(conv_id: str, actor: str | None) -> list[dict] | None:
    """Qui écrit dans la conversation, sa propriétaire en tête, pour qui peut la lire."""
    with get_db() as session:
        conv = judged(session, conv_id, "read", actor)
        if not conv:
            return None
        emails = [e.lower() for e in [conv.user_id] if e] + [
            m.email for m in sorted(conv.memberships, key=lambda m: m.added_at)
        ]
        names = dict(session.execute(select(User.email, User.name).where(User.email.in_(emails))).all())
        # Why: nés avec la conversation, ce sont ceux qui voyaient le canal privé Slack où elle a été demandée.
        early = {m.email for m in conv.memberships if m.added_at == conv.created_at}
        return [
            {
                "email": email,
                "name": names.get(email) or local_part(email),
                "owner": access.is_owner(conv, email),
                "from_channel": email in early,
            }
            for email in emails
        ]


def set_access(conv_id: str, actor: str | None, level: str, session: Session | None = None) -> bool:
    """Sa propriétaire règle qui lit et qui écrit ; faux si la conversation n'existe pas."""
    if level not in LEVELS:
        raise ValueError(level)
    with within(session) as db:
        conv = judged(db, conv_id, "share", actor)
        if not conv:
            return False
        conv.access = level
        # Why: régler une conversation venue de Slack, c'est en reprendre la main : y écrire ne la referme plus.
        if conv.origin == "slack":
            conv.slack_locked = True
        conv.updated_at = utcnow()
    # Why: les traces se retirent une fois le réglage écrit, sinon une tâche de suivi qui passe entre les deux la
    # lirait encore ouverte ; qui donne sa session les retire après son propre commit.
    if level == access.RESTRICTED and session is None:
        forget_elsewhere(conv_id)
    return True


def forget_elsewhere(conv_id: str) -> None:
    """Retire d'une conversation devenue privée ce que des tables lues de tous en gardaient : titre, extrait d'échec."""
    for forget in (failure_detection.hide, tag_suggestions.forget_conversation):
        try:
            forget(conv_id)
        except SQLAlchemyError as error:
            # Why: ces tables de suivi n'existent que là où leurs tâches ont tourné ; leur absence n'empêche pas de
            # régler. Toute autre erreur laisse des traces derrière elle : elle se dit.
            # 42P01 : le code de Postgres pour une table qui n'existe pas.
            if getattr(getattr(error, "orig", None), "pgcode", None) == "42P01":
                logger.info("Pas de table de suivi où retirer la conversation %s", conv_id)
            else:
                logger.warning("Traces de la conversation %s restées dans une table de suivi", conv_id, exc_info=True)


def add_member(conv_id: str, actor: str | None, email: str, session: Session | None = None) -> bool:
    """Sa propriétaire ajoute une personne connue ; faux si la conversation n'existe pas."""
    with within(session) as session:
        conv = judged(session, conv_id, "invite", actor)
        if not conv:
            return False
        if session.get(User, email.lower()) is None:
            raise UnknownPerson(email)
        join(session, conv, email, added_by=actor)
        return True


def drop(session, conv: Conversation, email: str) -> None:
    kept = [m for m in conv.memberships if m.email != email.lower()]
    if len(kept) < len(conv.memberships):
        conv.memberships = kept
        member_line(session, conv, "member_left", email.lower())


def remove_member(conv_id: str, actor: str | None, email: str, session: Session | None = None) -> bool:
    """Sa propriétaire retire un membre ; faux si la conversation n'existe pas."""
    with within(session) as session:
        conv = judged(session, conv_id, "uninvite", actor)
        if conv:
            drop(session, conv, email)
        return conv is not None


def leave(conv_id: str, actor: str | None, session: Session | None = None) -> bool:
    """Un membre se retire lui-même ; faux si la conversation n'existe pas."""
    with within(session) as session:
        conv = judged(session, conv_id, "leave", actor)
        if conv:
            drop(session, conv, actor)
        return conv is not None


def add_mentioned(conv_id: str, actor: str | None, text: str) -> list[dict]:
    """Fait membres les personnes que ce message désigne par `@`, si qui l'écrit en a le droit ; rend les ajoutées."""
    tokens = {key(token) for token in mentioned_names(text)} - {""}
    if not tokens:
        return []
    with get_db() as session:
        named = [p for p in directory(session) if p["handle"] and key(p["handle"]) in tokens]
    # Why: un mot peut nommer un job et une personne ; il désigne alors le job. Le service n'est appelé, hors du verrou,
    # que si le message nomme quelqu'un ; sans sa réponse, personne n'est ajouté, puisqu'être membre donne d'écrire.
    known = job_names() if named else set()
    if known is None:
        return []
    jobs = {key(name) for name in known}
    named = [p for p in named if key(p["handle"]) not in jobs]
    if not named:
        return []
    with get_db() as session:
        conv = lock_conversation(session, conv_id)
        if not conv or not access.mention_adds(conv, actor):
            return []
        return [
            {"email": p["email"], "name": p["name"]} for p in named if join(session, conv, p["email"], added_by=actor)
        ]


def shared_with(email: str, limit: int) -> list[dict]:
    """Les conversations dont cette personne est membre sans en être la propriétaire, les plus récentes d'abord."""
    with get_db() as session:
        rows = session.execute(
            select(Conversation.id, Conversation.title)
            .join(ConversationMember, ConversationMember.conversation_id == Conversation.id)
            .where(ConversationMember.email == email.lower())
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
        )
        return [{"id": conv_id, "title": title} for conv_id, title in rows]


__all__ = [
    "LEVELS",
    "UnknownPerson",
    "add_member",
    "add_mentioned",
    "leave",
    "members",
    "remove_member",
    "search",
    "set_access",
    "shared_with",
]
