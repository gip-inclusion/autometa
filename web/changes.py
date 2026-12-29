"""Ce qui a changé depuis le dernier tour qu'un moteur a joué dans une conversation, dit en tête du message qui la reprend."""

import logging
from datetime import datetime, timedelta

from sqlalchemy.exc import SQLAlchemyError

from lib import prompts
from web.database import store
from web.helpers import format_day, now_local, to_local, utcnow
from web.stores.history import COMMAND
from web.stores.records import Conversation

logger = logging.getLogger(__name__)


def day(conv: Conversation, author: str, since: datetime) -> list[str]:
    today = now_local()
    if to_local(since).date() == today.date():
        return []
    return [prompts.prompt("changes_day", today=format_day(today))]


def writer(conv: Conversation, author: str, since: datetime) -> list[str]:
    if store.question_authors(conv.id, since) <= {author}:
        return []
    return [prompts.prompt("changes_writer", author=author)]


def conversations(conv: Conversation, author: str, since: datetime) -> list[str]:
    if utcnow() - since < timedelta(hours=1):
        return []
    found = store.list_titles_since(author, conv.id, since, limit=10)
    if not found:
        return []
    # Why: un titre sur plusieurs lignes pourrait imiter la fin de la note d'Autometa.
    listed = [f"  - {to_local(c.at):%Y-%m-%d}  /c/{c.id}  {' '.join((c.title or 'Sans titre').split())}" for c in found]
    if others := found[0].total - len(found):
        listed.append(f"  - et {others} de plus")
    return [prompts.prompt("changes_conversations", conversations="\n".join(listed))]


def prompt(conv_id: str, author: str | None, seen_through: int | None, request: str) -> str:
    """La demande telle que le moteur la reçoit : s'il reprend sa session, ce qui a changé depuis qu'il l'a quittée d'abord."""
    # Why: une session neuve reçoit des consignes à jour ; une commande du CLI (/compact) n'en est une qu'en tête du message.
    if seen_through is None or not author or COMMAND.match(request):
        return request
    try:
        conv = store.get_conversation(conv_id, include_messages=False)
        since = store.last_told_at(conv_id, seen_through)
        if not conv or not since:
            return request
        given = (conv, author, since)
        changes = [*day(*given), *writer(*given), *conversations(*given)]
    except SQLAlchemyError:
        logger.warning("Changements depuis le dernier tour illisibles, message parti sans eux", exc_info=True)
        return request
    return prompts.prompt("changes", changes="\n".join(changes), request=request) if changes else request
