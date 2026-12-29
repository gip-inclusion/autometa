"""Ce qui a changé depuis qu'un moteur l'a su, joint au message qui reprend sa session."""

import json
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import SQLAlchemyError

from lib import prompts
from web import config
from web.dashboard_context import line
from web.database import store
from web.helpers import format_day, to_local, utcnow
from web.stores.records import Conversation

logger = logging.getLogger(__name__)

COMMAND = re.compile(r"/([\w:-]+)(?!\S)")


def titled(at: datetime, conv_id: str, title: str | None) -> str:
    """Une conversation dans une liste donnée à l'agent : date, lien, titre entre guillemets sur une seule ligne."""
    # Why: un titre est écrit par quiconque peut écrire dans la conversation ; échappé, il ne sort pas de ses guillemets.
    said = json.dumps(line(title or "", 100) or "Sans titre", ensure_ascii=False)
    return f"- {to_local(at):%Y-%m-%d}  /c/{conv_id}  {said}"


def conversations(conv: Conversation, author: str, since: datetime | None) -> list[str]:
    """Les autres conversations de la personne ouvertes ou reprises depuis `since` ; ses récentes si rien ne lui a été dit."""
    ever = datetime.fromtimestamp(0, timezone.utc)
    found = store.list_titles_since(author, conv.id, since or ever, limit=10 if since else 15)
    if not found:
        return []
    others = found[0].total - len(found) if since else 0
    listed = [f"  {titled(at, conv_id, title)}" for at, conv_id, title, *_ in found]
    if others:
        listed.append(f"  - et {others} de plus")
    return [prompts.prompt("changes_conversations", conversations="\n".join(listed))]


def without_writer(told: dict) -> dict:
    """Ce que sait une session, sauf qui écrit : le message suivant le lui dira de toute façon."""
    return {kind: known for kind, known in told.items() if kind != "writer"}


def told_since(conv: Conversation, author: str, told: dict | None) -> tuple[dict[str, list[str]], dict]:
    """Ce qu'il y a à dire à une session qui sait `told`, None si elle est neuve, et ce qu'elle saura ensuite."""
    now = utcnow()
    today = to_local(now)
    people = (told or {}).get("people", {})
    mine = people.get(author)
    since, listed = (datetime.fromisoformat(mine[k]) if mine else None for k in ("turn", "titles"))
    said = {}
    if told is None:
        # Why: les consignes d'une session neuve disent le jour, la personne et les titres d'avant cette conversation.
        listed = conv.created_at
    else:
        if told.get("day") != today.date().isoformat():
            said["day"] = [prompts.prompt("changes_day", today=format_day(today))]
        if told.get("writer") != author:
            said["writer"] = [prompts.prompt("changes_writer", author=author)]
        if since is None or now - since >= timedelta(hours=1):
            said["conversations"] = conversations(conv, author, listed)
            listed = now
    mine = {"turn": now.isoformat(), "titles": listed.isoformat()}
    knows = {"day": today.date().isoformat(), "writer": author, "people": {**people, author: mine}}
    return {kind: lines for kind, lines in said.items() if lines}, knows


def prompt(conv_id: str, author: str | None, told: dict | None, request: str) -> tuple[str, dict]:
    """La demande avec ce que la session ne sait pas encore, et ce qu'elle saura une fois le tour pris par le moteur."""
    command = COMMAND.match(request)
    skill = command and (config.BASE_DIR / ".claude" / "skills" / command[1] / "SKILL.md").is_file()
    # Why: une commande du CLI (/compact) ne lit pas de note ; ce qu'elle aurait dit reste à dire au message suivant.
    if not author or (told is not None and command and not skill):
        return request, told or {}
    try:
        conv = store.get_conversation(conv_id, include_messages=False)
        if not conv:
            return request, told or {}
        said, knows = told_since(conv, author, told)
    except SQLAlchemyError:
        logger.warning("Changements depuis le dernier tour illisibles, message parti sans eux", exc_info=True)
        return request, told or {}
    if not said:
        return request, knows
    logger.info("agent.changes.told", extra={"session.id": conv_id, "agent.changes": ",".join(said)})
    note = prompts.prompt("changes", changes="\n".join(each for lines in said.values() for each in lines))
    if skill:
        # Why: le CLI ne reconnaît un skill appelé par son nom qu'en tête du message ; la note, lue alors comme ses
        # arguments, n'est pas toujours crue.
        return f"{request}\n\n{note}", without_writer(knows) if "writer" in said else knows
    return f"{note}\n\n{request}", knows
